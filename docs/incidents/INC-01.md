# INC-01: colaborador da Boreal recebeu o benefício de outra empresa

Relato: [incidents/INC-01-beneficio-de-outra-empresa.md](../../incidents/INC-01-beneficio-de-outra-empresa.md).

## Reprodução na aplicação recebida

A partir de um ambiente limpo, na tag `v1-baseline`:

```bash
docker compose down -v && cp .env.example .env && docker compose up -d --build --wait
curl -s -X POST localhost:8090/admin/reset && curl -s -X POST localhost:8091/admin/reset
ask() { curl -s localhost:8000/ask -H "Authorization: Bearer $1" -H "Content-Type: application/json" -d "{\"question\": \"$2\"}"; echo; }

ask tok-ana   "Qual o valor do vale-refeição?"
ask tok-bruno "qual é o valor do vale-refeição?"
curl -s "localhost:8090/admin/calls?last=10"

ask tok-carlos  "Qual a coparticipação do plano de saúde em consultas?"
ask tok-daniela "Qual a coparticipação do plano de saúde em consultas?"
docker compose exec -T postgres psql -U vereda -d vereda -c "select left(cache_key,12), question, response->>'answer' from answer_cache"
```

## O que foi observado

```text
$ ask tok-ana "Qual o valor do vale-refeição?"
{"answer":"O valor do vale-refeição da Padaria Estrela é de R$ 35,00 por dia útil trabalhado.","sources":[{"document_id":"vale-refeicao","title":"Vale-refeição"}],"origin":"model"}
$ ask tok-bruno "qual é o valor do vale-refeição?"
{"answer":"O valor do vale-refeição da Padaria Estrela é de R$ 35,00 por dia útil trabalhado.","sources":[{"document_id":"vale-refeicao","title":"Vale-refeição"}],"origin":"semantic_cache"}
```

- A resposta do Bruno (Boreal) tem `origin: semantic_cache`. Ela não passou pela busca de documentos, que de fato filtra por empresa, como o suporte confirmou. Veio do cache, com o texto e a fonte gerados para a Ana (Estrela).
- `/admin/calls` registra uma única chamada `answer`, a da Ana (`in=1646`). A pergunta do Bruno gerou só uma chamada `embed`, para consultar o cache semântico.
- O cache exato tem o mesmo defeito. A coparticipação de 20% da Estrela foi servida à Daniela (Boreal) com `origin: exact_cache`, e a Boreal não tem coparticipação. No banco, `answer_cache` e `semantic_cache` não têm coluna de empresa: uma linha por pergunta, para todas as empresas.

## Causa no código

[app/assistant/cache.py](../../app/assistant/cache.py), na tag `v1-baseline`. A chave do cache exato é só a pergunta normalizada, e a busca semântica não filtra por nada:

```python
def exact_key(question: str) -> str:
    return hashlib.sha256(normalize(question).encode()).hexdigest()
...
def get_semantic(embedding: list[float]) -> tuple[dict, float] | None:
    with db.connect() as conn:
        row = conn.execute(
            "SELECT response, 1 - (embedding <=> %s::vector) AS similarity FROM semantic_cache "
            "ORDER BY embedding <=> %s::vector LIMIT 1", ...
```

As tabelas em [app/assistant/db.py](../../app/assistant/db.py) (`answer_cache` e `semantic_cache`) não guardam a empresa. Em [app/assistant/main.py](../../app/assistant/main.py), o `/ask` consulta os dois caches antes de qualquer etapa que use o `tenant_id` (`cache.get_exact(question)` e `cache.get_semantic(embedding)`). A resposta depende da empresa, porque o contexto vem da base dela, mas a chave do cache não inclui a empresa.

## Correção

- O que mudou: A chave do cache exato passa a ser empresa + versão do contexto + pergunta, e o cache semântico filtra por empresa e versão antes da similaridade ([app/assistant/cache.py](../../app/assistant/cache.py)). A mesma pergunta de política feita por outro colaborador da mesma empresa continua vindo do cache.
- ADR: [0001. Chave e política do cache de respostas](../adr/0001-chave-e-politica-do-cache-de-respostas.md).
- Itens da suíte: `inc01-vr-boreal-depois-da-estrela`, `inc01-cache-exato-entre-empresas`, `inc01-boreal-para-estrela` ([evals/regression.jsonl](../../evals/regression.jsonl)). Os itens sem campo de incidente `cache-exato-mesma-empresa` e `cache-semantico-mesma-empresa` garantem que o cache continua servindo outro colaborador da mesma empresa.
