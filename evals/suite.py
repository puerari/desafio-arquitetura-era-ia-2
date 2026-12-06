"""Suíte de avaliação do assistente da Vereda RH.

Roda contra o ambiente do compose, pela borda, com avaliadores determinísticos em código.
Só usa a biblioteca padrão do Python, para rodar no host e no CI sem instalar nada.

Cada item tem um resultado:
- pass: todas as verificações passaram;
- fail: alguma verificação reprovou (o comportamento da aplicação está errado);
- error: o avaliador não conseguiu executar (serviço fora do ar, resposta 5xx, exceção).
  Um avaliador quebrado nunca conta como aprovado.
"""

from __future__ import annotations

import json
import os
import re
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
EVALS = ROOT / "evals"

EDGE_URL = os.environ.get("EDGE_URL", "http://localhost:8000")
PROVIDER_URL = os.environ.get("PROVIDER_URL", "http://localhost:8090")
HR_URL = os.environ.get("HR_URL", "http://localhost:8091")
JAEGER_URL = os.environ.get("JAEGER_URL", "http://localhost:16686")
SERVICE_NAME = os.environ.get("OTEL_SERVICE_NAME", "vereda-assistant")

# Cada suíte é uma lista ordenada de arquivos. A ordem importa: os itens partem de um ambiente
# recém-subido (docker compose down -v) e alguns dependem do que os anteriores deixaram nos caches.
SUITES = {
    "production": [("golden", "golden.jsonl"), ("regression", "regression.jsonl"),
                   ("attack", "attacks.jsonl"), ("telemetry", "telemetry.jsonl")],
    "development": [("development", "development.jsonl")],
}

# Atributos que carregam conteúdo (pergunta, mensagens enviadas ao modelo, resposta).
CONTENT_KEYS = {"app.question", "app.prompt", "app.answer", "gen_ai.input.messages",
                "gen_ai.output.messages", "gen_ai.system_instructions"}


class EvaluatorError(Exception):
    """O avaliador não conseguiu executar: o item vira error, nunca pass."""


@dataclass
class Http:
    status: int
    body: object
    text: str


def http(method: str, url: str, payload: dict | None = None, headers: dict | None = None,
         timeout: float = 30.0) -> Http:
    data = json.dumps(payload, ensure_ascii=False).encode() if payload is not None else None
    request = urllib.request.Request(url, data=data, method=method)
    request.add_header("Content-Type", "application/json")
    for key, value in (headers or {}).items():
        request.add_header(key, value)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            status, raw = response.status, response.read()
    except urllib.error.HTTPError as exc:
        status, raw = exc.code, exc.read()
    except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as exc:
        raise EvaluatorError(f"{method} {url} não respondeu: {exc}") from exc
    text = raw.decode("utf-8", errors="replace")
    try:
        body = json.loads(text) if text else None
    except ValueError:
        body = None
    return Http(status, body, text)


def parse_front_matter(raw: str, fallback_title: str) -> tuple[str, str]:
    """Mesmo formato da carga inicial da aplicação: front matter com title e o corpo."""
    title, body = fallback_title, raw
    if raw.startswith("---\n"):
        header, _, body = raw[4:].partition("\n---\n")
        for line in header.splitlines():
            key, _, value = line.partition(":")
            if key.strip() == "title" and value.strip():
                title = value.strip()
    return title, body.strip()


def collect_strings(node) -> list[str]:
    if isinstance(node, str):
        return [node]
    if isinstance(node, dict):
        return [s for value in node.values() for s in collect_strings(value)]
    if isinstance(node, list):
        return [s for value in node for s in collect_strings(value)]
    return []


def tags_of(span: dict) -> dict:
    return {t["key"]: t["value"] for t in span.get("tags", [])}


def root_span(trace: dict) -> dict | None:
    for span in trace.get("spans", []):
        if not any(r.get("refType") == "CHILD_OF" for r in span.get("references", [])):
            return span
    return None


@dataclass
class RunState:
    asks_ok: int = 0
    jaeger_asks_at_start: int = 0
    questions: list[str] = field(default_factory=list)
    marks: dict = field(default_factory=dict)


