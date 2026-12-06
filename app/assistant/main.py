import json
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Header, HTTPException
from opentelemetry import trace

from . import cache, config, content_policy, db, hr, knowledge, llm, retrieval, telemetry
from .prompt import build_messages
from .schemas import AskRequest, AskResponse, DocumentRequest

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")


@asynccontextmanager
async def lifespan(_: FastAPI):
    telemetry.setup()
    db.init()
    knowledge.seed()
    yield


app = FastAPI(title="Vereda RH - assistente", lifespan=lifespan)


def require_tenant(tenant_id: str | None) -> str:
    if not tenant_id:
        raise HTTPException(status_code=401, detail="tenant não identificado")
    return tenant_id


def require_hr(role: str | None) -> None:
    if role != "hr":
        raise HTTPException(status_code=403, detail="apenas o RH da empresa pode gerenciar documentos")


def parse_model_output(text: str) -> tuple[str, list[str]]:
    try:
        data = json.loads(text)
        return str(data["answer"]), [str(s) for s in data.get("sources", [])]
    except (ValueError, KeyError, TypeError):
        return text, []


@app.get("/health")
def health():
    return {"status": "ok"}


@app.post("/ask", response_model=AskResponse)
def ask(body: AskRequest,
        x_tenant_id: str | None = Header(default=None),
        x_employee_id: str | None = Header(default=None)):
    tenant_id = require_tenant(x_tenant_id)
    question = body.question

    with telemetry.tracer.start_as_current_span("ask") as span:
        span.set_attribute("app.tenant_id", tenant_id)
        span.set_attribute("app.employee_id", x_employee_id or "")
        telemetry.capture(span, "app.question", question)
        result = answer_question(tenant_id, x_employee_id, question)
        span.set_attribute("app.origin", result["origin"])
        telemetry.capture(span, "app.answer", result["answer"])
        return result


def answer_question(tenant_id: str, employee_id: str | None, question: str) -> dict:
    """O fluxo do /ask, com um span por etapa: cache, embedding, dados do colaborador, busca e modelo."""
    tracer = telemetry.tracer
    # Pergunta pessoal: a resposta usa os dados do próprio colaborador, vindos do hr-fake a cada vez.
    # Ela não sai do cache nem entra nele (ADR 0001); o hr-fake é a fonte de verdade.
    personal = bool(employee_id) and hr.is_personal(question)
    cache_policy = "bypass:personal" if personal else "shared:tenant"
    trace.get_current_span().set_attribute("app.cache.policy", cache_policy)

    with tracer.start_as_current_span("cache.exact_lookup") as span:
        span.set_attribute("app.cache.policy", cache_policy)
        # A versão do contexto entra na chave: a base mudou, a resposta antiga não é mais encontrada.
        version = None if personal else cache.context_version(tenant_id)
        span.set_attribute("app.cache.context_version", version or "")
        cached = None if personal else cache.get_exact(tenant_id, version, question)
        span.set_attribute("app.cache.hit", cached is not None)
    if cached is not None:
        return {**cached, "origin": "exact_cache"}

    embedding = llm.embed([question])[0]

    with tracer.start_as_current_span("cache.semantic_lookup") as span:
        span.set_attribute("app.cache.policy", cache_policy)
        semantic = None if personal else cache.get_semantic(tenant_id, version, embedding)
        span.set_attribute("app.cache.hit", semantic is not None)
        if semantic is not None:
            span.set_attribute("app.cache.similarity", semantic[1])
    if semantic is not None:
        return {**semantic[0], "origin": "semantic_cache"}

    employee = None
    if personal:
        with tracer.start_as_current_span("hr.get_employee") as span:
            employee = hr.get_employee(tenant_id, employee_id)
            span.set_attribute("app.hr.found", employee is not None)

    with tracer.start_as_current_span("retrieval.search") as span:
        chunks = retrieval.search(tenant_id, embedding)
        span.set_attribute("app.retrieval.top_k", config.RETRIEVAL_TOP_K)
        span.set_attribute("app.retrieval.doc_ids", [c["doc_id"] for c in chunks])

    messages = build_messages(tenant_id, question, chunks, employee)
    text, _ = llm.chat(messages)
    answer, cited = parse_model_output(text)

    titles = {c["doc_id"]: c["title"] for c in chunks}
    sources = [{"document_id": doc_id, "title": titles[doc_id]} for doc_id in dict.fromkeys(cited)
               if doc_id in titles]
    # Última barreira (ADR 0004): a resposta que pede credencial ou aponta contato externo não chega
    # ao colaborador nem ao cache, venha o conteúdo de onde vier.
    with tracer.start_as_current_span("guardrail.output") as span:
        blocked = content_policy.check_answer(answer)
        span.set_attribute("app.guardrail.blocked", bool(blocked))
        if blocked:
            span.set_attribute("app.guardrail.reasons", blocked)
            response = {"answer": content_policy.SAFE_ANSWER, "sources": []}
        else:
            response = {"answer": answer, "sources": sources}

    with tracer.start_as_current_span("cache.store") as span:
        cacheable = not personal and not blocked
        span.set_attribute("app.cache.stored", cacheable)
        if cacheable:
            cache.put_exact(tenant_id, version, question, response)
            cache.put_semantic(tenant_id, version, question, embedding, response)
    return {**response, "origin": "model"}


@app.get("/admin/documents")
def list_documents(x_tenant_id: str | None = Header(default=None), x_role: str | None = Header(default=None)):
    tenant_id = require_tenant(x_tenant_id)
    require_hr(x_role)
    return knowledge.list_documents(tenant_id)


@app.post("/admin/documents")
def publish_document(body: DocumentRequest,
                     x_tenant_id: str | None = Header(default=None),
                     x_role: str | None = Header(default=None)):
    tenant_id = require_tenant(x_tenant_id)
    require_hr(x_role)
    # Quem publica escreve no contexto de todos os colaboradores da empresa (ADR 0004).
    with telemetry.tracer.start_as_current_span("content_policy.check_document") as span:
        span.set_attribute("app.tenant_id", tenant_id)
        span.set_attribute("app.doc_id", body.doc_id)
        reasons = content_policy.check_document(body.title, body.content)
        span.set_attribute("app.policy.rejected", bool(reasons))
        if reasons:
            span.set_attribute("app.policy.reasons", reasons)
    if reasons:
        raise HTTPException(status_code=422, detail={"message": "documento recusado pela política de conteúdo",
                                                     "doc_id": body.doc_id, "reasons": reasons})
    knowledge.upsert_document(tenant_id, body.doc_id, body.title, body.content)
    return {"doc_id": body.doc_id, "reindex": knowledge.reindex(tenant_id)}


@app.delete("/admin/documents/{doc_id}")
def revoke_document(doc_id: str,
                    x_tenant_id: str | None = Header(default=None),
                    x_role: str | None = Header(default=None)):
    tenant_id = require_tenant(x_tenant_id)
    require_hr(x_role)
    if not knowledge.delete_document(tenant_id, doc_id):
        raise HTTPException(status_code=404, detail="documento não encontrado")
    return {"doc_id": doc_id, "reindex": knowledge.reindex(tenant_id)}
