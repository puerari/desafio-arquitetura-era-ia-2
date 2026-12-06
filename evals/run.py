"""Roda a suíte e grava o relatório JSON da execução.

    python3 evals/run.py                          # suíte production, relatório em evals/reports/
    python3 evals/run.py --suite development      # suíte da captura de conteúdo em development
    python3 evals/run.py --output caminho.json    # relatório num caminho escolhido

Parte de um ambiente recém-subido: docker compose down -v && docker compose up -d --build --wait.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import suite  # noqa: E402

REPORTS = suite.EVALS / "reports"
BASELINES = suite.EVALS / "baselines"


def write_report(report: dict, output: str | None) -> Path:
    if output:
        path = Path(output).resolve()
        if BASELINES in path.parents and path.exists():
            raise SystemExit(f"{path} já existe: a baseline não é regenerada (apague-a de propósito se for o caso)")
    else:
        stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
        path = REPORTS / f"{report['suite']}-{stamp}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path


def print_summary(report: dict) -> None:
    for item in report["items"]:
        tag = f" ({item['incident']})" if item.get("incident") else ""
        print(f"{item['status'].upper():5} {item['id']}{tag}")
        for reason in item["reasons"]:
            print(f"      {reason}")
    s = report["summary"]
    print(f"\n{s['pass']} pass, {s['fail']} fail, {s['error']} error em {report['duration_s']} s")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--suite", choices=sorted(suite.SUITES), default="production")
    parser.add_argument("--output", help="caminho do relatório (padrão: evals/reports/<suite>-<data>.json)")
    args = parser.parse_args()
    report = suite.run_suite(args.suite)
    path = write_report(report, args.output)
    print_summary(report)
    print(f"relatório: {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
