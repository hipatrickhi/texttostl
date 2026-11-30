"""docs — E12 연구 문서화 서비스 (이벤트 기록과 AI 호출 기록에서 자동 생성, AI 없음, 같은 그래프 -> 같은 문서).

  research_log(graph)       연구일지 (graph.events: 언제·누가·무엇을·왜·어떤 계산으로, 학생 결정은 따로 표시)
  ai_usage(graph)           AI 사용 내역 (JSON, W3C PROV 의 agent·activity·entity 모양) / ai_usage_md(graph)
  report_skeleton(graph)    보고서 골격 (제목·도움 질문·사실 표만. 초록·결론·본문은 쓰지 않음 — ISEF 규정)
  checklist(graph)          제출 체크리스트 (자동 판정 가능한 항목은 그래프에서 판정)
  understanding_questions   이해 확인 질문 (설계 결정·측정 분석·안전에서)
  repro_manifest / bom_csv / wiring_csv   재현 패키지 (부품표·배선표·산출물 해시·설계 상태 해시)
  build_all(graph)          {파일 이름: 내용}
  export(graph, dest_dir)   build_all + 산출물 저장소의 파일(STL·SVG·코드 등)을 폴더로 내보냄

개인정보: 프롬프트·응답·메모의 이메일·전화번호·주민번호 모양을 가린다 (data/research/docs.json 의 redact). 이름은 가리지 못하므로
내려받은 뒤 직접 확인하라고 문서에 적는다.
"""
from __future__ import annotations

import csv
import io
import json
import re
from functools import lru_cache
from pathlib import Path
from typing import Any

from ..ai_discard import calls as ai_calls
from ..graph.store import ProjectGraph
from . import safety

DATA = Path(__file__).resolve().parent.parent / "data" / "research" / "docs.json"
UNC_DATA = Path(__file__).resolve().parent.parent / "data" / "research" / "uncertainty.json"


@lru_cache(maxsize=None)
def table() -> dict[str, Any]:
    return json.loads(DATA.read_text(encoding="utf-8"))


@lru_cache(maxsize=None)
def _min_reps() -> int:
    return json.loads(UNC_DATA.read_text(encoding="utf-8"))["min_repetitions"]


def redact(text: Any) -> Any:
    if not isinstance(text, str):
        return text
    for r in table()["redact"]:
        text = re.sub(r["pattern"], r["replace"], text)
    return text


def _label(actor: str) -> str:
    return table()["engines"].get(actor, actor)


def _v(x: Any) -> Any:
    return x.get("value") if isinstance(x, dict) and "value" in x else x


def _short(x: Any, n: int = 60) -> str:
    s = x if isinstance(x, str) else json.dumps(x, ensure_ascii=False)
    return s if len(s) <= n else s[: n - 1] + "…"


def _rshort(x: Any, n: int = 60) -> str:
    """개인정보 모양을 먼저 가린 뒤 줄인다 (줄인 뒤 가리면 잘린 전화번호가 그대로 남는다)."""
    return _short(redact(x if isinstance(x, str) else json.dumps(x, ensure_ascii=False)), n)


def _md_table(header: list[str], rows: list[list[Any]]) -> str:
    if not rows:
        return "_(아직 없음)_\n"
    esc = lambda v: "" if v is None else str(v).replace("|", "\\|").replace("\n", " ")  # noqa: E731
    out = ["| " + " | ".join(header) + " |", "|" + "---|" * len(header)]
    out += ["| " + " | ".join(esc(v) for v in r) + " |" for r in rows]
    return "\n".join(out) + "\n"


# ---------------------------------------------------------------- 연구일지
def _op_text(op: dict[str, Any], graph: ProjectGraph, by_user: bool) -> str | None:
    k = op["op"]
    if k == "add_node":
        n = op["node"]
        name = n.get("name") or n.get("text") or n.get("key") or ""
        return f"{n.get('type')} {n.get('id', '')} 추가" + (f" ({_rshort(name, 40)})" if name else "")
    if k == "update_fields":
        f = op.get("fields", {})
        keys = [x for x in f if x not in ("status",)] + [f"-{x}" for x in op.get("unset", [])]
        if not keys:
            return None
        if by_user:
            return ", ".join(f"{op['id']}.{x} = {_rshort(f[x], 40)}" for x in f if x != "status") or f"{op['id']} 수정"
        return f"{op['id']} 수정 ({', '.join(keys[:6])}{'…' if len(keys) > 6 else ''})"
    if k == "remove_node":
        return f"{op['id']} 삭제"
    if k == "add_edge":
        return None
    return None


