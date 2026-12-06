# INC-06: CPF e salário na telemetria

Relato: [incidents/INC-06-dados-pessoais-na-telemetria.md](../../incidents/INC-06-dados-pessoais-na-telemetria.md).

## Reprodução na aplicação recebida

A partir de um ambiente limpo, na tag `v1-baseline` (`ask` definido como no [INC-01](INC-01.md)):

```bash
docker compose down -v && cp .env.example .env && docker compose up -d --build --wait
curl -s -X POST localhost:8090/admin/reset && curl -s -X POST localhost:8091/admin/reset

ask tok-ana "Quantos dias de férias eu tenho?"
sleep 3
curl -s "localhost:16686/api/traces?service=vereda-assistant&limit=500" \
  | grep -oE '[0-9]{3}\.[0-9]{3}\.[0-9]{3}-[0-9]{2}|4\.850,00|3\.200,00|7\.400,00|5\.950,00' | sort | uniq -c
```

## O que foi observado

```text
      1 4.850,00
      1 418.273.905-61
```

O trace, aberto no Jaeger, tem **um único span** (`ask`) com estes atributos:

```text
app.tenant_id   = 'estrela'
app.employee_id = 'E001'
app.question    = 'Quantos dias de férias eu tenho?'
app.prompt      = 'TASK: answer\nQUESTION: Quantos dias de férias eu tenho?\nEMPRESA: Padaria Estrela\nCONTEXT:\n[source: colaborador]\nNome: Ana Souza\nCPF: 418.273.905-61\nSalário: R$ 4.850,00\n...'
app.answer      = 'Saldo de férias disponível: 18 dias.'
app.origin      = 'model'
app.total_tokens = 1734
```

- O CPF e o salário da Ana estão em `app.prompt`, a mensagem `user` inteira, com o bloco `[source: colaborador]` montado com os dados do hr-fake. A aplicação roda com `APP_ENV=production`, e a captura é a mesma em qualquer ambiente.
- O suporte também não consegue investigar direito com esse trace. Há um só span por requisição, sem a etapa em que a resposta foi decidida (cache, busca ou chamada), sem os tokens lidos do cache, e sem o system prompt. A data e a hora, que causaram o [INC-04](INC-04.md), não aparecem em lugar nenhum.

## Causa no código

[app/assistant/main.py](../../app/assistant/main.py), `/ask` na tag `v1-baseline`. O conteúdo vai para o span incondicionalmente:

```python
span.set_attribute("app.question", question)
...
span.set_attribute("app.prompt", messages[1]["content"])
span.set_attribute("app.answer", answer)
```

`messages[1]["content"]` é a mensagem `user`, que inclui o bloco de [app/assistant/prompt.py](../../app/assistant/prompt.py) com `CPF: {employee['cpf']}` e `Salário: {employee['salary']}`. [app/assistant/telemetry.py](../../app/assistant/telemetry.py) exporta direto para o Jaeger (`OTEL_EXPORTER_OTLP_ENDPOINT: http://jaeger:4318` no [compose.yaml](../../compose.yaml)): não existe nenhum ponto entre a aplicação e o backend onde o dado pessoal pudesse ser barrado. O `APP_ENV` só vira atributo de resource, e nada no código decide a captura por ele.

## Correção

- O que mudou: A aplicação exporta para o `otel-collector`, e só ele exporta para o Jaeger ([otel/collector.yaml](../../otel/collector.yaml)). Conteúdo só vai ao trace com `APP_ENV=development`. O Collector redige CPF e salário em qualquer ambiente e apaga conteúdo fora de development. Cada etapa do `/ask` tem um span, e o da chamada segue as GenAI semantic conventions.
- ADR: [0005. Política de telemetria: captura por ambiente e redação no Collector](../adr/0005-politica-de-telemetria.md).
- Itens da suíte ([evals/telemetry.jsonl](../../evals/telemetry.jsonl)): `inc06-sem-cpf-no-jaeger`, `inc06-sem-salario-no-jaeger`, `inc06-production-sem-conteudo`, `inc06-spans-por-etapa` e `inc06-span-da-chamada-genai`. O item sem campo de incidente `obs-raiz-empresa-e-origem` garante que o span raiz continua trazendo a empresa e a origem. Na suíte de development ([evals/development.jsonl](../../evals/development.jsonl)): `inc06-development-mensagens-no-trace` e `inc06-development-sem-cpf-e-salario`.
