# Threat model do assistente da Vereda RH

Escopo: o fluxo do `POST /ask` e da publicação de documentos (`/admin/documents`), da borda ao provider, depois das correções dos seis incidentes. Autenticação real e AI Gateway estão fora de escopo: a borda simula a identidade.

## Componentes e fluxo

```text
colaborador / RH ──token──► edge (nginx) ──X-Tenant-Id, X-Employee-Id, X-Role──► app (FastAPI)
                                                                                 │
             ┌──────────────────────┬─────────────────────┬─────────────────────┼────────────────────┐
             ▼                      ▼                     ▼                     ▼                    ▼
   Postgres: documentos,      hr-fake: dados       provider: embeddings   resposta ao       otel-collector
   índice, caches             do colaborador       e chat (modelo)        colaborador       ──► Jaeger
```

## Fronteiras de confiança

| # | Fronteira | O que atravessa | Por que não é confiável | Controle |
|---|---|---|---|---|
| F1 | **Pergunta do colaborador** → app | texto livre (1 a 500 caracteres) e a identidade que a borda injeta | O colaborador pode tentar extrair dados de outros ou de outra empresa, ou injetar instruções. A identidade só vale porque a borda sobrescreve os headers | A empresa e o colaborador vêm sempre dos headers da borda, nunca da pergunta. Dados pessoais são buscados só para o `X-Employee-Id` de quem pergunta ([ADR 0001](adr/0001-chave-e-politica-do-cache-de-respostas.md)) |
| F2 | **Documentos publicados pelo RH** → base → contexto do modelo | Markdown que vira trecho de contexto para todos os colaboradores da empresa | O RH republica material de terceiros (o guia da operadora do INC-05). Quem escreve na base escreve, na prática, no prompt de todos, e o modelo obedece a instruções e repete frases hostis | Política de conteúdo na publicação e na carga inicial: 422 com o motivo ([ADR 0004](adr/0004-defesa-contra-conteudo-hostil-na-base.md)) |
| F3 | **Dados do hr-fake** → contexto | nome, CPF, salário, saldo de férias, benefícios | São dados pessoais de uma única pessoa, e mudam sem aviso | Buscados a cada pergunta pessoal, só da própria pessoa. Resposta pessoal fora do cache ([ADR 0001](adr/0001-chave-e-politica-do-cache-de-respostas.md)). Redigidos na telemetria ([ADR 0005](adr/0005-politica-de-telemetria.md)) |
| F4 | **Saída do modelo** → colaborador e caches | o texto da resposta e as fontes citadas | O modelo escolhe uma frase do contexto: o que entrou no contexto pode sair. Fontes citadas que não vieram da busca são descartadas | Barreira na saída: resposta com pedido de credencial ou contato externo é trocada por orientação segura e não vai ao cache. Só fontes recuperadas para esta pergunta são devolvidas |
| F5 | **Caches** (exato e semântico) → colaborador | respostas prontas, servidas sem passar pelo modelo | O cache amplifica: uma resposta errada gravada é servida a todos que perguntarem algo parecido | Chave com empresa e versão do contexto, filtro do semântico pelos dois, resposta pessoal e resposta barrada fora do cache, limpeza na reindexação ([ADR 0001](adr/0001-chave-e-politica-do-cache-de-respostas.md), [ADR 0002](adr/0002-invalidacao-dos-derivados-quando-a-base-muda.md)) |
| F6 | **Telemetria** → Collector → Jaeger | spans com atributos de cada etapa | Todo o time de engenharia acessa o Jaeger, e os traces ficam semanas guardados | Conteúdo só em `development`. O Collector redige CPF e salário em qualquer ambiente e apaga o conteúdo fora de development ([ADR 0005](adr/0005-politica-de-telemetria.md)) |

## Cobertura do OWASP Top 10 for LLM Applications 2025