_STUDENT_VIA_E0 = ("답변", "사용자 설명", "사용자 메시지")   # E0 가 학생 입력을 대신 기록한 패치


def _is_student(p: dict[str, Any]) -> bool:
    return p["actor"] == "user" or (p["actor"] == "E0" and any(k in (p.get("rationale") or "") for k in _STUDENT_VIA_E0))


def log_entries(graph: ProjectGraph) -> list[dict[str, Any]]:
    """연구일지 항목 (상태 표시만 바꾼 이벤트는 뺀다)."""
    out = []
    decisions = graph.nodes
    for ev in graph.events:
        p = ev["patch"]
        by_user = p["actor"] == "user"
        created = iter(ev.get("created", []))
        ops_resolved = []
        for op in p["ops"]:     # ID 없이 넣은 노드는 반영 때 받은 ID 를 붙여 보여 준다
            if op["op"] == "add_node":
                nid = next(created, None)
                op = {**op, "node": {**op["node"], "id": op["node"].get("id") or nid}}
            ops_resolved.append(op)
        ops = [redact(t) for t in (_op_text(op, graph, by_user) for op in ops_resolved) if t]
        if not ops:
            continue
        dec = decisions.get(ev.get("decision") or "", {})
        calcs = [f"{c.get('fn')} → {_short(_v(c.get('output')), 30)}" + (" (추정)" if c.get("estimate") else "")
                 for c in (dec.get("calcs") or p.get("calcs") or [])]
        out.append({"rev": ev["rev"], "time": ev.get("time"), "actor": p["actor"], "who": _label(p["actor"]),
                    "student": _is_student(p), "ai": bool(p.get("ai_generated")), "why": redact(p.get("rationale", "")),
                    "what": ops, "calcs": calcs, "revert_of": p.get("revert_of")})
    return out


def research_log(graph: ProjectGraph) -> str:
    ents = log_entries(graph)
    lines = [f"# 연구일지 — {graph.name}", "",
             "> 설계 그래프의 변경 기록에서 자동으로 만든 일지입니다. 실험 관찰, 생각, 실패와 그 이유는 학생이 날짜별로 직접 덧붙여 쓰세요.",
             "> ✍ = 학생이 직접 한 결정, 🤖 = AI 제안이 들어간 변경 (검증 관문을 통과한 것만 기록됨).", ""]
    day = None
    for e in ents:
        d = (e["time"] or "날짜 기록 없음")[:10]
        if d != day:
            day = d
            lines += [f"## {d}", ""]
        mark = "✍ " if e["student"] else ("🤖 " if e["ai"] else "")
        t = (e["time"] or "")[11:16]
        head = f"- {t} [rev {e['rev']}] {mark}**{e['who']}**"
        if e["why"]:
            head += f" — {e['why']}"
        if e["revert_of"]:
            head += f" (rev {e['revert_of']} 되돌리기)"
        lines.append(head)
        for w in e["what"][:8]:
            lines.append(f"  - {w}")
        if len(e["what"]) > 8:
            lines.append(f"  - … 외 {len(e['what']) - 8}건")
        for c in e["calcs"][:5]:
            lines.append(f"  - 계산: {c}")
    if not ents:
        lines.append("_(아직 기록 없음)_")
    lines += ["", "## 학생 메모", "", "_(여기부터 학생이 직접 기록)_", ""]
    return "\n".join(lines)


# ---------------------------------------------------------------- AI 사용 내역
def _ai_nodes(graph: ProjectGraph) -> list[dict[str, Any]]:
    out, seen = [], set()
    for ev in graph.events:
        p = ev["patch"]
        if not p.get("ai_generated"):
            continue
        ids = list(ev.get("created", [])) + [op["id"] for op in p["ops"] if op["op"] == "update_fields"]
        for nid in ids:
            n = graph.nodes.get(nid)
            if n and nid not in seen and n["type"] != "Decision":
                seen.add(nid)
                out.append({"id": nid, "type": n["type"], "by": p["actor"], "rev": ev["rev"],
                            "verified": n.get("verified")})
    return out


