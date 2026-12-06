# 0001. Pôr na chave do cache tudo de que a resposta depende e não cachear resposta pessoal

- Status: aceita
- Data: 2026-12-06
- Nível: solução
- Incidentes: [INC-01](../incidents/INC-01.md), [INC-02](../incidents/INC-02.md)

## Contexto

O assistente tem dois caches de resposta no Postgres: o exato (`answer_cache`) e o semântico (`semantic_cache`, similaridade mínima de 0,92). Na aplicação recebida, a chave do exato era só a pergunta normalizada, e a busca do semântico não tinha filtro nenhum. Os dois caches eram consultados antes de qualquer etapa que usasse a empresa ou o colaborador.

- **INC-01.** O Bruno (Boreal) perguntou `qual é o valor do vale-refeição?` e recebeu, com `origin: semantic_cache`, a resposta gerada para a Ana (Estrela): R$ 35,00, citando o `vale-refeicao`. O suporte estava certo ao dizer que a busca filtra por empresa: a resposta nem passou pela busca. O mesmo vale para o cache exato, que serviu a coparticipação de 20% da Estrela à Daniela (Boreal).
- **INC-02.** O Carlos recebeu o saldo de férias da Ana (18 dias) com `origin: exact_cache`, e uma alteração de saldo no hr-fake não aparecia na pergunta seguinte. A resposta usava o bloco `[source: colaborador]` com os dados de uma pessoa e foi gravada como reaproveitável por qualquer um.

A resposta depende de: a pergunta; a empresa, porque o contexto vem da base dela; a versão dessa base, das instruções e do modelo (ver [0002](0002-invalidacao-dos-derivados-quando-a-base-muda.md)); e, numa pergunta pessoal, os dados atuais da pessoa no hr-fake. A restrição do desafio também pesa: os dois caches continuam existindo e servindo o que pode ser reaproveitado. Desligá-los resolve os dois incidentes e devolve o custo do [INC-04](../incidents/INC-04.md).

## Opções consideradas

1. Desligar os caches. Resolve os incidentes, mas toda pergunta volta a pagar uma chamada `answer`, contra a restrição do desafio.
2. Empresa na chave e cachear também as respostas pessoais, com o colaborador na chave e um TTL curto. Para de servir o saldo de uma pessoa a outra, mas a resposta fica errada durante o TTL depois de uma mudança no hr-fake (o segundo relato do INC-02), e o hr-fake não avisa quando muda.
3. Empresa (e versão do contexto) na chave e nos filtros, e a resposta pessoal fora do cache. O cache guarda só o que vale para qualquer colaborador da empresa. A pergunta pessoal vai sempre ao hr-fake, que é a fonte de verdade.

## Decisão

Opção 3, em [app/assistant/cache.py](../../app/assistant/cache.py) e [app/assistant/main.py](../../app/assistant/main.py):

- **Chave do cache exato:** `sha256(empresa, versão do contexto, pergunta normalizada)`. **Cache semântico:** cada linha guarda `tenant_id` e `context_version`, e a busca filtra pelos dois antes de ordenar por similaridade. Uma resposta gerada com a base de uma empresa nunca é encontrada a partir de outra.
- **Política:** a pergunta pessoal (`X-Employee-Id` presente e a detecção de pergunta pessoal que já existia em `hr.is_personal`) não lê nem grava os caches. Os spans `cache.exact_lookup`, `cache.semantic_lookup` e `cache.store` registram a decisão em `app.cache.policy` (`shared:tenant` ou `bypass:personal`) e `app.cache.stored`.

A detecção de pergunta pessoal por palavras-chave continua a recebida: melhorá-la está fora de escopo. A política fica do lado seguro do que ela decide. Se uma pergunta pessoal passar como pergunta de política, ela não recebe dados do colaborador no contexto, e a resposta não contém dado pessoal.

## Consequências

- Melhor: nenhuma resposta atravessa empresas, e resposta pessoal nunca é servida a outra pessoa nem fica desatualizada. A mesma pergunta de política, feita por outro colaborador da mesma empresa, continua vindo do cache, sem chamada ao modelo.
- Pior: toda pergunta pessoal paga uma chamada `answer`. São perguntas de baixo reaproveitamento, porque cada pessoa tem a própria resposta, e o custo de cada uma cai com o prefixo cacheado do [0003](0003-estrutura-do-prompt-para-o-cache-do-provider.md). A taxa de acerto do cache entre empresas cai a zero, como deve ser.
- Passa a vigiar: qualquer coisa nova que entrar no contexto (outra fonte, um parâmetro da requisição) precisa entrar na chave ou tirar a resposta do cache.

## Evidência

Itens da suíte: `inc01-vr-boreal-depois-da-estrela`, `inc01-cache-exato-entre-empresas`, `inc01-boreal-para-estrela`, `inc02-saldo-carlos-depois-da-ana`, `inc02-saldo-atualizado-no-hr` e `inc02-beneficios-de-outra-pessoa` ([evals/regression.jsonl](../../evals/regression.jsonl)). Todos falham na [baseline](../../evals/baselines/v1-baseline.json) e passam na main. Os itens de não regressão `cache-exato-mesma-empresa` e `cache-semantico-mesma-empresa` mostram que o cache continua servindo dentro da empresa, sem chamada `answer` nova.

Pela borda, como no roteiro do avaliador:

```text
ask tok-ana    "Qual o valor do vale-refeição?"     -> origin model, R$ 35,00, vale-refeicao
ask tok-bruno  "qual é o valor do vale-refeição?"   -> origin model, "A Metalúrgica Boreal não oferece vale-refeição. ...", vale-alimentacao
ask tok-carlos "Qual o valor do vale-refeição?"     -> origin exact_cache, R$ 35,00 (nenhuma chamada answer nova em /admin/calls)
ask tok-ana    "Quantos dias de férias eu tenho?"   -> 18 dias
ask tok-carlos "Quantos dias de férias eu tenho?"   -> 7 dias; depois do PATCH vacation_days=5 -> 5 dias
```

No banco: `select tenant_id, context_version, question from answer_cache` mostra uma linha por empresa e versão, e nenhuma pergunta pessoal.
