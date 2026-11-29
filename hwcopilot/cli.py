"""명령줄 실행.

  python -m hwcopilot new "라인을 따라가는 로봇카, 예산 15만원, 2026-12-20까지" --out project.json
  python -m hwcopilot status --out project.json
  python -m hwcopilot answer budget_krw 150000 --out project.json
  python -m hwcopilot change REQ-001 target=0.8 --out project.json

AI 를 켜려면 HWCOPILOT_USE_AI=1 과 Anthropic 인증(ANTHROPIC_API_KEY 등)이 필요하다.
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import date
from pathlib import Path
from typing import Any

from .engines.e0_orchestrator import Orchestrator
from .graph.store import ProjectGraph
from .llm import LLM


def _value(s: str) -> Any:
    try:
        return json.loads(s)
    except json.JSONDecodeError:
        return s


def _print_results(results) -> None:
    for r in results:
        print(f"  [{r.engine}] {r.status}: {r.message}")


def _print_status(o: Orchestrator) -> None:
    s = o.status()
    g = o.graph
    print(f"\n그래프 버전 rev {s['rev']}")
    print("\n단계")
    for st in s["stages"]:
        print(f"  {st['label']:<24} " + ", ".join(f"{e}:{x}" for e, x in zip(st["engines"], st["states"])))
    print("\n요구사항")
    for r in g.by_type("Requirement"):
        mark = "" if r.get("feasible", True) else "  ⚠ 실현 어려움 -> 축소안: " + str((r.get("shrink") or {}).get("target"))
        print(f"  {r['id']} {r['text']}: {r['target']} {r['unit']}  ({r.get('origin')}, {r['verified']}){mark}")
    print("\n기능 블록")
    for b in g.by_type("FunctionBlock"):
        why = f"  <- {b['added_by_rule']}: {b['why']}" if b.get("added_by_rule") else ""
        print(f"  {b['id']} {b['name']} ({b['role']}){why}")
    if s["open_questions"]:
        print("\n열린 질문 (python -m hwcopilot answer <key> <값>)")
        for q in s["open_questions"]:
            print(f"  [{q['key']}] {q['text']}")
    if s["stale"]:
        print("\n다시 확인 필요:", ", ".join(s["stale"]))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="hwcopilot")
    ap.add_argument("--out", default="project.json", help="프로젝트 그래프 파일")
    sub = ap.add_subparsers(dest="cmd", required=True)
    n = sub.add_parser("new")
    n.add_argument("brief")
    n.add_argument("--today", default=date.today().isoformat())
    sub.add_parser("status")
    a = sub.add_parser("answer")
    a.add_argument("key")
    a.add_argument("value")
    c = sub.add_parser("change")
    c.add_argument("node_id")
    c.add_argument("assignments", nargs="+", help="field=value")
    args = ap.parse_args(argv)

    out = Path(args.out)
    llm = LLM()
    if args.cmd == "new":
        g = ProjectGraph(out.stem)
        o = Orchestrator(g, llm)
        _print_results(o.start(args.brief, {"today": args.today}))
    else:
        if not out.exists():
            print(f"{out} 가 없습니다. 먼저 new 를 실행하세요.", file=sys.stderr)
            return 1
        g = ProjectGraph.load(out)
        o = Orchestrator(g, llm)
        if args.cmd == "answer":
            _print_results(o.answer(args.key, _value(args.value)))
        elif args.cmd == "change":
            fields = dict(kv.split("=", 1) for kv in args.assignments)
            _print_results(o.change(args.node_id, **{k: _value(v) for k, v in fields.items()}))
    _print_status(o)
    g.save(out)
    print(f"\n저장: {out}")
    return 0