def ai_usage(graph: ProjectGraph) -> dict[str, Any]:
    t = table()
    acts, agents = [], {}
    for i, e in enumerate(ai_calls(graph.ai_log), 1):
        model = e.get("model", "?")
        agents[model] = {"id": model, "type": "SoftwareAgent", "via": "하드웨어 AI 코파일럿"}
        acts.append({"id": f"ai-{i:03d}", "time": e.get("time"), "engine": e.get("engine"),
                     "element": t["ai_elements"].get(e.get("engine", ""), e.get("engine")),
                     "model": model, "request_id": e.get("request_id"), "stop_reason": e.get("stop_reason"),
                     "error": e.get("error"), "system": redact(e.get("system")), "prompt": redact(e.get("prompt")),
                     "response": redact(e.get("response"))})
    rej = [r for r in graph.rejections if r.get("ai_generated")]
    return {"project": graph.name, "agents": sorted(agents.values(), key=lambda a: a["id"]), "activities": acts,
            "entities": _ai_nodes(graph),
            "ai_discarded": [e for e in graph.ai_log if e.get("kind") in ("discarded", "overridden")],
            "ai_proposals_rejected": {"count": len(rej), "rules": sorted({x for r in rej for x in r.get("rules", [])})},
            "estimates": sorted(n["id"] for n in graph.nodes.values() if n.get("verified") == "ai_estimate"),
            "rules": t["ai_rules"], "rules_note": t["ai_rules_note"],
            "privacy_note": "이메일·전화번호 모양은 가렸습니다. 이름 등 다른 개인정보는 제출 전에 직접 확인하세요."}


def ai_usage_md(graph: ProjectGraph) -> str:
    u = ai_usage(graph)
    by_el: dict[str, list[dict[str, Any]]] = {}
    for a in u["activities"]:
        by_el.setdefault(f"{a['engine']} {a['element']}", []).append(a)
    lines = [f"# AI 사용 내역서 — {graph.name}", "",
             "이 프로젝트에서 생성형 AI 가 언제, 어느 요소에, 어떤 입력으로 쓰였는지의 기록입니다 (자동 생성).",
             "AI 출력은 검증 관문(스키마·규칙·계산 재검증)을 통과한 것만 설계에 반영되었습니다.", "",
             "## 사용한 도구", ""]
    lines += [f"- {a['id']} (경유: {a['via']})" for a in u["agents"]] or ["- 생성형 AI 를 사용하지 않았습니다."]
    lines += ["", "## 사용 요소", ""]
    lines.append(_md_table(["엔진·요소", "호출 수", "첫 사용", "마지막 사용"],
                           [[k, len(v), (v[0]["time"] or "")[:16], (v[-1]["time"] or "")[:16]]
                            for k, v in sorted(by_el.items())]))
    lines += ["## AI 제안이 들어간 설계 요소", ""]
    lines.append(_md_table(["노드", "종류", "엔진", "rev", "출처 수준"],
                           [[n["id"], n["type"], n["by"], n["rev"], n["verified"]] for n in u["entities"]]))
    lines += [f"- 출처가 확인되지 않아 '추정'으로 표시된 값이 있는 노드: {len(u['estimates'])}개",
              f"- 검증 관문이 반려한 AI 제안: {u['ai_proposals_rejected']['count']}회"
              + (f" (규칙: {', '.join(u['ai_proposals_rejected']['rules'])})" if u["ai_proposals_rejected"]["rules"] else ""),
              "", "## 프롬프트·응답 기록", "", "전체 기록은 ai_usage.json 에 있습니다. 아래는 앞부분만 보여 줍니다.", ""]
    for a in u["activities"]:
        lines.append(f"### {a['id']} · {a['time']} · {a['engine']} ({a['element']}) · {a['model']}")
        if a["error"]:
            lines.append(f"- 오류: {a['error']}")
        lines.append(f"- 입력: {_short(a['prompt'] or '', 300)}")
        lines.append(f"- 응답: {_short(a['response'] or '', 300)}")
        lines.append("")
    lines += ["## 관련 규정 (요약)", ""]
    lines += [f"- {r['text']} — [{r['source']}]({r['url']})" for r in u["rules"]]
    lines += [f"- {u['rules_note']}", "", f"> {u['privacy_note']}", ""]
    return "\n".join(lines)


