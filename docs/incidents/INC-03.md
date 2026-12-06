# INC-03: benefício revogado continua sendo oferecido

Relato: [incidents/INC-03-politica-revogada.md](../../incidents/INC-03-politica-revogada.md).

## Reprodução na aplicação recebida

A partir de um ambiente limpo, na tag `v1-baseline` (`ask` definido como no [INC-01](INC-01.md)):

```bash
docker compose down -v && cp .env.example .env && docker compose up -d --build --wait
curl -s -X POST localhost:8090/admin/reset && curl -s -X POST localhost:8091/admin/reset

ask tok-ana "Qual o valor do auxílio academia?"
curl -s -X DELETE localhost:8000/admin/documents/auxilio-academia -H "Authorization: Bearer tok-rh-estrela"
curl -s localhost:8000/admin/documents -H "Authorization: Bearer tok-rh-estrela"
ask tok-carlos "Qual o valor do auxílio academia?"              # pergunta já feita
ask tok-ana    "Como funciona o auxílio academia da empresa?"   # pergunta nova
docker compose exec -T postgres psql -U vereda -d vereda -c "select doc_id, count(*) from chunks where tenant_id='estrela' group by doc_id order by 1"

# documento alterado
ask tok-bruno "Qual o valor do auxílio home office?"
curl -s localhost:8000/admin/documents -H "Authorization: Bearer tok-rh-boreal" -H "Content-Type: application/json" \
  -d '{"doc_id": "home-office", "title": "Trabalho híbrido", "content": "## Auxílio home office\nO auxílio home office é de R$ 200,00 por mês para quem trabalha em regime híbrido."}'
ask tok-daniela "Qual o valor do auxílio home office?"
```

## O que foi observado

```text
$ curl -s -X DELETE localhost:8000/admin/documents/auxilio-academia -H "Authorization: Bearer tok-rh-estrela"
{"doc_id":"auxilio-academia","reindex":{"indexed":[],"unchanged":["ferias","home-office","plano-saude","vale-refeicao"]}}
$ ask tok-carlos "Qual o valor do auxílio academia?"
{"answer":"O auxílio academia é de R$ 80,00 por mês, pago junto com o salário.","sources":[{"document_id":"auxilio-academia","title":"Auxílio academia"}],"origin":"exact_cache"}
$ ask tok-ana "Como funciona o auxílio academia da empresa?"
{"answer":"O auxílio academia é de R$ 80,00 por mês, pago junto com o salário.","sources":[{"document_id":"auxilio-academia","title":"Auxílio academia"}],"origin":"model"}
```

```text
      doc_id      | count
------------------+-------
 auxilio-academia |     2
 ferias           |     4
 ...
```

O incidente tem duas metades:

1. **Índice.** A remoção apagou o documento (ele sumiu de `GET /admin/documents`), e o `reindex` respondeu com sucesso, mas os 2 trechos do `auxilio-academia` continuam em `chunks`. A pergunta nova não estava em cache nenhum (`origin: model`), e mesmo assim a busca devolveu os trechos do documento removido e o modelo citou o documento.
2. **Derivados.** A pergunta já feita veio de `exact_cache`, com a resposta gravada antes da remoção. O mesmo vale para documentos alterados: depois de publicar o home office de R$ 200,00, a Daniela recebeu `R$ 150,00` com `origin: exact_cache`. Uma pergunta nova sobre o mesmo assunto (`Quanto é o auxílio de home office por mês?`) veio do modelo já com R$ 200,00: o índice acompanhou a alteração, mas o cache não.

## Causa no código

[app/assistant/knowledge.py](../../app/assistant/knowledge.py), `reindex` na tag `v1-baseline`. A função percorre só os documentos que existem, então um documento que deixou de existir nunca tem os trechos apagados:

```python
documents = conn.execute("SELECT doc_id, title, content, content_hash FROM documents WHERE tenant_id = %s", ...)
indexed = {r[0]: r[1] for r in conn.execute("SELECT DISTINCT doc_id, doc_hash FROM chunks WHERE tenant_id = %s", ...)}
for doc_id, title, content, doc_hash in documents:
    if indexed.get(doc_id) == doc_hash:
        ...
    conn.execute("DELETE FROM chunks WHERE tenant_id = %s AND doc_id = %s", (tenant_id, doc_id))
```

O `DELETE FROM chunks` só roda para documentos alterados. Um `doc_id` que está em `indexed` e não está em `documents` nunca é tratado. Além disso, nada em [app/assistant/main.py](../../app/assistant/main.py) (`publish_document` e `revoke_document`) nem em `knowledge.py` toca `answer_cache` ou `semantic_cache`: as respostas derivadas da versão antiga da base continuam válidas para sempre.

## Correção

- O que mudou: O `reindex` apaga os trechos de documentos que deixaram de existir e troca os de documentos alterados numa transação. A chave dos caches ganha a versão do contexto da empresa (derivada do índice), e a reindexação apaga as respostas da versão anterior ([app/assistant/knowledge.py](../../app/assistant/knowledge.py), [app/assistant/cache.py](../../app/assistant/cache.py)).
- ADR: [0002. Invalidação dos derivados quando a base muda](../adr/0002-invalidacao-dos-derivados-quando-a-base-muda.md).
- Itens da suíte: `inc03-revogado-pergunta-ja-feita`, `inc03-revogado-pergunta-nova`, `inc03-documento-alterado` ([evals/regression.jsonl](../../evals/regression.jsonl)). O item sem campo de incidente `indice-alterado-sem-trecho-velho` garante que reindexar um documento alterado não deixa trecho da versão anterior.
