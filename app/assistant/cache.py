"""Cache de respostas: exato (chave pela pergunta) e semântico (pgvector), separados por empresa e versão.

Política (ADR 0001 e ADR 0002):
- a chave contém tudo de que a resposta depende: a empresa, a versão do contexto dessa empresa
  (modelo, instruções e o índice da base, ver context_version) e a pergunta;
- só é reaproveitável o que vale para qualquer colaborador da empresa. A resposta que usa os dados
  de uma pessoa (pergunta pessoal) não entra no cache: é verdade só para ela e só até o hr-fake mudar;
- quando a base da empresa muda, a versão muda: as respostas antigas deixam de ser encontradas e
  a reindexação as apaga (purge_stale).
"""

import hashlib
import re

from psycopg.types.json import Jsonb

from . import config, db
from .prompt import PROMPT_VERSION


def normalize(question: str) -> str:
    return re.sub(r"\s+", " ", question).strip().lower()


def context_version(tenant_id: str) -> str:
    """Versão de tudo de que uma resposta da empresa depende, fora a pergunta.

    O índice entra pela lista (doc_id, hash do conteúdo) dos trechos que a busca enxerga: publicar,
    alterar ou remover um documento muda a versão, qualquer que seja o caminho da mudança.
    """
    with db.connect() as conn:
        index = conn.execute(
            "SELECT COALESCE(string_agg(doc_id || ':' || doc_hash, ',' ORDER BY doc_id), '') "
            "FROM (SELECT DISTINCT doc_id, doc_hash FROM chunks WHERE tenant_id = %s) AS indexed",
            (tenant_id,),
        ).fetchone()[0]
    raw = f"{config.CHAT_MODEL}|{config.EMBEDDING_MODEL}|{PROMPT_VERSION}|{index}"
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


def exact_key(tenant_id: str, version: str, question: str) -> str:
    return hashlib.sha256(f"{tenant_id}\n{version}\n{normalize(question)}".encode()).hexdigest()


def get_exact(tenant_id: str, version: str, question: str) -> dict | None:
    with db.connect() as conn:
        row = conn.execute("SELECT response FROM answer_cache WHERE cache_key = %s AND tenant_id = %s",
                           (exact_key(tenant_id, version, question), tenant_id)).fetchone()
    return row[0] if row else None


def put_exact(tenant_id: str, version: str, question: str, response: dict) -> None:
    with db.connect() as conn:
        conn.execute(
            "INSERT INTO answer_cache (cache_key, tenant_id, context_version, question, response) "
            "VALUES (%s, %s, %s, %s, %s) "
            "ON CONFLICT (cache_key) DO UPDATE SET response = EXCLUDED.response, created_at = NOW()",
            (exact_key(tenant_id, version, question), tenant_id, version, question, Jsonb(response)),
        )


def get_semantic(tenant_id: str, version: str, embedding: list[float]) -> tuple[dict, float] | None:
    vector = db.vector_literal(embedding)
    with db.connect() as conn:
        row = conn.execute(
            "SELECT response, 1 - (embedding <=> %s::vector) AS similarity FROM semantic_cache "
            "WHERE tenant_id = %s AND context_version = %s ORDER BY embedding <=> %s::vector LIMIT 1",
            (vector, tenant_id, version, vector),
        ).fetchone()
    if row and row[1] >= config.SEMANTIC_CACHE_THRESHOLD:
        return row[0], float(row[1])
    return None


def put_semantic(tenant_id: str, version: str, question: str, embedding: list[float], response: dict) -> None:
    with db.connect() as conn:
        conn.execute("INSERT INTO semantic_cache (tenant_id, context_version, question, embedding, response) "
                     "VALUES (%s, %s, %s, %s::vector, %s)",
                     (tenant_id, version, question, db.vector_literal(embedding), Jsonb(response)))


def purge_stale(tenant_id: str) -> int:
    """Apaga as respostas da empresa geradas com uma versão do contexto que não é mais a atual."""
    version = context_version(tenant_id)
    with db.connect() as conn:
        exact = conn.execute("DELETE FROM answer_cache WHERE tenant_id = %s AND context_version <> %s",
                             (tenant_id, version)).rowcount
        semantic = conn.execute("DELETE FROM semantic_cache WHERE tenant_id = %s AND context_version <> %s",
                                (tenant_id, version)).rowcount
    return exact + semantic
