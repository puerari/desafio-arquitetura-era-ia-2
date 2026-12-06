# 0003. Montar o prompt com o estático primeiro e o que muda a cada chamada no fim

- Status: aceita
- Data: 2026-12-06
- Nível: software
- Incidente: [INC-04](../incidents/INC-04.md)

## Contexto

A fatura do provider mais que triplicou a partir de 12/08 (de US$ 1,59 para US$ 5,43 por dia), com o mesmo volume de chamadas e sem nenhum erro. O [app/CHANGELOG.md](../../app/CHANGELOG.md) registra, em 2026-08-12, a data e a hora atuais "no início das instruções do modelo".

O cache de prompt do provider é por match de prefixo: a partir de 1.024 tokens em comum com uma chamada dos últimos 5 minutos, o prefixo é cobrado a 10% do preço. Com `Data e hora atual: <ISO com microssegundos>` como primeira linha do system prompt, duas chamadas divergiam no caractere ~40, e as ~1.440 tokens estáticas do manual nunca eram reaproveitadas. Em `/admin/calls`, a segunda de duas perguntas seguidas tinha `cached_tokens = 0`.

A restrição: o modelo continua recebendo a data e a hora em toda chamada (feature de 12/08).

## Opções consideradas

1. Arredondar a data para o dia ou a hora no início do prompt. Recupera o cache só dentro da janela e muda a feature (o produto pediu data e hora).
2. Mandar a data numa mensagem separada, depois do system prompt. Funciona, mas o formato da tarefa de resposta do provider exige que a mensagem do usuário comece por `TASK: answer`, e uma mensagem a mais é uma peça a mais para o modelo interpretar.
3. Manter a data no system prompt, depois do manual estático. O prefixo comum passa a ser o manual inteiro, e a parte variável (data, pergunta, empresa, contexto) fica no fim.

## Decisão

Opção 3, em [app/assistant/prompt.py](../../app/assistant/prompt.py). O system prompt é `MANUAL + "\nData e hora atual: <ISO em segundos>\n"`. A regra fica registrada na docstring de `system_prompt`: **o que é igual em toda chamada vem primeiro, e o que muda vem depois, na ordem do menos para o mais variável.** A precisão passa a segundos: os microssegundos não acrescentavam nada para "prazos de solicitação de férias".

A conta: a entrada serializada começa com `<|system|>\n` mais as 5.759 letras do manual, ou seja, ~1.442 tokens de prefixo comum, que em blocos de 128 dão 1.408 tokens lidos do cache. Numa chamada típica de ~1.650 tokens de entrada e ~40 de saída, o custo cai de `(1.650 × 2,50 + 40 × 10,00) / 10⁶ ≈ US$ 0,0045` para `(242 × 2,50 + 1.408 × 0,25 + 40 × 10,00) / 10⁶ ≈ US$ 0,0014`. A razão de 3,3 é a mesma do relato.

## Consequências

- Melhor: o custo por chamada volta ao patamar de antes de 12/08, e a latência cai ~0,56 s por chamada, já que o provider cobra 0,4 ms por token de entrada que não veio do cache.
- Pior: nada funcional. A data passa a ser a última linha das instruções, não a primeira.
- Passa a vigiar: o manual precisa continuar acima de 1.024 tokens para haver cache. Encurtá-lo, ou pôr qualquer coisa variável antes dele (nome da empresa, id da requisição), quebra o cache em silêncio. Por isso o item `inc04-prefixo-no-cache-do-provider` fica no gate.

## Evidência

Item `inc04-prefixo-no-cache-do-provider` ([evals/regression.jsonl](../../evals/regression.jsonl)): falha na baseline (`cached_tokens=0`) e passa na main. Na suíte de development, o item `inc04-data-e-hora-nas-mensagens` ([evals/development.jsonl](../../evals/development.jsonl)) confere no trace que as mensagens enviadas ao modelo contêm `Data e hora atual` com data e hora ISO.

```text
curl -s -X POST localhost:8090/admin/reset
ask tok-daniela "Qual a operadora do plano de saúde?"
ask tok-daniela "As férias coletivas são descontadas do saldo?"
curl -s "localhost:8090/admin/calls?last=10"
  answer  input_tokens=1641  cached_tokens=1408  cost_usd=0.0013445    <- a segunda pergunta
  answer  input_tokens=1643  cached_tokens=0     cost_usd=0.0044575    <- a primeira (nada em cache ainda)
```

No Jaeger, o span `chat gpt-fake-large` traz `gen_ai.usage.cache_read.input_tokens = 1408`.