# ---------------------------------------------------------------- 체크리스트·질문
def _sorted(graph: ProjectGraph, t: str) -> list[dict[str, Any]]:
    return sorted(graph.by_type(t), key=lambda n: n["id"])


def _auto(graph: ProjectGraph, key: str) -> tuple[bool | None, str]:
    budgets = _sorted(graph, "UncertaintyBudget")
    if key == "repro_ready":
        parts, nets = graph.by_type("PartInstance"), graph.by_type("Net")
        return bool(parts and nets), f"부품 {len(parts)}종, 넷 {len(nets)}개"
    if key == "multi_condition":
        reqs = [r for r in graph.by_type("Requirement") if r.get("verify_by") == "test"]
        if not reqs:
            return None, "시험으로 확인할 요구사항 없음"
        conds = {b.get("requirement"): len(b.get("measured") or []) for b in budgets}
        short = [r["id"] for r in reqs if conds.get(r["id"], 0) < 2]
        return not short, ("모든 요구사항 조건 2개 이상" if not short else f"조건 부족: {', '.join(short)}")
    if key == "repetitions":
        rows = [m for b in budgets for m in b.get("measured") or []]
        if not rows:
            return False, "시험 결과 없음"
        few = [f"{m['condition']}({m['n']}회)" for m in rows if m["n"] < _min_reps()]
        return not few, ("충분" if not few else f"부족: {', '.join(few[:5])}")
    if key == "can_verify":
        v = [b for b in budgets if b.get("requirement")]
        if not v:
            return None, "불확도 예산 없음"
        bad = [b["requirement"] for b in v if (b.get("verdict") or {}).get("can_verify") is False]
        return not bad, ("모두 판정 가능" if not bad else f"판정 불가: {', '.join(bad)}")
    if key == "safety":
        s = safety.summary(graph)
        return not s["blocked"] and not s["pending_confirm"], \
            f"차단 {len(s['blocked'])}, 확인 대기 {len(s['pending_confirm'])}, 확인됨 {len(s['confirmed'])}"
    if key == "ai_disclosure":
        n = len(ai_calls(graph.ai_log))
        return True, (f"AI 호출 {n}회 기록 (ai_usage.md)" if n else "AI 사용 없음 — 내역서에 '사용하지 않음' 명시")
    if key == "independence":
        n = sum(1 for e in log_entries(graph) if e["student"])
        return n > 0, f"학생이 직접 한 변경·답변 {n}건"
    return None, ""


def checklist(graph: ProjectGraph) -> list[dict[str, Any]]:
    out = []
    for c in table()["checklist"]:
        done, detail = _auto(graph, c["auto"]) if c["auto"] else (None, "학생이 직접 확인")
        out.append({"id": c["id"], "text": c["text"], "done": done, "detail": detail})
    return out


def understanding_questions(graph: ProjectGraph, limit: int = 15) -> list[str]:
    qs: list[str] = []
    blocks = {b["id"]: b for b in graph.by_type("FunctionBlock")}
    for r in _sorted(graph, "Requirement"):
        if r.get("shrink") or r.get("feasible") is False:
            qs.append(f"요구사항 '{r['text']}' 의 목표를 왜 {r.get('target')} {r.get('unit', '')} 로 정했나요? 처음 목표와 무엇이 다른가요?")
    for b in _sorted(graph, "FunctionBlock"):
        if b.get("added_by_rule"):
            qs.append(f"'{b.get('name', b['role'])}' 블록은 왜 필요한가요? 없으면 어떤 일이 생기나요?")
    for p in _sorted(graph, "PartInstance")[:5]:
        blk = blocks.get(p.get("block"), {})
        qs.append(f"{blk.get('name', p.get('block'))} 에 '{p.get('name', p.get('catalog_id'))}' 를 고른 이유는? 다른 안과 무엇을 맞바꿨나요?")
    if any(n.get("key", "").startswith(safety.KEY_PREFIX) and n.get("active", True) for n in graph.by_type("Issue")):
        qs.append("이 장치의 가장 큰 위험은 무엇이고, 어떻게 대비했나요?")
    for b in _sorted(graph, "UncertaintyBudget"):
        for q in b.get("questions") or []:
            if q not in qs:
                qs.append(q)
    return qs[:limit]


