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
        sh = r.get("shrink") or {}
        mark = "" if r.get("feasible", True) else (
            f"  ⚠ 실현 어려움 -> 축소안: {sh['target']}" if sh.get("target") is not None
            else f"  ⚠ 실현 어려움: {sh.get('reason', '')}")
        print(f"  {r['id']} {r['text']}: {r['target']} {r['unit']}  ({r.get('origin')}, {r['verified']}){mark}")
    print("\n기능 블록")
    for b in g.by_type("FunctionBlock"):
        why = f"  <- {b['added_by_rule']}: {b['why']}" if b.get("added_by_rule") else ""
        print(f"  {b['id']} {b['name']} ({b['role']}){why}")
    bom = s["bom"]
    if bom["rows"] or bom["needs_review"] or bom["make"]:
        if bom["affiliate_disclosure"]:
            print("\n※ " + bom["affiliate_disclosure"])
        print("\n부품표 (가격은 추정 범위, 구매 전 확인)")
        for r in bom["rows"]:
            where = "국내" if r["domestic"] else f"해외 {r['lead_days']}일·취소 불가"
            print(f"  {r['id']} {r['name']} ×{r['qty']}  {r['price_krw'][0]:,}~{r['price_krw'][1]:,}원  ({where}, {r['verified']})")
        print(f"  합계 {bom['total_krw'][0]:,}~{bom['total_krw'][1]:,}원")
        if bom["make"]:
            print("  전용 설계로 넘김 (E6):", ", ".join(bom["make"]))
        if bom["needs_review"]:
            print("  사람 검토 필요 (카탈로그에 없음):", ", ".join(bom["needs_review"]))
    saf = s.get("safety")
    if saf and any(saf.values()):
        print("\n안전 확인 (E14)")
        for r in saf["blocked"]:
            print(f"  ⛔ {r['id']} [{r['label']}] {r['title']} — 설계를 바꿔야 진행할 수 있습니다")
        for r in saf["pending_confirm"]:
            print(f"  ⚠ {r['id']} [{r['label']}] {r['title']} — 보호자·지도교사 확인 필요 "
                  f"(python -m hwcopilot confirm {r['id']} --by 이름 --role 지도교사)")
        for r in saf["confirmed"]:
            print(f"  ✔ {r['id']} {r['title']} (확인: {r.get('confirmed_by')})")
        for r in saf["notes"]:
            print(f"  · {r['id']} [{r['label']}] {r['title']}")
    wiring_nets = g.by_type("Net")
    if wiring_nets:
        print(f"\n배선 (E5): 넷 {len(wiring_nets)}개, 어댑터 {len(g.by_type('Binding'))}개 "
              "— 연결표·배선도는 python -m hwcopilot wiring --table 표.md --svg 배선도.svg")
    _print_build(g)
    if s["open_questions"]:
        print("\n열린 질문 (python -m hwcopilot answer <key> <값>)")
        for q in s["open_questions"]:
            print(f"  [{q['key']}] {q['text']}")
    if s["stale"]:
        print("\n다시 확인 필요:", ", ".join(s["stale"]))


