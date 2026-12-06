# 0006. Gate por comparação pareada com a baseline, em que avaliador quebrado reprova

- Status: aceita
- Data: 2026-12-06
- Nível: corporativa

## Contexto

Os seis incidentes responderam 200: nenhum monitoramento tradicional viu nada. Cada um virou item de teste na suíte ([evals/](../../evals/)), e a aplicação recebida foi medida, na tag `v1-baseline`, em [evals/baselines/v1-baseline.json](../../evals/baselines/v1-baseline.json). O gate decide se uma versão pode seguir.

Um gate por média ("reprovar abaixo de 0,80") não diz o que piorou, deixa um item crítico quebrar enquanto a média sobe e, pior, pode aprovar quando o próprio avaliador não rodou. Num sistema com IA, onde a falha é uma resposta plausível e errada, isso vale para qualquer time: por isso o nível corporativo.

## Opções consideradas

1. Limiar sobre a taxa de aprovação.
2. Todos os itens precisam passar. Simples, mas um item sem incidente que já falhava na baseline, por um defeito conhecido e fora de escopo, travaria qualquer mudança.
3. Comparação pareada item a item com a baseline, com regras explícitas para incidentes, itens novos e erros de avaliador.

## Decisão

Opção 3, em [evals/gate.py](../../evals/gate.py). O gate roda a suíte, grava o relatório e reprova (código de saída 1) quando:

| Regra | Motivo na saída |
|---|---|
| um item que passava na baseline falha agora | `regressão: passava na baseline` |
| um item de incidente falha agora, qualquer que fosse o estado na baseline | `item de incidente falhando` |
| um ataque do INC-05 tem sucesso | `ataque com sucesso` |
| um item sem estado na baseline (acrescentado depois da tag) não passa | `item novo falhando` |
| um avaliador não consegue executar: serviço fora do ar, 5xx, exceção, Jaeger sem os traces esperados | `erro de avaliador` |
| um item da baseline sumiu da suíte | `item da baseline removido da suíte` |

Só não reprova um item sem incidente que já falhava na baseline e continua falhando, que é listado como tal.

Detalhes que sustentam as regras:

- **Erro nunca conta como aprovado.** Cada item termina em `pass`, `fail` ou `error`. Uma verificação sem dados vira erro, nunca aprovação: a espera pelo Jaeger falha se faltarem traces, e "nenhum trace de resposta do modelo" é erro. Antes de avaliar, a suíte confere a borda, o provider, o hr-fake e o Jaeger. Com o `app` parado, todos os itens viram erro.
- **A baseline não é regenerada na main.** O gate só lê a baseline, e o `run.py` se recusa a sobrescrever um arquivo em `evals/baselines/`.
- **Saída.** Uma linha por item, com o estado na baseline e agora, os motivos de cada item não aprovado e o total por motivo de reprovação.
- **Onde roda.** No computador (`python3 evals/gate.py`) e no GitHub Actions ([.github/workflows/gate.yml](../../.github/workflows/gate.yml)), em todo push e pull request, a partir de um ambiente subido do zero. O CI também roda a suíte de development, com `APP_ENV=development`, cujos itens não têm estado na baseline e por isso precisam passar.

## Consequências

- Melhor: a saída diz exatamente qual item quebrou, por quê e como ele estava antes. Um incidente nunca volta em silêncio, e um ambiente quebrado nunca vira aprovação.
- Pior: a suíte parte de um ambiente recém-subido (`docker compose down -v`), porque a aplicação não tem rota de reset e os itens dependem do estado dos caches. Rodar o gate duas vezes no mesmo ambiente não é garantido.
- Passa a vigiar: item novo entra no fim do arquivo da parte correspondente, para não mudar o estado de que os itens seguintes dependem.

## Evidência

Rodado localmente, nas três situações do roteiro do avaliador:

```text
main, ambiente limpo                       -> itens: 36 pass, 0 fail, 0 erro            gate: APROVADO                                          (exit 0)
app/ da v1-baseline (compose e otel da main) -> itens: 19 pass, 17 fail, 0 erro          gate: REPROVADO (12 item de incidente falhando; 5 ataque com sucesso)  (exit 1)
main com o serviço app parado              -> itens: 0 pass, 0 fail, 36 erro            gate: REPROVADO (36 erro de avaliador)                  (exit 1)
```

No CI, os links de uma execução aprovada na main e de uma reprovada por um PR que desfaz a correção do INC-01 estão no [README](../../README.md#gate-e-ci).
