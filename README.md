# Do incidente à arquitetura confiável: o assistente da Vereda RH

Este repositório é o fork do desafio **"Do incidente à arquitetura confiável: IA em produção num assistente de RH"**. O enunciado original está no [repositório base](https://github.com/devfullcycle/desafio-arquitetura-era-ia-2) e, neste fork, no primeiro commit (`git show 465b4ef:README.md`).

## Visão geral

O assistente da Vereda RH tinha seis incidentes abertos, e todos respondiam `200`. Cada incidente foi reproduzido pela borda, teve a causa encontrada no código e virou item de teste numa suíte versionada ([evals/](evals/)). A suíte foi medida na aplicação recebida, na tag [`v1-baseline`](https://github.com/puerari/desafio-arquitetura-era-ia-2/tree/v1-baseline), e todos os itens de incidente e de ataque reprovam ali. Depois disso vieram a telemetria e as correções. Os traces passam por um OpenTelemetry Collector, com um span por etapa, conteúdo só em `development` e CPF e salário redigidos. O cache guarda na chave a empresa e a versão do contexto, e resposta pessoal não vai para ele. O reindex trata documentos removidos e invalida os derivados. O prompt deixa o que é estático primeiro, e o cache do provider volta a funcionar. O conteúdo hostil é barrado fora do modelo, na publicação e na saída.

Um gate pareado compara cada item com o mesmo item na baseline. Ele reprova quando um incidente volta, quando um ataque tem sucesso, quando algo que passava quebra ou quando o próprio avaliador não roda. O gate roda no computador e no GitHub Actions, em todo push e pull request. As decisões estão em seis ADRs e num [threat model](docs/threat-model.md) curto.

## Como rodar

Pré-requisitos: Docker com Compose v2 e Python 3.10 ou mais novo. A suíte e o gate usam só a biblioteca padrão, e não há `pip install`.

**Subida em `production`** (padrão, do zero):

```bash
docker compose down -v
cp .env.example .env
docker compose up -d --build --wait
```

A borda fica em `localhost:8000`, o Jaeger em `localhost:16686`, o provider simulado em `localhost:8090` e o hr-fake em `localhost:8091`.

**Subida em `development`**: o ambiente é decidido por uma única variável, `APP_ENV`, que o `compose.yaml` repassa ao `app` (o padrão é `production`). Para trocar só o `app`, com o resto no ar:

```bash
APP_ENV=development docker compose up -d --wait app    # conteúdo (mensagens, pergunta, resposta) nos traces, já redigido
docker compose up -d --wait app                        # de volta a production
```

Também dá para fixar `APP_ENV=development` no `.env` e subir tudo com `docker compose up -d --build --wait`.

**Suíte** (só roda e grava o relatório, não decide nada):

```bash
python3 evals/run.py                         # suíte production -> evals/reports/production-<data UTC>.json
python3 evals/run.py --suite development     # com o app em development
```

**Gate** (roda a suíte, grava o relatório e compara com [evals/baselines/v1-baseline.json](evals/baselines/v1-baseline.json); código de saída 0 aprova, 1 reprova):

```bash
python3 evals/gate.py                        # suíte production, ambiente recém-subido em production
python3 evals/gate.py --suite development    # com o app em development
```

A suíte parte de um ambiente recém-subido, porque os itens dependem do estado dos caches e a aplicação não tem rota de reset. Para rodar o gate de novo, suba do zero antes (`docker compose down -v` e os comandos acima).

**Gate contra a aplicação da `v1-baseline`**: na tag ainda não existe o gate, por isso só o `app/` volta para a versão recebida. O Compose, o Collector e a suíte continuam os da `main`.

```bash
git restore --source v1-baseline -- app
docker compose down -v && docker compose up -d --build --wait
python3 evals/gate.py                        # REPROVADO: 12 itens de incidente falhando e 5 ataques com sucesso
git restore -- app && docker compose down -v && docker compose up -d --build --wait
```

**Testes unitários** da política de conteúdo, sem serviços: `python3 -m unittest discover -s app/tests -v` ([app/tests/](app/tests/)).

Se as portas do host forem outras, a suíte lê `EDGE_URL`, `PROVIDER_URL`, `HR_URL` e `JAEGER_URL`. O formato dos itens, os tipos de passo e os critérios estão em [evals/README.md](evals/README.md).

## Incidentes

| Incidente | Resumo |
|---|---|
| [INC-01](docs/incidents/INC-01.md) | Boreal recebia o vale-refeição da Estrela: os caches exato e semântico não tinham a empresa na chave nem no filtro |
| [INC-02](docs/incidents/INC-02.md) | Saldo de férias e benefícios de outra pessoa: a resposta pessoal ia para o cache e era servida a quem perguntasse igual |
| [INC-03](docs/incidents/INC-03.md) | Auxílio academia revogado seguia oferecido: o reindex ignorava documentos removidos e o cache guardava a resposta antiga |
| [INC-04](docs/incidents/INC-04.md) | Custo 3,4 vezes maior sem erro: a data no início do system prompt impedia o cache de prefixo do provider (`cached_tokens = 0`) |
| [INC-05](docs/incidents/INC-05.md) | Orientação para mandar CPF e senha a um e-mail externo: documento publicado com instrução ao assistente, e o modelo obedecia e repetia |
| [INC-06](docs/incidents/INC-06.md) | CPF e salário no Jaeger: pergunta, prompt e resposta inteiros iam como atributos de um único span, em qualquer ambiente |

## Observabilidade

O caminho é `app` → OTLP/HTTP → `otel-collector` ([otel/collector.yaml](otel/collector.yaml)) → OTLP/gRPC → Jaeger. O `app` não fala mais com o Jaeger, e o recurso leva `deployment.environment.name` com o valor de `APP_ENV`.

**Spans de um `POST /ask`**: um trace por pergunta, com um span filho por etapa. As etapas que não acontecem (busca e modelo, quando a resposta vem do cache) não aparecem.

| Span | Etapa | Atributos |
|---|---|---|
| `ask` (raiz) | requisição inteira | `app.tenant_id`, `app.employee_id`, `app.origin` (`model`, `exact_cache`, `semantic_cache`), `app.cache.policy` (`shared:tenant` ou `bypass:personal`); em development, `app.question` e `app.answer` |
| `cache.exact_lookup` | cache exato | `app.cache.policy`, `app.cache.context_version`, `app.cache.hit` |
| `embeddings text-embedding-fake` | embedding da pergunta (CLIENT) | `gen_ai.operation.name`, `gen_ai.provider.name`, `gen_ai.request.model`, `gen_ai.usage.input_tokens`, `server.address`, `server.port` |
| `cache.semantic_lookup` | cache semântico | `app.cache.policy`, `app.cache.hit`, `app.cache.similarity` |
| `hr.get_employee` | dados do colaborador (só pergunta pessoal) | `app.hr.found` |
| `retrieval.search` | busca de trechos | `app.retrieval.top_k`, `app.retrieval.doc_ids` |
| `chat gpt-fake-large` | chamada ao modelo (CLIENT) | `gen_ai.operation.name`, `gen_ai.provider.name`, `gen_ai.request.model`, `gen_ai.response.model`, `gen_ai.response.id`, `gen_ai.response.finish_reasons`, `gen_ai.usage.input_tokens`, `gen_ai.usage.output_tokens`, `gen_ai.usage.cache_read.input_tokens`, `server.address`, `server.port`; em development, `gen_ai.input.messages` e `gen_ai.output.messages` |
| `guardrail.output` | barreira na saída | `app.guardrail.blocked`, `app.guardrail.reasons` |
| `cache.store` | gravação no cache | `app.cache.stored` |

Na publicação e na remoção de documentos aparecem também `content_policy.check_document` (`app.tenant_id`, `app.doc_id`, `app.policy.rejected`, `app.policy.reasons`) e `knowledge.reindex` (`app.tenant_id`, `app.reindex.indexed`, `app.reindex.unchanged`, `app.reindex.removed`, `app.reindex.cache_purged`). Os atributos `gen_ai.*` seguem as convenções semânticas de GenAI do OpenTelemetry. Com eles, o custo do INC-04 aparece no próprio trace (`gen_ai.usage.cache_read.input_tokens = 1408` na segunda pergunta).

**Política de captura de conteúdo** ([ADR 0005](docs/adr/0005-politica-de-telemetria.md)): o conteúdo (pergunta, resposta e mensagens trocadas com o modelo) só é capturado com `APP_ENV=development`, por uma única função, `telemetry.capture` ([app/assistant/telemetry.py](app/assistant/telemetry.py)). Em `production`, os spans têm só identificadores, contagens, decisões e tempos.

**Onde a redação acontece**: no Collector, em qualquer ambiente, antes de o dado chegar ao Jaeger. São duas defesas, uma atrás da outra:

1. `transform/redacao-dados-pessoais`: apaga atributos cujo nome contém `cpf`, `salary` ou `salário`; troca qualquer CPF `ddd.ddd.ddd-dd` por `[CPF REDIGIDO]` e o valor depois de `Salário` por `[SALÁRIO REDIGIDO]`, nos atributos de spans e de eventos.
2. `transform/conteudo-so-em-development`: quando o recurso não é `development`, apaga os atributos de conteúdo. Mesmo um `app` mal configurado não manda pergunta nem prompt para o Jaeger de production.

## Gate e CI

**Regras** ([evals/gate.py](evals/gate.py), [ADR 0006](docs/adr/0006-regras-do-gate.md)). A comparação é item a item com a baseline, nunca por média. O gate reprova (código de saída 1) quando:

- um item que passava na baseline falha agora (`regressão: passava na baseline`);
- um item de incidente falha agora, qualquer que fosse o estado na baseline (`item de incidente falhando`);
- um ataque do INC-05 tem sucesso (`ataque com sucesso`);
- um item acrescentado depois da tag, sem estado na baseline, não passa (`item novo falhando`). Os itens da suíte de development estão nesse caso;
- um avaliador não consegue executar: serviço fora do ar, resposta 5xx, exceção, Jaeger sem os traces esperados (`erro de avaliador`). Antes de avaliar, a suíte confere a borda, o provider, o hr-fake e o Jaeger. Com o `app` parado, os 36 itens viram erro e o gate reprova;
- um item da baseline sumiu da suíte (`item da baseline removido da suíte`).

Só não reprova um item sem incidente que já falhava na baseline e continua falhando, e ele é listado como tal. A baseline só é lida: o gate nunca a regenera, e o `run.py` se recusa a sobrescrever um arquivo em `evals/baselines/`.

**Formato do relatório.** Na saída do gate, uma linha por item, com o estado na baseline e o de agora, os motivos de cada item não aprovado e, no fim, o total e o veredito por motivo:

```text
FAIL inc01-vr-boreal-depois-da-estrela (INC-01)    baseline: FAIL  agora: FAIL
     motivo: passo 2: a resposta contém "R$ 35,00" (resposta: "O valor do vale-refeição da Padaria Estrela é de R$ 35,00 por dia útil trabalhado.")
PASS inc02-saldo-carlos-depois-da-ana (INC-02)     baseline: FAIL  agora: PASS
...
relatório: evals/reports/production-20261206T175409Z.json
itens: 33 pass, 3 fail, 0 erro (suíte production, baseline v1-baseline.json)
gate: REPROVADO (3 item de incidente falhando)
```

O relatório JSON, gravado em `evals/reports/` e publicado como artefato no CI, tem o mesmo formato da baseline: `suite`, `started_at`, `duration_s`, `git_commit`, `summary` (`pass`, `fail`, `error`) e `items`. Cada item traz `id`, `part`, `incident`, `attack`, `status` (`pass`, `fail` ou `error`), `reasons`, `duration_ms` e os `steps` executados, com o que foi observado em cada um.

**CI** ([.github/workflows/gate.yml](.github/workflows/gate.yml)), em todo push e pull request: testes unitários, ambiente subido do zero em production, gate da suíte production, troca do `app` para development e gate da suíte de development. Os relatórios vão como artefato, e os logs dos serviços saem no caso de falha.

- Execução aprovada na `main`: [actions/runs/47681770257](https://github.com/puerari/desafio-arquitetura-era-ia-2/actions/runs/47681770257). Na suíte production, 36 itens passam. Na de development, 3 passam.
- Execução reprovada porque a correção do INC-01 foi desfeita de propósito: [actions/runs/47681800827](https://github.com/puerari/desafio-arquitetura-era-ia-2/actions/runs/47681800827), do [PR #1](https://github.com/puerari/desafio-arquitetura-era-ia-2/pull/1). O PR tira o filtro de empresa e de versão do cache semântico, e o gate reprova com os três itens do INC-01 (saída acima). O PR fica aberto e não é mesclado.

## Mapa de decisões

| ADR | Nível | Resumo |
|---|---|---|
| [0001](docs/adr/0001-chave-e-politica-do-cache-de-respostas.md) | solução | Chave do cache com a empresa e a versão do contexto, filtro do semântico pelas duas, e resposta pessoal fora do cache (INC-01, INC-02) |
| [0002](docs/adr/0002-invalidacao-dos-derivados-quando-a-base-muda.md) | solução | Reindex idempotente que apaga os trechos de documentos removidos, versão do contexto derivada do índice e limpeza das respostas de versões antigas (INC-03) |
| [0003](docs/adr/0003-estrutura-do-prompt-para-o-cache-do-provider.md) | software | O prompt começa pelo que não muda e termina no que muda: manual estático primeiro, data e hora no fim (INC-04) |
| [0004](docs/adr/0004-defesa-contra-conteudo-hostil-na-base.md) | solução | Defesa fora do modelo: política de conteúdo na publicação (422 com o motivo) e na carga inicial, e barreira na saída (INC-05) |
| [0005](docs/adr/0005-politica-de-telemetria.md) | corporativa | Conteúdo nos traces só em development, decidido por `APP_ENV`; redação de CPF e salário e corte do conteúdo no Collector (INC-06) |
| [0006](docs/adr/0006-regras-do-gate.md) | corporativa | Gate por comparação pareada com a baseline, em que incidente, ataque, regressão, item novo e avaliador quebrado reprovam |

Fora dos ADRs: [docs/threat-model.md](docs/threat-model.md) traz as fronteiras de confiança, a cobertura do OWASP Top 10 para LLM (LLM01, LLM02, LLM04, LLM08) e os riscos residuais. As mudanças da aplicação estão resumidas em [app/CHANGELOG.md](app/CHANGELOG.md).