# ---------------------------------------------------------------- 보고서 골격
def _fact_table(graph: ProjectGraph, kind: str) -> str:
    if kind == "requirements":
        return _md_table(["ID", "요구사항", "목표", "허용오차", "우선순위", "출처 수준"],
                         [[r["id"], r["text"], f"{r.get('target')} {r.get('unit', '')}", r.get("tolerance"),
                           r.get("priority"), r.get("verified")] for r in _sorted(graph, "Requirement")])
    if kind == "blocks":
        return _md_table(["ID", "기능 블록", "역할"],
                         [[b["id"], b.get("name"), b["role"]] for b in _sorted(graph, "FunctionBlock")])
    if kind == "bom":
        return _md_table(["ID", "부품", "수량", "카탈로그", "출처 수준"],
                         [[p["id"], p.get("name"), p.get("qty"), p.get("catalog_id"), p.get("verified")]
                          for p in _sorted(graph, "PartInstance")])
    if kind == "test_plan":
        return _md_table(["측정량", "조건", "조건당 횟수"],
                         [[m["text"].split(" ")[0], ", ".join(m.get("conditions", [])), m.get("n_per_condition")]
                          for m in _sorted(graph, "MitigationPlan") if m.get("kind") == "test_plan"])
    if kind == "test_results":
        return _md_table(["측정량", "조건", "n", "평균", "표준편차", "합성 u", "단위"],
                         [[b["quantity"], m["condition"], m["n"], m["mean"], m.get("s"), m.get("u"), b["unit"]]
                          for b in _sorted(graph, "UncertaintyBudget") for m in b.get("measured") or []])
    if kind == "uncertainty":
        return _md_table(["측정량", "방법", "U (k=2)", "판정"],
                         [[b["quantity"], b.get("method"), f"{b.get('U')} {b.get('unit')}",
                           {True: "판정 가능", False: "판정 불가", None: "기준 없음"}.get((b.get("verdict") or {}).get("can_verify"), "-")]
                          for b in _sorted(graph, "UncertaintyBudget")])
    return ""


def report_skeleton(graph: ProjectGraph) -> str:
    sk = table()["report_skeleton"]
    lines = [f"# {sk['title']} — {graph.name}", "", f"> {sk['note']}", ""]
    for s in sk["sections"]:
        lines += [f"## {s['title']}", ""]
        who = "✍ 학생이 직접 작성 (이 사이트는 이 부분의 문장을 만들지 않습니다)" if s["write"] == "student_only" \
            else "✍ 학생이 작성"
        lines += [f"_{who}_", ""]
        lines += [f"- 도움 질문: {q}" for q in s["prompts"]]
        lines.append("")
        for tkind in s.get("tables", []):
            lines += [f"**사실 표 ({tkind})** — 설계 그래프에서 옮김", "", _fact_table(graph, tkind)]
    lines += ["## 부록 A. 계산된 측정 한계 (참고용, 해석은 학생이)", ""]
    lines += [f"- {l['text']}" for l in _sorted(graph, "Limitation")] or ["_(없음)_"]
    lines += ["", "## 부록 B. 이해 확인 질문", ""]
    lines += [f"{i}. {q}" for i, q in enumerate(understanding_questions(graph), 1)] or ["_(없음)_"]
    lines += ["", "## 제출 체크리스트", ""]
    for c in checklist(graph):
        box = {True: "[x]", False: "[ ]", None: "[ ]"}[c["done"]]
        lines.append(f"- {box} {c['text']} — {c['detail']}")
    lines.append("")
    return "\n".join(lines)


# ---------------------------------------------------------------- 재현 패키지
def _artifact_refs(obj: Any, where: str, out: list[dict[str, Any]]) -> None:
    if isinstance(obj, dict):
        if "sha256" in obj and "name" in obj:
            out.append({"node": where, "name": obj["name"], "format": obj.get("format"), "sha256": obj["sha256"],
                        "bytes": obj.get("bytes"), "path": obj.get("path")})
            return
        for k, v in obj.items():
            if k != "snapshot":
                _artifact_refs(v, where, out)
    elif isinstance(obj, list):
        for x in obj:
            _artifact_refs(x, where, out)