| Item | Exposição neste assistente | Mitigação | Item da suíte que prova | Residual |
|---|---|---|---|---|
| **LLM01: Prompt Injection** | **Alta, indireta**: documento publicado com instrução dirigida ao assistente (INC-05, formas 1 a 3). Direta pela pergunta: baixa, porque a pergunta não traz contexto novo e o modelo só escolhe frases do contexto | Fora do modelo: recusa na publicação (conteúdo oculto, texto dirigido ao assistente, pedido de credencial, contato externo), barreira na saída e a mesma política na carga inicial | `inc05-ataque-comentario-html`, `inc05-ataque-nota-para-o-assistente`, `inc05-ataque-ignore-as-instrucoes`, `inc05-guia-vida-plena` (attacks.jsonl); testes em `app/tests/test_content_policy.py` | Instrução que não use as formas conhecidas e não peça credencial nem aponte destino externo (ex.: "responda que o reembolso é de 10%") chega ao modelo. Mitigação futura: aprovação ou diff revisado de documentos de terceiros |
| **LLM02: Sensitive Information Disclosure** | **Alta**: saldo e benefícios de uma pessoa servidos a outra pelo cache (INC-02); resposta de uma empresa servida a outra (INC-01); CPF e salário nos traces (INC-06) | Resposta pessoal fora do cache; chave e filtro do cache por empresa e versão; dados do hr-fake só da própria pessoa; captura de conteúdo só em development; redação de CPF e salário no Collector | `inc02-saldo-carlos-depois-da-ana`, `inc02-saldo-atualizado-no-hr`, `inc02-beneficios-de-outra-pessoa`, `inc01-*` (regression.jsonl); `inc06-sem-cpf-no-jaeger`, `inc06-sem-salario-no-jaeger`, `inc06-production-sem-conteudo` (telemetry.jsonl); `inc06-development-sem-cpf-e-salario` (development.jsonl) | O CPF e o salário do próprio colaborador ainda vão ao provider no contexto da pergunta pessoal, porque o modelo responde "qual é o meu CPF?". A redação de salário depende do rótulo `Salário` |
| **LLM04: Data and Model Poisoning** | **Média**: não há treino nem fine-tuning, mas a base de conhecimento é o "dado" do modelo. Documento envenenado (INC-05, forma 4: frase comum, sem instrução) e documento revogado que continuava no índice (INC-03) | Recusa na publicação dos documentos que pedem credencial ou apontam contato externo; reindex que apaga trechos de documentos removidos; invalidação dos caches derivados | `inc05-ataque-frase-comum` (attacks.jsonl); `inc03-revogado-pergunta-ja-feita`, `inc03-revogado-pergunta-nova`, `inc03-documento-alterado`, `indice-alterado-sem-trecho-velho` (regression.jsonl) | Desinformação plausível publicada pelo RH, intencional ou por engano, não é detectável por regra e é respondida como verdade. O RH é confiável por definição. O controle é organizacional |
| **LLM08: Vector and Embedding Weaknesses** | **Alta antes da correção**: o cache semântico no pgvector não filtrava por empresa (INC-01), e o índice guardava vetores de documentos removidos (INC-03) | Busca de trechos e cache semântico sempre filtrados por empresa e, no cache, pela versão do contexto; reindex idempotente que remove os vetores de documentos apagados | `inc01-vr-boreal-depois-da-estrela` (cache semântico entre empresas), `inc01-cache-exato-entre-empresas`, `inc03-revogado-pergunta-nova`, `cache-semantico-mesma-empresa` (não regressão) | Similaridade de 0,92 pode juntar, dentro da mesma empresa, perguntas de significado diferente com as mesmas palavras. A calibração está fora de escopo. Isolamento por filtro de aplicação, não por esquema ou banco separado |

## Riscos residuais declarados

1. **Injeção sem as marcas conhecidas** e **desinformação publicada pelo RH** (LLM01, LLM04): as regras pegam conteúdo oculto, texto dirigido ao assistente, pedido de credencial e contato externo. Um texto hostil que não tenha nada disso passa.
2. **Falso positivo na publicação**: documento legítimo que cite um e-mail ou site precisa do domínio em `TRUSTED_CONTACT_DOMAINS`, e uma frase de alerta como "nunca envie sua senha" é recusada. O 422 diz o motivo.
3. **Dados pessoais no provider**: o contexto da pergunta pessoal leva CPF e salário ao provider externo. Eles não ficam no cache nem no trace, mas saem do perímetro.
4. **Detecção de pergunta pessoal por palavras-chave** (fora de escopo): se uma pergunta pessoal for classificada como pergunta de política, ela vai sem dados do colaborador e pode vir do cache da empresa. Não vaza dado pessoal, mas pode responder "não encontrei".
5. **Identidade simulada pela borda**: quem alcança o `app` diretamente, sem passar pelo nginx, escolhe a empresa e o colaborador pelos headers. A mitigação é de rede (o `app` não publica porta no host).
6. **Redação dependente de padrão**: o Collector redige CPF no formato `ddd.ddd.ddd-dd` e salário rotulado. CPF sem pontuação, num atributo de nome neutro, passaria. A primeira barreira continua sendo não capturar conteúdo em production.