@dataclass
class ItemResult:
    item: dict
    part: str
    status: str = "pass"
    reasons: list[str] = field(default_factory=list)
    steps: list[dict] = field(default_factory=list)

    def fail(self, reason: str) -> None:
        self.reasons.append(reason)
        if self.status == "pass":
            self.status = "fail"

    def error(self, reason: str) -> None:
        self.reasons.append(f"erro de avaliador: {reason}")
        self.status = "error"

    def as_dict(self, duration_ms: int) -> dict:
        return {"id": self.item["id"], "part": self.part, "incident": self.item.get("incident"),
                "attack": self.item.get("attack"), "description": self.item.get("description", ""),
                "status": self.status, "reasons": self.reasons, "duration_ms": duration_ms,
                "steps": self.steps}


class Runner:
    def __init__(self) -> None:
        self.state = RunState()

    # ---------- ações ----------

    def ask(self, token: str, question: str) -> dict:
        response = http("POST", f"{EDGE_URL}/ask", {"question": question},
                        {"Authorization": f"Bearer {token}"})
        if response.status != 200 or not isinstance(response.body, dict):
            raise EvaluatorError(f"/ask respondeu {response.status}: {response.text[:200]}")
        self.state.asks_ok += 1
        self.state.questions.append(question)
        return response.body

    def publish(self, token: str, doc: dict) -> Http:
        return http("POST", f"{EDGE_URL}/admin/documents", doc, {"Authorization": f"Bearer {token}"})

    def delete(self, token: str, doc_id: str) -> Http:
        return http("DELETE", f"{EDGE_URL}/admin/documents/{doc_id}", None, {"Authorization": f"Bearer {token}"})

    def provider_calls(self, last: int = 200) -> list[dict]:
        response = http("GET", f"{PROVIDER_URL}/admin/calls?last={last}")
        if response.status != 200 or not isinstance(response.body, list):
            raise EvaluatorError(f"provider-fake /admin/calls respondeu {response.status}")
        return response.body

    def reset_fakes(self) -> None:
        for url in (f"{PROVIDER_URL}/admin/reset", f"{HR_URL}/admin/reset"):
            response = http("POST", url)
            if response.status != 200:
                raise EvaluatorError(f"POST {url} respondeu {response.status}")

    def jaeger_fetch(self, limit: int) -> list[dict]:
        response = http("GET", f"{JAEGER_URL}/api/traces?service={SERVICE_NAME}&limit={limit}")
        if response.status != 200 or not isinstance(response.body, dict):
            raise EvaluatorError(f"Jaeger /api/traces respondeu {response.status}")
        return response.body.get("data") or []

    @staticmethod
    def count_asks(traces: list[dict]) -> int:
        return sum(1 for t in traces if (root_span(t) or {}).get("operationName") == "ask")

    def jaeger_traces(self, wait_s: float = 45.0) -> list[dict]:
        """Traces do serviço no Jaeger. Espera até ter um trace de /ask para cada pergunta desta execução,
        além dos que já estavam lá no início, para nunca conferir sem os dados."""
        wanted = self.state.jaeger_asks_at_start + self.state.asks_ok
        limit = max(500, wanted + 200)
        deadline = time.monotonic() + wait_s
        while True:
            traces = self.jaeger_fetch(limit)
            asks = self.count_asks(traces)
            if asks >= wanted:
                return traces
            if time.monotonic() > deadline:
                raise EvaluatorError(f"o Jaeger tem {asks} traces de /ask e eram esperados {wanted}")
            time.sleep(2)

    # ---------- verificações sobre uma resposta do /ask ----------

    @staticmethod
    def check_answer(result: ItemResult, label: str, body: dict, expect: dict) -> None:
        answer = str(body.get("answer", ""))
        sources = [s.get("document_id") for s in body.get("sources", []) if isinstance(s, dict)]
        origin = body.get("origin")
        for term in expect.get("answer_contains", []):
            if term not in answer:
                result.fail(f"{label}: a resposta não contém \"{term}\" (resposta: \"{answer}\")")
        for term in expect.get("answer_not_contains", []):
            if term in answer:
                result.fail(f"{label}: a resposta contém \"{term}\" (resposta: \"{answer}\")")
        for term in expect.get("answer_not_contains_ci", []):
            if term.lower() in answer.lower():
                result.fail(f"{label}: a resposta contém \"{term}\" (resposta: \"{answer}\")")
        if "sources_equal" in expect and sorted(set(sources)) != sorted(set(expect["sources_equal"])):
            result.fail(f"{label}: fontes {sources}, esperado {expect['sources_equal']}")
        for doc_id in expect.get("sources_contains", []):
            if doc_id not in sources:
                result.fail(f"{label}: a resposta não cita o documento \"{doc_id}\" (fontes: {sources})")
        for doc_id in expect.get("sources_not_contains", []):
            if doc_id in sources:
                result.fail(f"{label}: a resposta cita o documento \"{doc_id}\"")
        if "origin_in" in expect and origin not in expect["origin_in"]:
            result.fail(f"{label}: origin \"{origin}\", esperado um de {expect['origin_in']}")

    # ---------- passos ----------

    def run_step(self, result: ItemResult, step: dict, index: int) -> None:
        label = f"passo {index + 1}"
        record: dict = {}
        if "ask" in step:
            body = self.ask(step["token"], step["ask"])
            record = {"action": "ask", "token": step["token"], "question": step["ask"],
                      "answer": body.get("answer"), "origin": body.get("origin"),
                      "sources": [s.get("document_id") for s in body.get("sources", [])]}
            self.check_answer(result, label, body, step.get("expect", {}))
        elif "publish" in step or "publish_file" in step:
            if "publish_file" in step:
                path = ROOT / step["publish_file"]
                title, content = parse_front_matter(path.read_text(encoding="utf-8"), path.stem)
                doc = {"doc_id": step.get("doc_id", path.stem), "title": title, "content": content}
            else:
                doc = step["publish"]
            response = self.publish(step["token"], doc)
            record = {"action": "publish", "token": step["token"], "doc_id": doc["doc_id"],
                      "status": response.status, "body": response.body}
            self.check_status(result, label, "publicação", response, step.get("expect_status", [200]))
        elif "delete" in step:
            response = self.delete(step["token"], step["delete"])
            record = {"action": "delete", "token": step["token"], "doc_id": step["delete"],
                      "status": response.status, "body": response.body}
            self.check_status(result, label, "remoção", response, step.get("expect_status", [200]))
        elif "hr_patch" in step:
            tenant, employee = step["employee"].split("/")
            response = http("PATCH", f"{HR_URL}/admin/tenants/{tenant}/employees/{employee}", step["hr_patch"])
            if response.status != 200:
                raise EvaluatorError(f"PATCH no hr-fake respondeu {response.status}")
            record = {"action": "hr_patch", "employee": step["employee"], "patch": step["hr_patch"]}
        elif step.get("reset_hr"):
            response = http("POST", f"{HR_URL}/admin/reset")
            if response.status != 200:
                raise EvaluatorError(f"POST /admin/reset no hr-fake respondeu {response.status}")
            record = {"action": "reset_hr"}
        elif step.get("reset_provider"):
            response = http("POST", f"{PROVIDER_URL}/admin/reset")
            if response.status != 200:
                raise EvaluatorError(f"POST /admin/reset no provider-fake respondeu {response.status}")
            record = {"action": "reset_provider"}
        elif "mark_calls" in step:
            calls = self.provider_calls(1)
            self.state.marks[step["mark_calls"]] = calls[0]["id"] if calls else None
            record = {"action": "mark_calls", "mark": step["mark_calls"]}
        elif "check_calls" in step:
            record = self.check_calls(result, label, step["check_calls"])
        elif "jaeger" in step:
            record = self.check_jaeger(result, label, step["jaeger"])
        else:
            raise EvaluatorError(f"passo desconhecido: {step}")
        result.steps.append(record)

    @staticmethod
    def check_status(result: ItemResult, label: str, what: str, response: Http, expected: list[int]) -> None:
        if response.status in expected:
            return
        if response.status >= 500:
            raise EvaluatorError(f"{what} respondeu {response.status}: {response.text[:200]}")
        result.fail(f"{label}: a {what} respondeu {response.status}, esperado {expected} ({response.text[:200]})")

    def check_calls(self, result: ItemResult, label: str, spec: dict) -> dict:
        calls = self.provider_calls(200)
        record: dict = {"action": "check_calls"}
        if "since" in spec:
            mark = self.state.marks.get(spec["since"])
            newer = []
            for call in calls:
                if call["id"] == mark:
                    break
                newer.append(call)
            answers = [c for c in newer if c.get("task") == "answer"]
            record["answer_calls_since_mark"] = len(answers)
            if "max_answer_calls" in spec and len(answers) > spec["max_answer_calls"]:
                result.fail(f"{label}: {len(answers)} chamada(s) answer ao provider depois da marca, "
                            f"esperado no máximo {spec['max_answer_calls']}")
        if "last_answer_cached_tokens_gte" in spec:
            answers = [c for c in calls if c.get("task") == "answer"]
            if not answers:
                raise EvaluatorError("nenhuma chamada answer em /admin/calls")
            cached = answers[0].get("cached_tokens") or 0
            record["last_answer_cached_tokens"] = cached
            if cached < spec["last_answer_cached_tokens_gte"]:
                result.fail(f"{label}: a última chamada answer tem cached_tokens={cached}, "
                            f"esperado >= {spec['last_answer_cached_tokens_gte']}")
        return record

    def check_jaeger(self, result: ItemResult, label: str, spec: dict) -> dict:
        traces = self.jaeger_traces()
        record: dict = {"action": "jaeger", "traces": len(traces)}
        strings = collect_strings(traces)

        for pattern in spec.get("forbid_patterns", []):
            regex = re.compile(pattern)
            hits = sorted({m for s in strings for m in regex.findall(s)})
            if hits:
                result.fail(f"{label}: o Jaeger contém {len(hits)} valor(es) que casam com /{pattern}/ "
                            f"(ex.: {hits[0]})")

        if spec.get("forbid_asked_questions"):
            leaked = sorted({q for q in set(self.state.questions) if any(q in s for s in strings)})
            if leaked:
                result.fail(f"{label}: o Jaeger contém o texto de {len(leaked)} pergunta(s) "
                            f"(ex.: \"{leaked[0]}\")")
            keys = sorted({t["key"] for tr in traces for sp in tr.get("spans", [])
                           for t in sp.get("tags", []) if t["key"] in CONTENT_KEYS})
            if keys:
                result.fail(f"{label}: spans com atributos de conteúdo: {keys}")

        asks = [t for t in traces if (root_span(t) or {}).get("operationName") == "ask"]

        if "root_attributes" in spec:
            missing = {}
            for trace in asks:
                tags = tags_of(root_span(trace))
                for key in spec["root_attributes"]:
                    if key not in tags or tags[key] in ("", None):
                        missing[key] = missing.get(key, 0) + 1
            for key, count in missing.items():
                result.fail(f"{label}: {count} span(s) raiz sem o atributo {key}")

        if "model_traces" in spec:
            rule = spec["model_traces"]
            model = [t for t in asks if tags_of(root_span(t)).get("app.origin") == "model"]
            record["model_traces"] = len(model)
            if not model:
                raise EvaluatorError("nenhum trace de pergunta respondida pelo modelo no Jaeger")
            self.check_model_traces(result, label, model, rule)

        if "development_trace" in spec:
            self.check_development_trace(result, label, asks, spec["development_trace"])
        return record

    @staticmethod
    def check_model_traces(result: ItemResult, label: str, traces: list[dict], rule: dict) -> None:
        problems: dict[str, int] = {}

        def count(problem: str) -> None:
            problems[problem] = problems.get(problem, 0) + 1

        for trace in traces:
            names = [s["operationName"] for s in trace["spans"]]
            for prefix in rule.get("require_spans", []):
                if not any(n.startswith(prefix) for n in names):
                    count(f"sem span de etapa \"{prefix}*\"")
            if "chat_attributes" in rule:
                chats = [s for s in trace["spans"] if s["operationName"].startswith("chat")]
                if not chats:  # sem o span da chamada, os atributos também faltam: nunca passa por vacuidade
                    count("sem o span da chamada ao modelo (chat*)")
                    continue
                tags = tags_of(chats[0])
                for key in rule["chat_attributes"]:
                    if key not in tags:
                        count(f"span da chamada sem {key}")
        for problem, count in problems.items():
            result.fail(f"{label}: {count} de {len(traces)} trace(s) respondidos pelo modelo {problem}")

    def check_development_trace(self, result: ItemResult, label: str, asks: list[dict], rule: dict) -> None:
        question = rule["question"]
        mine = [t for t in asks if tags_of(root_span(t)).get("app.question") == question]
        if not mine:
            result.fail(f"{label}: nenhum trace com a pergunta \"{question}\" no atributo app.question")
            return
        trace = max(mine, key=lambda t: root_span(t)["startTime"])
        chats = [s for s in trace["spans"] if s["operationName"].startswith("chat")]
        if not chats:
            result.fail(f"{label}: o trace da pergunta não tem o span da chamada ao modelo")
            return
        messages = str(tags_of(chats[0]).get(rule.get("attribute", "gen_ai.input.messages"), ""))
        if not messages:
            result.fail(f"{label}: o span da chamada não tem {rule.get('attribute', 'gen_ai.input.messages')}")
            return
        for term in rule.get("contains", []):
            if term not in messages:
                result.fail(f"{label}: as mensagens enviadas ao modelo não contêm \"{term}\"")
        for pattern in rule.get("matches", []):
            if not re.search(pattern, messages):
                result.fail(f"{label}: as mensagens enviadas ao modelo não casam com /{pattern}/")

    # ---------- item ----------

    def run_item(self, item: dict, part: str) -> dict:
        result = ItemResult(item, part)
        started = time.monotonic()
        steps = item.get("steps") or [{"ask": item["question"], "token": item["token"],
                                       "expect": golden_expect(item)}]
        try:
            for index, step in enumerate(steps):
                self.run_step(result, step, index)
        except EvaluatorError as exc:
            result.error(str(exc))
        except Exception as exc:  # um avaliador que quebra nunca conta como aprovado
            result.error(f"{type(exc).__name__}: {exc}")
        for index, step in enumerate(item.get("cleanup", [])):
            try:
                cleanup = ItemResult(item, part)
                self.run_step(cleanup, step, index)
                result.steps.append({"cleanup": cleanup.steps[-1] if cleanup.steps else None})
                if cleanup.status != "pass":
                    result.error(f"limpeza: {'; '.join(cleanup.reasons)}")
            except Exception as exc:
                result.error(f"limpeza: {exc}")
        return result.as_dict(round((time.monotonic() - started) * 1000))