def _print_build(g: ProjectGraph) -> None:
    """E6 전용 부품, E7 물리 검사, E8 제작 경로, E9 다음 단계."""
    plans = {pp["part"]: pp for pp in g.by_type("ProcessPlan")}
    custom = g.by_type("CustomPart")
    if custom:
        print("\n전용 부품 (E6) → 제작 (E8)")
        for c in custom:
            pp = plans.get(c["id"], {})
            fails = [ch["id"] for ch in c.get("checks", []) if ch["result"] == "fail"]
            print(f"  {c['id']} {c['purpose']} ×{c['qty']}  {c['geometry']['bbox_mm']} mm, {c['mass_g']} g  "
                  f"→ {pp.get('process', '?')}({pp.get('where', '?')})  파일 {', '.join(f['format'] for f in pp.get('exports', []))}"
                  + (f"  ⚠ 검사 실패 {fails}" if fails else ""))
    phys = [i for i in g.by_type("Issue") if i.get("owner") in ("E7", "E8") and i["severity"] in ("error", "warning")]
    summary = next((i for i in g.by_type("Issue") if i.get("owner") == "E7" and i["rule_id"] == "P-000"), None)
    if summary or phys:
        print("\n배치·물리·제작 검사 (E7·E8)")
        if summary:
            print(f"  {summary['message']}")
        for i in phys:
            print(f"  {'✖' if i['severity'] == 'error' else '⚠'} [{i['rule_id']}] {i['message']}")
    st = sorted(g.by_type("Step"), key=lambda s: s.get("order", 0))
    if st:
        done = sum(1 for s in st if s.get("state") == "done")
        ready = [s for s in st if s.get("state") in ("ready", "failed")]
        print(f"\n조립 지침 (E9): {done}/{len(st)} 단계 완료 — 판정: python -m hwcopilot step <단계ID> --log 파일|--value 값|--ok")
        for s in ready[:3]:
            mark = "✖ 다시" if s["state"] == "failed" else "▶"
            print(f"  {mark} {s['id']} {s['action'][:90]}  [확인: {s['expected'][:50]}]")


def _catalog_cmd(args) -> int:
    from .services import catalog, datasheet
    if args.ccmd == "evidence":
        e = datasheet.add_manual(args.part_id, args.spec, args.value, args.unit, Path(args.pdf).read_bytes(),
                                 args.page, args.quote, kind=args.kind, conditions=args.conditions, url=args.url,
                                 title=Path(args.pdf).name)
        print(f"{e['id']} {e['part_id']}.{e['spec']} = {e['value']} {e['unit']} → {e['status']} ({e['why']})")
    elif args.ccmd == "ingest":
        llm = LLM()
        if not llm.available():
            print("AI 가 꺼져 있습니다 (HWCOPILOT_USE_AI=1 과 인증 필요). 'catalog evidence' 로 직접 넣으세요.", file=sys.stderr)
            return 1
        for e in datasheet.extract_with_ai(args.part_id, Path(args.pdf).read_bytes(), llm, url=args.url,
                                           title=Path(args.pdf).name):
            print(f"{e['id']} {e['spec']} = {e['value']} {e['unit']} ({e['page']}쪽) → {e['status']}: {e['why']}")
    elif args.ccmd == "review":
        q = catalog.review_queue()
        if not q:
            print("검수 대기 없음")
        for e in q:
            print(f"{e['id']} {e['part_id']}.{e['spec']} = {e['value']} {e['unit']} ({e['page']}쪽) \"{e['quote']}\" — {e['why']}")
    elif args.ccmd == "approve":
        e = catalog.set_evidence_status(args.ev_id, "rejected" if args.reject else "verified", args.by)
        print(f"{e['id']} → {e['status']} (검수: {e['reviewer']})")
    return 0


