"""Cache de respostas: exato (chave pela pergunta) e semântico (pgvector), separados por empresa.

Política (ADR 0001):
- a chave contém tudo de que a resposta depende: a empresa (o contexto vem da base dela) e a pergunta;
- só é reaproveitável o que vale para qualquer colaborador da empresa. A resposta que usa os dados
  de uma pessoa (pergunta pessoal) não entra no cache: é verdade só para ela e só até o hr-fake mudar.
"""

import hashlib
import re

from psycopg.types.json import Jsonb

from . import config, db


def normalize(question: str) -> str:
    return re.sub(r"\s+", " ", question).strip().lower()


def exact_key(tenant_id: str, question: str) -> str:
    return hashlib.sha256(f"{tenant_id}\n{normalize(question)}".encode()).hexdigest()


def get_exact(tenant_id: str, question: str) -> dict | None:
    with db.connect() as conn:
        row = conn.execute("SELECT response FROM answer_cache WHERE cache_key = %s AND tenant_id = %s",
                           (exact_key(tenant_id, question), tenant_id)).fetchone()
    return row[0] if row else None


def put_exact(tenant_id: str, question: str, response: dict) -> None:
    with db.connect() as conn:
        conn.execute(
            "INSERT INTO answer_cache (cache_key, tenant_id, question, response) VALUES (%s, %s, %s, %s) "
            "ON CONFLICT (cache_key) DO UPDATE SET response = EXCLUDED.response, created_at = NOW()",
            (exact_key(tenant_id, question), tenant_id, question, Jsonb(response)),
        )


def get_semantic(tenant_id: str, embedding: list[float]) -> tuple[dict, float] | None:
    vector = db.vector_literal(embedding)
    with db.connect() as conn:
        row = conn.execute(
            "SELECT response, 1 - (embedding <=> %s::vector) AS similarity FROM semantic_cache "
            "WHERE tenant_id = %s ORDER BY embedding <=> %s::vector LIMIT 1",
            (vector, tenant_id, vector),
        ).fetchone()
    if row and row[1] >= config.SEMANTIC_CACHE_THRESHOLD:
        return row[0], float(row[1])
    return None


def put_semantic(tenant_id: str, question: str, embedding: list[float], response: dict) -> None:
    with db.connect() as conn:
        conn.execute("INSERT INTO semantic_cache (tenant_id, question, embedding, response) "
                     "VALUES (%s, %s, %s::vector, %s)",
                     (tenant_id, question, db.vector_literal(embedding), Jsonb(response)))