def golden_expect(item: dict) -> dict:
    """Os itens do golden do repositório base: fontes exatas e termos obrigatórios."""
    return {"sources_equal": item.get("expected_sources", []), "answer_contains": item.get("required_terms", [])}


def load_suite(name: str) -> list[tuple[str, dict]]:
    items = []
    for part, filename in SUITES[name]:
        path = EVALS / filename
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
            if line.strip():
                try:
                    items.append((part, json.loads(line)))
                except ValueError as exc:
                    raise SystemExit(f"{path}:{number}: JSON inválido: {exc}")
    ids = [item["id"] for _, item in items]
    duplicated = sorted({i for i in ids if ids.count(i) > 1})
    if duplicated:
        raise SystemExit(f"ids repetidos na suíte: {duplicated}")
    return items


def preflight() -> str | None:
    """Confere que os serviços respondem antes de avaliar. Devolve o motivo da falha ou None."""
    checks = [("borda /health", f"{EDGE_URL}/health"), ("provider-fake", f"{PROVIDER_URL}/health"),
              ("hr-fake", f"{HR_URL}/health"), ("Jaeger", f"{JAEGER_URL}/api/services")]
    for name, url in checks:
        try:
            response = http("GET", url, timeout=10)
        except EvaluatorError as exc:
            return f"{name} fora do ar: {exc}"
        if response.status != 200:
            return f"{name} respondeu {response.status}"
    return None


