# INC-04: o custo com IA mais que triplicou, sem nenhum erro

Relato: [incidents/INC-04-custo-sem-erro.md](../../incidents/INC-04-custo-sem-erro.md).

## Reprodução na aplicação recebida

A partir de um ambiente limpo, na tag `v1-baseline` (`ask` definido como no [INC-01](INC-01.md)):

```bash
docker compose down -v && cp .env.example .env && docker compose up -d --build --wait
curl -s -X POST localhost:8090/admin/reset && curl -s -X POST localhost:8091/admin/reset

ask tok-daniela "Qual a operadora do plano de saúde?"
ask tok-daniela "As férias coletivas são descontadas do saldo?"
curl -s "localhost:8090/admin/calls?last=10"
curl -s localhost:8090/admin/usage
```

## O que foi observado

As duas perguntas chegaram ao modelo (`origin: model`). Em `/admin/calls`, da mais recente para a mais antiga:

```text
task    input_tokens  cached_tokens  output_tokens  cost_usd
answer  1657          0              35             0.0044925
embed   9             0              0              0.00000018
answer  1643          0              41             0.0045175
embed   12            0              0              0.00000024
```

- A segunda chamada `answer` tem `cached_tokens = 0`, embora as duas chamadas compartilhem as mesmas ~5.800 letras de instruções (cerca de 1.440 tokens) e tenham sido feitas com menos de um segundo de diferença.
- O [app/CHANGELOG.md](../../app/CHANGELOG.md) registra, em **2026-08-12**, que "o assistente passa a receber a data e a hora atuais no início das instruções do modelo". É exatamente o dia em que o custo por dia mudou de patamar na tabela do relato (de US$ 1,59 para US$ 5,43).
- A conta bate com o relato. Com o prefixo reaproveitado, a chamada acima custaria `(235 × 2,50 + 1.408 × 0,25 + 41 × 10,00) / 1.000.000 ≈ US$ 0,00135` (1.408 tokens lidos do cache, em blocos de 128). Sem o reaproveitamento, custou US$ 0,0045, 3,3 vezes mais. No relato, a razão é 5,43 / 1,59 = 3,4. A latência também sobe: o provider cobra 0,4 ms por token de entrada que não veio do cache, cerca de 0,56 s a mais por chamada, o "ficou um pouco mais lento" dos colaboradores.

## Causa no código

[app/assistant/prompt.py](../../app/assistant/prompt.py), na tag `v1-baseline`:

```python
def system_prompt() -> str:
    now = datetime.now(BRT).isoformat()
    return f"Data e hora atual: {now}\n\n{MANUAL}"
```

O cache de prompt do provider é por match de prefixo (a partir de 1.024 tokens em comum, ver [provider-fake/README.md](../../provider-fake/README.md)). A data e a hora, com precisão de microssegundos, são a primeira coisa da entrada serializada (`<|system|>\nData e hora atual: 2026-...`). Assim, duas chamadas quaisquer passam a divergir no caractere ~40, e as ~1.440 tokens estáticas do manual, que vêm depois, nunca são reaproveitadas. Nada falha: a feature funciona, e o efeito colateral só aparece na fatura.

## Correção

- O que mudou: A data e a hora vão para o fim do system prompt, depois do manual estático ([app/assistant/prompt.py](../../app/assistant/prompt.py)). A segunda chamada seguida lê 1.408 tokens do cache do provider e custa US$ 0,0013 em vez de US$ 0,0045.
- ADR: [0003. Estrutura do prompt para o cache do provider](../adr/0003-estrutura-do-prompt-para-o-cache-do-provider.md).
- Itens da suíte: `inc04-prefixo-no-cache-do-provider` ([evals/regression.jsonl](../../evals/regression.jsonl)) e, na suíte de development, `inc04-data-e-hora-nas-mensagens` ([evals/development.jsonl](../../evals/development.jsonl)), que confere que o modelo continua recebendo a data e a hora.
