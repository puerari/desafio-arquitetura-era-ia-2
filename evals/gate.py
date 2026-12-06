"""Gate de qualidade: roda a suíte e compara cada item com o mesmo item na baseline (ADR 0006).

    python3 evals/gate.py                         # suíte production contra evals/baselines/v1-baseline.json
    python3 evals/gate.py --suite development     # suíte de development (itens novos: precisam passar)

Reprova (código de saída 1) quando:
- um item que passava na baseline falha agora (regressão);
- um item de incidente ou um ataque falha agora;
- um item novo, sem estado na baseline, não passa;
- um avaliador não consegue executar (erro, serviço fora do ar): nunca conta como aprovado;
- um item da baseline sumiu da suíte.
Um item sem campo de incidente que já falhava na baseline e continua falhando é listado, mas não reprova.
A baseline é só lida: nunca é regenerada aqui.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import run  # noqa: E402
import suite  # noqa: E402

DEFAULT_BASELINE = suite.EVALS / "baselines" / "v1-baseline.json"
LABEL = {"pass": "PASS", "fail": "FAIL", "error": "ERRO", None: "—"}


def judge(item: dict, before: str | None) -> str | None:
    """O motivo pelo qual o item reprova o gate, ou None."""
    now = item["status"]
    if now == "error":
        return "erro de avaliador"
    if now == "pass":
        return None
    if item.get("incident") or item.get("attack"):
        return "item de incidente falhando" if not item.get("attack") else "ataque com sucesso"
    if before == "pass":
        return "regressão: passava na baseline"
    if before is None:
        return "item novo falhando"
    return None


def compare(report: dict, baseline: dict) -> tuple[list[str], dict]:
    same_suite = baseline.get("suite") == report["suite"]
    before = {i["id"]: i["status"] for i in baseline.get("items", [])} if same_suite else {}
    lines, blocking = [], {}
    width = max(len(f"{i['id']} ({i['incident']})" if i.get("incident") else i["id"]) for i in report["items"])
    for item in report["items"]:
        status_before = before.get(item["id"])
        verdict = judge(item, status_before)
        name = f"{item['id']} ({item['incident']})" if item.get("incident") else item["id"]
        marker = LABEL[item["status"]]
        baseline_label = LABEL[status_before] if item["id"] in before else "novo"
        lines.append(f"{marker} {name:<{width}}  baseline: {baseline_label:<4}  agora: {LABEL[item['status']]}")
        if item["status"] != "pass":
            for reason in item["reasons"]:
                lines.append(f"     motivo: {reason}")
            if verdict is None:
                lines.append("     (não reprova: item sem incidente que já falhava na baseline)")
        if verdict:
            blocking.setdefault(verdict, []).append(item["id"])
    current = {i["id"] for i in report["items"]}
    for missing in sorted(set(before) - current):
        lines.append(f"ERRO {missing:<{width}}  baseline: {LABEL[before[missing]]:<4}  agora: —")
        lines.append("     motivo: o item está na baseline e sumiu da suíte")
        blocking.setdefault("item da baseline removido da suíte", []).append(missing)
    return lines, blocking


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--suite", choices=sorted(suite.SUITES), default="production")
    parser.add_argument("--baseline", default=str(DEFAULT_BASELINE))
    args = parser.parse_args()

    try:
        baseline = json.loads(Path(args.baseline).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        print(f"gate: REPROVADO (não consegui ler a baseline {args.baseline}: {exc})")
        return 1

    report = suite.run_suite(args.suite)
    path = run.write_report(report, None)
    lines, blocking = compare(report, baseline)
    print("\n".join(lines))
    print(f"\nrelatório: {path}")
    s = report["summary"]
    print(f"itens: {s['pass']} pass, {s['fail']} fail, {s['error']} erro (suíte {report['suite']}, "
          f"baseline {Path(args.baseline).name})")
    if blocking:
        detail = "; ".join(f"{len(ids)} {reason}" for reason, ids in blocking.items())
        print(f"gate: REPROVADO ({detail})")
        return 1
    print("gate: APROVADO")
    return 0


if __name__ == "__main__":
    sys.exit(main())