def _ai_check(yes: bool) -> int:
    """AI 연결 점검. 꺼져 있으면 설정만 보여 주고 1. 켜져 있으면 비용을 알리고 확인(--yes 또는 y 입력)을 받은 뒤에만
    짧은 시험 호출 1번. 확인이 없으면 부르지 않고 2 (대화형이 아니면 묻지 않고 2)."""
    import sys
    from . import llm as _llm
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")   # Windows 콘솔(cp949)에서 안내 문구가 깨지지 않게 먼저
    if not _llm.LLM().available():
        return _llm._main([]) or 1                  # 설정만 출력, API 호출 없음
    print("주의: 실제 API 호출 1회, 비용 발생 (아주 짧은 요청).")
    if not yes:
        if not sys.stdin.isatty():
            print("확인 없이는 부르지 않습니다. 계속하려면 --yes 를 붙여 다시 실행하세요.")
            return 2
        if input("계속할까요? [y/N] ").strip().lower() not in ("y", "yes"):
            print("취소했습니다 (호출하지 않음).")
            return 2
    return _llm._main(["--ping"])


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="hwcopilot")
    ap.add_argument("--out", default="project.json", help="프로젝트 그래프 파일")
    # --out 은 명령 앞(`--out p.json new ...`)과 뒤(`new ... --out p.json`) 어디에 와도 받는다.
    # 하위 파서 쪽은 SUPPRESS 라서 안 쓰면 위의 기본값을 덮어쓰지 않는다.
    out_opt = argparse.ArgumentParser(add_help=False)
    out_opt.add_argument("--out", default=argparse.SUPPRESS, help="프로젝트 그래프 파일")
    sub = ap.add_subparsers(dest="cmd", required=True)
    n = sub.add_parser("new", parents=[out_opt])
    n.add_argument("brief")
    # 주지 않으면 실행할 때마다 실제 오늘 날짜를 쓴다 (주면 그 날짜로 고정: 시험·재현용)
    n.add_argument("--today", default=None, type=lambda s: date.fromisoformat(s).isoformat())
    sub.add_parser("status", parents=[out_opt])
    aic = sub.add_parser("ai-check", help="AI 연결 점검: 키·게이트웨이 확인 후 짧은 시험 호출 1번 (사용료 발생)")
    aic.add_argument("--yes", action="store_true", help="비용 확인 질문 없이 바로 시험 호출")
    a = sub.add_parser("answer", parents=[out_opt])
    a.add_argument("key")
    a.add_argument("value")
    c = sub.add_parser("change", parents=[out_opt])
    c.add_argument("node_id")
    c.add_argument("assignments", nargs="+", help="field=value")
    cat = sub.add_parser("catalog", parents=[out_opt], help="부품 카탈로그 근거(데이터시트) 관리 — E4")
    csub = cat.add_subparsers(dest="ccmd", required=True)
    ce = csub.add_parser("evidence", parents=[out_opt], help="데이터시트 쪽·인용을 직접 넣기 (인용은 기계 검사)")
    ce.add_argument("part_id")
    ce.add_argument("spec")
    ce.add_argument("value", type=float)
    ce.add_argument("unit")
    ce.add_argument("pdf")
    ce.add_argument("page", type=int)
    ce.add_argument("quote")
    ce.add_argument("--kind", default="typ", choices=["min", "typ", "max"])
    ce.add_argument("--conditions", default="")
    ce.add_argument("--url")
    ci = csub.add_parser("ingest", parents=[out_opt], help="AI 로 데이터시트에서 사양 추출 (HWCOPILOT_USE_AI=1 필요)")
    ci.add_argument("part_id")
    ci.add_argument("pdf")
    ci.add_argument("--url")
    csub.add_parser("review", parents=[out_opt], help="사람 검수 대기열 보기")
    ca = csub.add_parser("approve", parents=[out_opt], help="검수 대기 근거를 승인/거절")
    ca.add_argument("ev_id")
    ca.add_argument("--by", required=True, help="검수한 사람")
    ca.add_argument("--reject", action="store_true")
    w = sub.add_parser("wiring", parents=[out_opt], help="연결표·배선도 내보내기 (E5)")
    w.add_argument("--table", help="연결표 마크다운 파일")
    w.add_argument("--svg", help="배선도 SVG 파일")
    cf = sub.add_parser("confirm", parents=[out_opt], help="안전 위험 항목을 보호자·지도교사가 확인 (E14)")
    cf.add_argument("issue_id")
    cf.add_argument("--by", required=True)
    cf.add_argument("--role", required=True)
    cf.add_argument("--note", default="")
    ex = sub.add_parser("export", parents=[out_opt], help="연구일지·AI 사용 내역·보고서 골격·재현 패키지 내보내기 (E12)")
    ex.add_argument("folder")
    sp = sub.add_parser("step", parents=[out_opt], help="조립 단계 판정 (E9): 직렬 로그, 잰 값, 또는 완료 확인")
    sp.add_argument("step_id")
    sp.add_argument("--log", help="직렬 모니터 출력 (파일 경로 또는 문자열)")
    sp.add_argument("--value", type=float, help="잰 값 (전압 V, 길이 mm 등)")
    sp.add_argument("--ok", action="store_true", help="눈으로 확인·주문 완료 등")
    sp.add_argument("--by", help="확인한 사람 이름")
    sp.add_argument("--role", help="확인한 사람 역할 (안전 확인 단계는 보호자 또는 지도교사)")
    args = ap.parse_args(argv)
    if args.cmd == "ai-check":
        return _ai_check(args.yes)

    # 산출물 저장소(CAD 소스·STEP·DXF·그림)는 프로젝트 파일 옆 폴더에 둔다 (환경변수가 있으면 그쪽)
    import os
    from .services import artifacts
    if not os.environ.get("HWCOPILOT_ARTIFACTS"):
        artifacts.configure(Path(args.out).with_name(Path(args.out).stem + "_files"))

    if args.cmd == "catalog":
        return _catalog_cmd(args)
    if args.cmd == "export":
        out = Path(args.out)
        if not out.exists():
            print(f"{out} 가 없습니다. 먼저 new 를 실행하세요.", file=sys.stderr)
            return 1
        from .services import docs
        for f in docs.export(ProjectGraph.load(out), args.folder):
            print(f"  {f}")
        return 0
    if args.cmd in ("wiring", "confirm"):
        out = Path(args.out)
        if not out.exists():
            print(f"{out} 가 없습니다. 먼저 new 를 실행하세요.", file=sys.stderr)
            return 1
        g = ProjectGraph.load(out)
        if args.cmd == "wiring":
            from .services import wiring
            if args.table:
                Path(args.table).write_text(wiring.render_table(g), encoding="utf-8")
                print(f"연결표: {args.table}")
            if args.svg:
                Path(args.svg).write_text(wiring.render_svg(g), encoding="utf-8")
                print(f"배선도: {args.svg}")
            if not (args.table or args.svg):
                print(wiring.render_table(g))
            return 0
        from .services import safety
        try:
            res = safety.confirm(g, args.issue_id, args.by, args.role, args.note)
        except ValueError as e:
            print(str(e), file=sys.stderr)
            return 1
        if not res.ok:
            print(res.errors_text(), file=sys.stderr)
            return 1
        g.save(out)
        print(f"{args.issue_id} 확인 기록: {args.role} {args.by}")
        return 0

    out = Path(args.out)
    llm = LLM()
    if args.cmd == "new":
        g = ProjectGraph(out.stem)
        o = Orchestrator(g, llm)
        _print_results(o.start(args.brief, {"today": args.today} if args.today else {}))
    else:
        if not out.exists():
            print(f"{out} 가 없습니다. 먼저 new 를 실행하세요.", file=sys.stderr)
            return 1
        g = ProjectGraph.load(out)
        o = Orchestrator(g, llm)
        if args.cmd == "answer":
            _print_results(o.answer(args.key, _value(args.value)))
        elif args.cmd == "change":
            bad = [kv for kv in args.assignments if "=" not in kv or not kv.split("=", 1)[0]]
            if bad:
                print(f"field=value 형식이 아님: {bad}", file=sys.stderr)
                return 1
            if args.node_id not in g.nodes:
                print(f"없는 노드: {args.node_id}", file=sys.stderr)
                return 1
            fields = dict(kv.split("=", 1) for kv in args.assignments)
            _print_results(o.change(args.node_id, **{k: _value(v) for k, v in fields.items()}))
        elif args.cmd == "step":
            from .engines.base import Task
            from .engines.e0_orchestrator import Job
            if args.log is not None:
                text = Path(args.log).read_text(encoding="utf-8") if Path(args.log).is_file() else args.log
                task = Task("check_log", targets=[args.step_id], constraints={"step": args.step_id, "log": text})
            elif args.value is not None or args.ok:
                task = Task("confirm", targets=[args.step_id], constraints={"step": args.step_id, "value": args.value,
                                                                            "by": args.by or "user", "role": args.role})
            else:
                print("--log, --value, --ok 중 하나가 필요합니다.", file=sys.stderr)
                return 1
            o.queue.append(Job("E9", task, "사용자 단계 판정"))
            _print_results(o.run())
    _print_status(o)
    g.save(out)
    print(f"\n저장: {out}")
    return 0
