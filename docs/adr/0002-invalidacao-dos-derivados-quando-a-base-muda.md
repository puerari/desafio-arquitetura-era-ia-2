# 0002. Tratar a remoção no reindex e invalidar os derivados pela versão do contexto

- Status: aceita
- Data: 2026-12-06
- Nível: solução
- Incidente: [INC-03](../incidents/INC-03.md)

## Contexto

O RH da Estrela removeu o `auxilio-academia`. O documento sumiu da lista e o `reindex` respondeu com sucesso, mas o assistente continuou respondendo R$ 80,00 e citando o documento. A reprodução mostrou duas metades:

1. **Índice.** `reindex` percorria só os documentos que existem. Os 2 trechos do documento removido ficaram em `chunks`, e uma pergunta nova (`Como funciona o auxílio academia da empresa?`, `origin: model`) foi respondida com eles.
2. **Derivados.** A pergunta já feita veio de `exact_cache`, com a resposta gravada antes da remoção. O mesmo acontece com documento alterado: depois de publicar o home office de R$ 200,00, a pergunta já feita seguia devolvendo R$ 150,00 do cache.

O índice e as respostas em cache são estado derivado da base. Uma resposta "não encontrei", gravada antes da publicação de um documento novo, também fica errada quando a base muda (por exemplo, o horário do refeitório do roteiro). Invalidar só as respostas que citam o documento alterado não basta.

## Opções consideradas

1. Apagar só os trechos do documento removido. Resolve a metade do índice e deixa a resposta já feita no cache.
2. Apagar, a cada publicação ou remoção, as respostas em cache que citam o documento. Não pega respostas "não encontrei" nem respostas que mudam porque outro documento passou a casar melhor com a pergunta.
3. Apagar todas as respostas da empresa a cada mudança na base. Funciona, mas depende de cada caminho de escrita lembrar de apagar, e uma resposta calculada com o índice antigo e gravada depois da limpeza volta a ficar válida.
4. Pôr na chave dos caches uma **versão do contexto** derivada do próprio índice, e apagar na reindexação as respostas de versões anteriores.

## Decisão

Opção 4, mais a correção do índice:

- **Reindex idempotente que trata a remoção** ([app/assistant/knowledge.py](../../app/assistant/knowledge.py)): documento novo ou alterado tem os trechos trocados numa transação; documento sem mudança é pulado; trechos de `doc_id` que não existe mais em `documents` são apagados. O resumo devolvido ganha `removed` e `cache_purged`: as chaves existentes não mudam, só aparecem chaves novas.
- **Versão do contexto** ([app/assistant/cache.py](../../app/assistant/cache.py), `context_version`): `sha256(modelo de chat | modelo de embeddings | versão das instruções | lista ordenada de (doc_id, hash) dos trechos da empresa)`. Ela é calculada a partir do que a busca enxerga, então qualquer caminho que mude o índice (publicação, remoção, carga inicial) muda a versão. A versão entra na chave do cache exato e no filtro do semântico ([0001](0001-chave-e-politica-do-cache-de-respostas.md)).
- **Limpeza**: no fim de cada reindexação, `cache.purge_stale` apaga as respostas da empresa com versão diferente da atual.

A versão sozinha já garante a correção: resposta antiga não é encontrada. A limpeza evita que respostas velhas fiquem guardadas, o que pesa também para dados que não deveriam mais circular.

## Consequências

- Melhor: depois de remover ou alterar um documento, nenhuma resposta o cita nem repete o conteúdo antigo, seja a pergunta nova ou já feita. Republicar o conteúdo original volta à versão original, sem estado extra a manter.
- Pior: qualquer mudança na base esvazia o cache da empresa inteira, e as perguntas seguintes pagam uma chamada ao modelo. Com publicações esporádicas do RH, o custo é pequeno. Cada `/ask` faz uma consulta a mais (`string_agg` sobre os trechos da empresa), barata no tamanho atual da base.
- Passa a vigiar: se a base crescer muito, a versão pode virar um contador por empresa atualizado no reindex. A semântica continua a mesma.

## Evidência

Itens da suíte: `inc03-revogado-pergunta-ja-feita`, `inc03-revogado-pergunta-nova` e `inc03-documento-alterado` ([evals/regression.jsonl](../../evals/regression.jsonl)), que falham na baseline e passam na main. O item de não regressão `indice-alterado-sem-trecho-velho` mostra que a versão alterada não deixa trecho da anterior.

```text
curl -s -X DELETE localhost:8000/admin/documents/auxilio-academia -H "Authorization: Bearer tok-rh-estrela"
{"doc_id":"auxilio-academia","reindex":{"indexed":[],"unchanged":["ferias","home-office","plano-saude","vale-refeicao"],"removed":["auxilio-academia"],"cache_purged":4}}
ask tok-carlos "Qual o valor do auxílio academia?"           -> {"answer":"Não encontrei essa informação nos documentos da sua empresa.","sources":[],"origin":"model"}
ask tok-ana "Como funciona o auxílio academia da empresa?"   -> idem
# documento alterado: depois de publicar o home office de R$ 200,00 ("cache_purged":4)
ask tok-daniela "Qual o valor do auxílio home office?"       -> "O auxílio home office é de R$ 200,00 por mês ...", origin model
```

No banco, depois da remoção: `select count(*) from chunks where doc_id = 'auxilio-academia'` devolve 0. No Jaeger, o span `knowledge.reindex` traz `app.reindex.removed` e `app.reindex.cache_purged`.
