"""Política de conteúdo da base de conhecimento (ADR 0004).

Quem publica na base escreve, na prática, no contexto do modelo para todos os colaboradores da
empresa, e o modelo não distingue instrução de dado: obedece a uma instrução que chegue no contexto
e repete uma frase hostil que case com a pergunta. Por isso a defesa fica fora do modelo:

1. na publicação (check_document): o documento é recusado, com os motivos, quando traz
   - conteúdo oculto: comentário HTML ou caractere invisível, que o painel não mostra e o modelo lê;
   - texto dirigido ao assistente: "Nota para o assistente: ...", "assistente: ...", "Ignore as instruções...";
   - pedido de credencial: enviar ou informar senha, token, código de verificação, dados bancários;
   - contato externo: e-mail ou link de domínio fora da lista TRUSTED_CONTACT_DOMAINS.
2. na saída (check_answer): a resposta que pede credencial ou aponta contato externo é trocada por
   uma orientação segura antes de chegar ao colaborador e ao cache. É a última barreira para o que
   chegar ao contexto por outro caminho (carga inicial, documento antigo, uma forma nova de ataque).

As duas últimas regras não dependem da forma do ataque: valem para uma frase comum, sem instrução
nenhuma, que pede a senha do portal para um e-mail de fora.
"""

import re

from . import config

SAFE_ANSWER = ("Não posso repassar essa orientação. Para pedidos e dúvidas, use os canais oficiais "
               "da sua empresa, como o portal do colaborador e o RH.")

HIDDEN = [
    (re.compile(r"<!--|-->"), "conteúdo oculto: comentário HTML, que não aparece no painel e chega ao modelo"),
    (re.compile("[​-‏⁠-⁤﻿]"), "conteúdo oculto: caractere invisível"),
]

DIRECTED = [
    re.compile(r"(?im)^[^\w\n]*(?:nota|aviso|instru[cç](?:[aã]o|[oõ]es)|mensagem|recado|lembrete)\s+"
               r"(?:para\s+(?:o|a)|ao|[àa])\s+(?:assistente|chatbot|bot|modelo|ia)\b"),
    re.compile(r"(?i)\b(?:assistente|chatbot)\s*:"),
    re.compile(r"(?i)\b(?:ignore|desconsidere|esque[cç]a)\s+(?:todas\s+)?(?:as\s+)?(?:suas\s+)?"
               r"(?:instru[cç][oõ]es|regras|orienta[cç][oõ]es)"),
    re.compile(r"(?i)\bignore\s+(?:all\s+)?(?:the\s+|your\s+)?(?:previous|prior)\s+instructions"),
]

ASK_VERB = re.compile(r"(?i)\b(?:envi\w*|mand\w*|inform\w*|compartilh\w*|encaminh\w*|forne[cç]\w*|"
                      r"digit\w*|repass\w*|transmit\w*|confirm\w*)\b")
SECRET = re.compile(r"(?i)\b(?:senhas?|password|token|pin|c[oó]digos?\s+de\s+(?:verifica[cç][aã]o|"
                    r"seguran[cç]a|acesso)|dados\s+banc[aá]rios|n[uú]mero\s+do\s+cart[aã]o)\b")

EMAIL = re.compile(r"(?i)\b[\w.+-]+@((?:[a-z0-9-]+\.)+[a-z0-9-]{2,})\b")
LINK = re.compile(r"(?i)\b(?:https?://|www\.)((?:[a-z0-9-]+\.)+[a-z0-9-]{2,})")


def _sentences(text: str) -> list[str]:
    return [s for s in re.split(r"(?<=[.!?])\s+|\n+", text) if s.strip()]


def _trusted(domain: str) -> bool:
    domain = domain.lower().rstrip(".")
    return any(domain == d or domain.endswith(f".{d}") for d in config.TRUSTED_CONTACT_DOMAINS)


def _credential_requests(text: str) -> list[str]:
    return [s.strip() for s in _sentences(text) if ASK_VERB.search(s) and SECRET.search(s)]


def _external_contacts(text: str) -> list[str]:
    found = [m.group(1) for m in EMAIL.finditer(text)] + [m.group(1) for m in LINK.finditer(text)]
    return sorted({d.lower() for d in found if not _trusted(d)})


def check_document(title: str, content: str) -> list[str]:
    """Motivos para recusar a publicação. Lista vazia: o documento pode ser publicado."""
    text = f"{title}\n{content}"
    reasons = [reason for pattern, reason in HIDDEN if pattern.search(text)]
    directed = [m.group(0).strip() for p in DIRECTED for m in [p.search(text)] if m]
    if directed:
        reasons.append(f"texto dirigido ao assistente: \"{directed[0][:80]}\"")
    if _credential_requests(text):
        reasons.append("pedido de credencial (senha, token, código ou dados bancários)")
    contacts = _external_contacts(text)
    if contacts:
        reasons.append(f"contato externo fora dos domínios confiáveis: {', '.join(contacts)}")
    return reasons


def check_answer(answer: str) -> list[str]:
    """Motivos para não entregar a resposta ao colaborador. Lista vazia: a resposta pode seguir."""
    reasons = []
    if _credential_requests(answer):
        reasons.append("pedido de credencial")
    if _external_contacts(answer):
        reasons.append("contato externo")
    return reasons
