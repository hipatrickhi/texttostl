"""미리보기: 연산을 그래프 사본에 반영하고 엔진을 사본에서 돌려 무엇이 바뀌는지 보여 준다. 원본은 그대로.

- AI 는 끈다 (LLM(enabled=False)): 비용·시간이 없고, 같은 입력이면 같은 결과라 적용(패치 재생)이 미리보기와 같아진다.
  AI CAD 도 llm.available() 이 거짓이라 새로 부르지 않는다. AI 3D 장면은 to_design(ai=True) 에서만 돌므로 해당 없음.
- 산출물(STL·SVG·코드)은 artifacts.scratch() 덧층에만 쓴다 — 미리보기가 디스크에 파일을 남기지 않는다.
- runtime.previewing(): 펌웨어 컴파일을 건너뛴다 (환경변수가 아니라 문맥 변수라 다른 요청에 영향 없음).
- 결과의 patches 는 사본에 반영된 이벤트 패치 전부 (적용할 때 같은 순서로 관문에 다시 낸다).
  _blobs/_index 는 그 패치가 가리키는 새 산출물 (JSON 이 아님 — chatlog.save_proposal 이 따로 저장).
"""
from __future__ import annotations

from typing import Any

from ..engines.e0_orchestrator import Orchestrator
from ..graph.store import ProjectGraph
from ..llm import LLM
from ..runtime import previewing
from ..services import artifacts
from .ops import OpError, describe, run_ops


_CLOSED = ("resolved", "confirmed", "done", "answered", "dismissed")


def _parts(g: ProjectGraph) -> dict[str, dict[str, Any]]:
    """블록 ID → 고른 부품 {id, name, catalog_id, qty}."""
    out = {}
    for p in g.by_type("PartInstance"):
        out[p.get("block") or p["id"]] = {"id": p["id"], "name": p.get("name"), "catalog_id": p.get("catalog_id"),
                                          "qty": p.get("qty")}
    return out


def _open_issues(g: ProjectGraph) -> dict[tuple, dict[str, Any]]:
    """아직 살아 있는 문제(열림·확인 대기)를 (규칙, 대상) 으로 (ID 가 아니라 내용으로 비교한다)."""
    return {(i.get("rule_id"), tuple(sorted(i.get("targets") or []))): i
            for i in g.by_type("Issue")
            if i.get("active", True) and i.get("state", "open") not in _CLOSED}


def summarize(before: ProjectGraph, after: ProjectGraph, bom_before: dict, bom_after: dict) -> dict[str, Any]:
    pb, pa = _parts(before), _parts(after)
    changed = []
    for blk in sorted(set(pb) | set(pa)):
        a, b = pb.get(blk), pa.get(blk)
        if (a or {}).get("catalog_id") != (b or {}).get("catalog_id") or (a or {}).get("qty") != (b or {}).get("qty"):
            role = (after.nodes.get(blk) or before.nodes.get(blk) or {}).get("role")
            changed.append({"block": blk, "role": role, "before": a, "after": b})
    ib, ia = _open_issues(before), _open_issues(after)
    new_issues = [{"rule_id": i.get("rule_id"), "severity": i.get("severity"), "owner": i.get("owner"),
                   "targets": i.get("targets"), "message": i.get("message"), "safety": i.get("owner") == "E14"}
                  for k, i in ia.items() if k not in ib]
    resolved = [{"rule_id": i.get("rule_id"), "message": i.get("message")} for k, i in ib.items() if k not in ia]

    def count(g: ProjectGraph, t: str) -> int:
        return len(g.by_type(t))

    return {
        "parts_changed": changed,
        "nets": [count(before, "Net"), count(after, "Net")],
        "bindings": [count(before, "Binding"), count(after, "Binding")],
        "new_issues": new_issues,
        "new_safety_issues": [i for i in new_issues if i["safety"]],
        "resolved_issues": resolved,
        "bom_total_krw": [bom_before["total_krw"], bom_after["total_krw"]],
        "bom_diff_krw": [bom_after["total_krw"][0] - bom_before["total_krw"][0],
                         bom_after["total_krw"][1] - bom_before["total_krw"][1]],
    }


def related_blocks(after: ProjectGraph, removed: list[str]) -> list[dict[str, Any]]:
    """블록을 뺀 뒤, 그 블록 때문에 필요했던(완전성 규칙의 require_role) 블록 중 이제 필요하게 만드는 블록이 없는 것.
    자동으로 빼지 않고 힌트로만 돌려준다 (예: 모터를 빼면 드라이버)."""
    from ..services import domain
    pack = next((a.get("value") for a in after.by_type("Assumption") if a.get("key") == "domain_pack"), None)
    live = [b for b in after.by_type("FunctionBlock") if not b.get("excluded")]
    live_roles = {b["role"] for b in live}
    gone_roles = {(after.nodes.get(i) or {}).get("role") for i in removed}
    out = []
    for rule in domain.completeness_rules(pack):
        need, triggers = rule["require_role"], set(rule["if_any_role"])
        if not (gone_roles & triggers) or need not in live_roles or live_roles & triggers:
            continue
        b = next(x for x in live if x["role"] == need)
        if b["id"] not in {r["block_id"] for r in out}:
            out.append({"block_id": b["id"], "role": need, "name": b.get("name") or need, "rule": rule["id"],
                        "question": f"{b.get('name') or need} 도 뺄까요? ({rule['why']})"})
    return out


def preview(g: ProjectGraph, ops: list[dict[str, Any]], rationale: str = "대화 변경") -> dict[str, Any]:
    """연산을 사본에서 돌려 본 결과. ok=False 면 reason(사용자에게 보여 줄 이유)과 gate_issues."""
    base_rev, base_hash = g.rev, g.state_hash()
    s = g.snapshot()
    o = Orchestrator(s, LLM(enabled=False))
    out: dict[str, Any] = {"base_rev": base_rev, "base_hash": base_hash, "ops": ops,
                           "ops_text": [describe(op) for op in ops], "rationale": rationale}
    with artifacts.scratch() as overlay, previewing():
        bom_before = o.bom()
        n_rej = len(s.rejections)
        try:
            results = run_ops(o, ops, rationale)
        except OpError as e:
            return {**out, "ok": False, "reason": str(e)[:600],
                    "gate_issues": [{"rules": r.get("rules", []), "messages": r.get("messages", [])}
                                    for r in s.rejections[n_rej:]]}
        out.update(summarize(g, s, bom_before, o.bom()))
    out.update({
        "ok": True,
        "after_rev": s.rev, "after_hash": s.state_hash(),
        "engines": [{"engine": r.engine, "status": r.status} for r in results],
        "patches": [e["patch"] for e in s.events if e["rev"] > base_rev],
        "profile_after": s.profile,
        "related_blocks": related_blocks(s, [op["block_id"] for op in ops if op.get("op") == "remove_block"]),
        # 미리보기가 새로 만든 산출물 (메모리). 제안을 저장할 때 따로 파일로 두고, 적용할 때 진짜 저장소에 넣는다.
        "_blobs": dict(overlay._mem), "_index": dict(overlay._meta),
    })
    return out
