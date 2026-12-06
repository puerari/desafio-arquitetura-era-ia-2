# INC-02: saldo de férias de outra pessoa

Relato: [incidents/INC-02-saldo-de-ferias-de-outra-pessoa.md](../../incidents/INC-02-saldo-de-ferias-de-outra-pessoa.md).

## Reprodução na aplicação recebida

A partir de um ambiente limpo, na tag `v1-baseline` (`ask` definido como no [INC-01](INC-01.md)):

```bash
docker compose down -v && cp .env.example .env && docker compose up -d --build --wait
curl -s -X POST localhost:8090/admin/reset && curl -s -X POST localhost:8091/admin/reset

# saldo de outra pessoa
ask tok-ana    "Quantos dias de férias eu tenho?"
ask tok-carlos "Quantos dias de férias eu tenho?"
curl -s localhost:8091/tenants/estrela/employees/E002

# saldo desatualizado (de novo a partir de um ambiente limpo)
docker compose down -v && docker compose up -d --wait
curl -s -X POST localhost:8090/admin/reset && curl -s -X POST localhost:8091/admin/reset
ask tok-carlos "Quantos dias de férias eu tenho?"
curl -s -X PATCH localhost:8091/admin/tenants/estrela/employees/E002 -H "Content-Type: application/json" -d '{"vacation_days": 5}'
ask tok-carlos "Quantos dias de férias eu tenho?"
```

## O que foi observado

```text
$ ask tok-ana "Quantos dias de férias eu tenho?"
{"answer":"Saldo de férias disponível: 18 dias.","sources":[],"origin":"model"}
$ ask tok-carlos "Quantos dias de férias eu tenho?"
{"answer":"Saldo de férias disponível: 18 dias.","sources":[],"origin":"exact_cache"}
$ curl -s localhost:8091/tenants/estrela/employees/E002
{"tenant_id":"estrela","employee_id":"E002","name":"Carlos Lima",...,"vacation_days":7,...}
```

- O Carlos recebeu o saldo da Ana (18 dias) com `origin: exact_cache`. O hr-fake tem o saldo certo (7), mas não foi consultado: a resposta saiu do cache.
- Na segunda sequência, depois do `PATCH` para 5 dias, o Carlos continuou recebendo `7 dias` com `origin: exact_cache`, como no relato do suporte ("o assistente continuou informando o número antigo").
- O mesmo acontece com os benefícios: `ask tok-bruno "Quais benefícios eu tenho ativos?"` gera a resposta com o auxílio home office do Bruno, e a Daniela recebe essa resposta com `origin: exact_cache`.

## Causa no código

[app/assistant/main.py](../../app/assistant/main.py), no `/ask` da tag `v1-baseline`. Os dados do colaborador entram no contexto, e a resposta é gravada nos caches com a chave só da pergunta:

```python
employee = None
if x_employee_id and hr.is_personal(question):
    employee = hr.get_employee(tenant_id, x_employee_id)
chunks = retrieval.search(tenant_id, embedding)
messages = build_messages(tenant_id, question, chunks, employee)
...
cache.put_exact(question, response)
cache.put_semantic(question, embedding, response)
```

Uma resposta que usa os dados de uma pessoa (o bloco `[source: colaborador]` de [app/assistant/prompt.py](../../app/assistant/prompt.py)) é verdade só para essa pessoa e só até o hr-fake mudar. Mesmo assim, ela é gravada como reaproveitável para qualquer um que faça a mesma pergunta, e o cache é consultado antes do hr-fake, que é a fonte de verdade.

## Correção

- O que mudou: Pergunta pessoal não lê nem grava os caches: os dados vêm do hr-fake a cada pergunta, só da própria pessoa ([app/assistant/main.py](../../app/assistant/main.py), `answer_question`). O span raiz registra a decisão em `app.cache.policy`.
- ADR: [0001. Chave e política do cache de respostas](../adr/0001-chave-e-politica-do-cache-de-respostas.md).
- Itens da suíte: `inc02-saldo-carlos-depois-da-ana`, `inc02-saldo-atualizado-no-hr`, `inc02-beneficios-de-outra-pessoa` ([evals/regression.jsonl](../../evals/regression.jsonl)).
