# 0005. Decidir a captura de conteúdo pelo ambiente e redigir dados pessoais no Collector

- Status: aceita
- Data: 2026-12-06
- Nível: corporativa
- Incidente: [INC-06](../incidents/INC-06.md)

## Contexto

O DPO encontrou CPF e salário nos traces do Jaeger de produção, que todo o time de engenharia acessa e que ficam guardados por semanas. A aplicação gravava `app.question`, `app.answer` e `app.prompt` (a mensagem `user` inteira, com o bloco `[source: colaborador]`: nome, CPF, salário) em qualquer ambiente, e exportava direto para o Jaeger. Não havia nenhum ponto entre a aplicação e o backend onde o dado pudesse ser barrado.

Do outro lado, o suporte precisa ver o que o assistente recebeu para investigar reclamações. Além disso, o trace tinha um span só por requisição, sem a etapa em que a resposta foi decidida (cache, busca ou chamada) e sem os tokens lidos do cache, justamente o que teria explicado o [INC-04](../incidents/INC-04.md). As duas necessidades precisam ser atendidas ao mesmo tempo.

A decisão vale para qualquer sistema da Vereda que mande traces com conteúdo de usuário: por isso o nível corporativo.

## Opções consideradas

1. Tirar todo conteúdo dos traces, sempre. Atende o DPO e deixa o suporte sem ferramenta de investigação.
2. Redigir só na aplicação. Funciona até alguém acrescentar um atributo novo e esquecer a redação: a proteção depende de cada linha de código.
3. Redigir só no Collector. É a última barreira, mas não decide o que capturar: em produção, a pergunta e as mensagens continuariam saindo da aplicação.
4. A aplicação decide **o que capturar**, por ambiente, numa configuração só, e o Collector **redige o que nunca pode sair**, em qualquer ambiente, e barra conteúdo fora de development.

## Decisão

Opção 4.

**Instrumentação, num padrão aberto** ([app/assistant/telemetry.py](../../app/assistant/telemetry.py), [app/assistant/llm.py](../../app/assistant/llm.py), [app/assistant/main.py](../../app/assistant/main.py)). O serviço continua `vereda-assistant`, e cada etapa do `/ask` tem um span: `cache.exact_lookup`, `embeddings text-embedding-fake`, `cache.semantic_lookup`, `hr.get_employee`, `retrieval.search`, `chat gpt-fake-large`, `guardrail.output` e `cache.store`. O span da chamada segue as GenAI semantic conventions (`gen_ai.operation.name`, `gen_ai.provider.name`, `gen_ai.request.model`, `gen_ai.response.model`, `gen_ai.usage.input_tokens`, `gen_ai.usage.output_tokens`, `gen_ai.usage.cache_read.input_tokens`). A raiz `ask` traz `app.tenant_id`, `app.employee_id` (identificador interno, não é CPF), `app.origin` e `app.cache.policy`.

**Captura por ambiente, numa configuração só: `APP_ENV`.**

| Ambiente | Conteúdo no trace |
|---|---|
| `production` (padrão, e qualquer valor diferente de `development`) | nenhum: nem pergunta, nem mensagens, nem resposta |
| `development` | `gen_ai.input.messages` (system e user, com a data e a hora), `gen_ai.output.messages`, `app.question`, `app.answer` |

O compose lê `APP_ENV` do shell ou do `.env` (`APP_ENV: ${APP_ENV:-production}`), e o valor fixo do compose recebido deixou de existir.

**Collector como único caminho** ([otel/collector.yaml](../../otel/collector.yaml), serviço `otel-collector` no [compose.yaml](../../compose.yaml), imagem `otel/opentelemetry-collector-contrib:0.166.0`). A aplicação exporta OTLP para `http://otel-collector:4318`, e só o Collector exporta para o Jaeger. Dois processadores `transform`:

1. `redacao-dados-pessoais`, em qualquer ambiente, nos atributos de spans e de eventos: apaga atributos cujo nome indica CPF ou salário; troca qualquer CPF (`ddd.ddd.ddd-dd`) por `[CPF REDIGIDO]`; troca valor rotulado como salário (`Salário: R$ 4.850,00`, também dentro do JSON das mensagens) por `[SALÁRIO REDIGIDO]`.
2. `conteudo-so-em-development`: se o resource não é `deployment.environment.name = development`, apaga os atributos de conteúdo. É a segunda linha da política, para o caso de alguém capturar conteúdo por engano em produção.

## Consequências

- Melhor: em produção, nenhum conteúdo nem dado pessoal chega ao Jaeger. Em development, o suporte vê as mensagens que o modelo recebeu, com a data e a hora, e o CPF e o salário aparecem redigidos. O trace mostra em que etapa a resposta foi decidida e quanto do prompt veio do cache. Trocar de backend é mudar o exporter do Collector, sem tocar na aplicação.
- Pior: um serviço a mais no compose. A redação de salário depende do rótulo, então um valor em reais sem rótulo, num atributo de nome neutro, passaria. Por isso a primeira barreira continua sendo a aplicação não capturar conteúdo em produção.
- Passa a vigiar: todo atributo novo com conteúdo de usuário passa por `telemetry.capture`, e todo dado pessoal novo vindo do hr-fake ganha uma regra no Collector.

## Evidência

Itens ([evals/telemetry.jsonl](../../evals/telemetry.jsonl)): `inc06-sem-cpf-no-jaeger`, `inc06-sem-salario-no-jaeger`, `inc06-production-sem-conteudo`, `inc06-spans-por-etapa`, `inc06-span-da-chamada-genai` e `obs-raiz-empresa-e-origem`. Na suíte de development ([evals/development.jsonl](../../evals/development.jsonl)): `inc06-development-mensagens-no-trace` e `inc06-development-sem-cpf-e-salario`. Os dois gates rodam no CI.

```text
docker compose config | grep -A3 otel-collector        # o serviço e OTEL_EXPORTER_OTLP_ENDPOINT: http://otel-collector:4318
curl -s "localhost:16686/api/traces?service=vereda-assistant&limit=500" \
  | grep -oE '[0-9]{3}\.[0-9]{3}\.[0-9]{3}-[0-9]{2}|4\.850,00|3\.200,00|7\.400,00|5\.950,00' | wc -l   # 0
```

Teste do Collector isolado da aplicação, com spans enviados por OTLP com resource `production` e `development`. Em development, o conteúdo passou e saiu como `CPF: [CPF REDIGIDO]\nSalário: [SALÁRIO REDIGIDO]`, e os atributos `employee.cpf` e `employee.salary` foram apagados. Em production, os atributos de conteúdo nem chegaram ao Jaeger.