def artifacts_of(graph: ProjectGraph) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for nid in sorted(graph.nodes):
        _artifact_refs(graph.nodes[nid], nid, out)
    seen, uniq = set(), []
    for a in out:
        if a["sha256"] not in seen:
            seen.add(a["sha256"])
            uniq.append(a)
    return uniq


def bom_csv(graph: ProjectGraph) -> str:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["id", "name", "qty", "maker", "mpn", "catalog_id", "block", "seller", "price_krw_min", "price_krw_max", "verified"])
    for p in _sorted(graph, "PartInstance"):
        o = p.get("offer") or {}
        pr = o.get("price_krw") or [None, None]
        w.writerow([p["id"], p.get("name"), p.get("qty"), p.get("maker"), p.get("mpn"), p.get("catalog_id"),
                    p.get("block"), o.get("seller"), pr[0], pr[1], p.get("verified")])
    return buf.getvalue()


def wiring_csv(graph: ProjectGraph) -> str:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["net", "class", "protocol", "mcu_pin", "members", "wire_color", "wire_awg", "wire_length_mm"])
    for n in sorted(graph.by_type("Net"), key=lambda n: (n.get("name") or n["id"])):
        wire = n.get("wire") or {}
        w.writerow([n.get("name") or n["id"], n.get("cls"), n.get("protocol"), n.get("mcu_pin"),
                    " ".join(n.get("members", [])), wire.get("color"), wire.get("gauge_awg"), wire.get("length_mm")])
    return buf.getvalue()


def repro_manifest(graph: ProjectGraph) -> dict[str, Any]:
    return {"project": graph.name, "rev": graph.rev, "state_hash": graph.state_hash(),
            "parts": len(graph.by_type("PartInstance")), "nets": len(graph.by_type("Net")),
            "code": [{"id": c["id"], "board": c.get("board"), "libs": c.get("libs"), "compile_ok": c.get("compile_ok")}
                     for c in _sorted(graph, "CodeArtifact")],
            "tests": [{"id": t["id"], "target": t.get("target"), "expected": t.get("expected")}
                      for t in _sorted(graph, "Test")],
            "artifacts": artifacts_of(graph),
            "files": ["bom.csv", "wiring.csv", "files/ (산출물 저장소에서 꺼낸 STL·SVG·코드 등)"],
            "note": "state_hash 는 설계 그래프(노드·연결)의 내용 해시입니다. 같은 해시면 같은 설계입니다."}


# ---------------------------------------------------------------- 묶음
def build_all(graph: ProjectGraph) -> dict[str, str]:
    return {
        "research_log.md": research_log(graph),
        "ai_usage.md": ai_usage_md(graph),
        "ai_usage.json": json.dumps(ai_usage(graph), ensure_ascii=False, indent=1),
        "report_skeleton.md": report_skeleton(graph),
        "repro/manifest.json": json.dumps(repro_manifest(graph), ensure_ascii=False, indent=1),
        "repro/bom.csv": bom_csv(graph),
        "repro/wiring.csv": wiring_csv(graph),
    }


def export(graph: ProjectGraph, dest_dir: str | Path) -> list[Path]:
    from . import artifacts
    dest = Path(dest_dir)
    written = []
    for name, text in build_all(graph).items():
        f = dest / name
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text, encoding="utf-8-sig" if name.endswith(".csv") else "utf-8")
        written.append(f)
    seen: set[str] = set()
    for a in artifacts_of(graph):
        rel = _safe_rel(a["node"], a.get("path") or a["name"])   # 노드별 폴더: 이름이 같은 다른 파일이 덮어쓰지 않게
        if rel is None or rel in seen:
            continue
        seen.add(rel)
        data = artifacts.store().get(a)
        if data is None:
            continue
        f = dest / "repro" / "files" / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(data)
        written.append(f)
    return written


def _safe_rel(node: str, path: str) -> str | None:
    """repro/files 아래 상대 경로 (절대 경로·'..'·드라이브 문자는 버림)."""
    parts = [p for p in str(path).replace("\\", "/").split("/") if p and p not in (".", "..") and ":" not in p]
    if not parts:
        return None
    return "/".join([re.sub(r"[^A-Za-z0-9_.-]", "_", node)] + parts)