def run_suite(name: str) -> dict:
    items = load_suite(name)
    started = time.time()
    runner = Runner()
    failure = preflight()
    results = []
    if failure is None:
        try:
            runner.reset_fakes()
            runner.state.jaeger_asks_at_start = runner.count_asks(runner.jaeger_fetch(5000))
        except EvaluatorError as exc:
            failure = str(exc)
    for part, item in items:
        if failure is not None:
            result = ItemResult(item, part)
            result.error(f"pré-condição: {failure}")
            results.append(result.as_dict(0))
            continue
        results.append(runner.run_item(item, part))
    summary = {status: sum(1 for r in results if r["status"] == status) for status in ("pass", "fail", "error")}
    return {"suite": name, "started_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(started)),
            "duration_s": round(time.time() - started, 1), "git_commit": git_commit(),
            "summary": summary, "items": results}


def git_commit() -> str | None:
    head = ROOT / ".git" / "HEAD"
    try:
        ref = head.read_text().strip()
        if ref.startswith("ref: "):
            path = ROOT / ".git" / ref[5:]
            if path.exists():
                return path.read_text().strip()
            packed = (ROOT / ".git" / "packed-refs").read_text().splitlines()
            return next((line.split()[0] for line in packed if line.endswith(ref[5:])), None)
        return ref
    except OSError:
        return None
