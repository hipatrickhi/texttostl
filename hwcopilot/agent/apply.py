"""적용: 미리보기에서 본 변경을 실제 프로젝트에 반영한다.

1. 기준 확인: 제안의 base_rev·base_hash 가 지금 그래프와 다르면 StaleProposal ("다시 미리보기").
2. 적용 전 스냅샷 저장 (chatlog.save_snapshot) — 정확 복원(restore_patch)의 기준.
3. 패치 재생: 미리보기 사본에 반영됐던 이벤트 패치를 같은 순서로 관문에 다시 낸다 (사본에서 해 보고 성공하면 채택).
   미리보기가 만든 산출물(STL·SVG·코드)은 진짜 저장소에 먼저 넣는다. 결과 state_hash 가 미리보기와 같아야 성공.
4. 재생이 실패하면(관문 거부·해시 다름) 연산을 엔진으로 다시 돌린다 (AI 끔). 이때는 "미리보기와 다를 수 있음" 을 남긴다.
"""
from __future__ import annotations

import copy
import json
from typing import Any

from ..engines.e0_orchestrator import Orchestrator
from ..engines.e13_verify import Gate
from ..graph.store import Patch, ProjectGraph
from ..llm import LLM
from ..services import artifacts
from .ops import OpError, run_ops

DIFFERS_NOTE = "미리보기와 다를 수 있음 — 미리본 변경을 그대로 다시 적용하지 못해 엔진을 다시 돌렸어요."


class StaleProposal(Exception):
    """제안 이후 프로젝트가 바뀌었거나 이미 적용한 제안. 다시 미리보기 해야 한다."""


class ApplyFailed(Exception):
    """재생도, 엔진 재실행도 관문을 통과하지 못함. 프로젝트는 그대로."""


def patch_from(d: dict[str, Any]) -> Patch:
    return Patch(actor=d["actor"], base_rev=d["base_rev"], ops=copy.deepcopy(d.get("ops", [])),
                 rationale=d.get("rationale", ""), sources=list(d.get("sources", [])),
                 calcs=copy.deepcopy(d.get("calcs", [])), ai_generated=bool(d.get("ai_generated")),
                 revert_of=d.get("revert_of"), restore=bool(d.get("restore")))


def _put_blobs(blobs: dict[str, bytes], index: dict[str, str]) -> None:
    st = artifacts.store()
    for sha, b in blobs.items():
        if st.get(sha) is None:
            st.put(b, sha, "bin")
    for key, raw in index.items():
        if st.recall(key) is None:
            st.remember(key, json.loads(raw))


def _replay(g: ProjectGraph, prop: dict[str, Any]) -> ProjectGraph | None:
    s = g.snapshot()
    gate = Gate(s)
    for d in prop.get("patches") or []:
        res = gate.submit(patch_from(d))
        if not res.ok:
            return None
    s.profile = copy.deepcopy(prop.get("profile_after", s.profile))
    return s if s.state_hash() == prop.get("after_hash") else None


def apply_to_graph(g: ProjectGraph, prop: dict[str, Any], blobs: dict[str, bytes] | None = None,
                   index: dict[str, str] | None = None) -> tuple[ProjectGraph, dict[str, Any]]:
    """제안을 반영한 새 그래프(사본)와 결과. 원본 g 는 바꾸지 않는다 (호출한 쪽이 저장)."""
    if prop.get("applied"):
        raise StaleProposal("이미 적용한 제안이에요.")
    if not prop.get("ok"):
        raise StaleProposal("관문을 통과하지 못한 제안은 적용할 수 없어요.")
    if prop.get("base_rev") != g.rev or prop.get("base_hash") != g.state_hash():
        raise StaleProposal("미리본 뒤에 설계가 바뀌었어요. 다시 미리보기 해 주세요.")
    _put_blobs(blobs or {}, index or {})
    s = _replay(g, prop)
    if s is not None:
        return s, {"mode": "replay", "differs": False, "note": None, "rev": s.rev, "hash": s.state_hash()}
    s = g.snapshot()
    try:
        run_ops(Orchestrator(s, LLM(enabled=False)), prop.get("ops") or [], prop.get("rationale") or "대화 변경")
    except OpError as e:
        raise ApplyFailed(str(e)[:600]) from e
    return s, {"mode": "rerun", "differs": s.state_hash() != prop.get("after_hash"), "note": DIFFERS_NOTE,
               "rev": s.rev, "hash": s.state_hash()}


def apply_proposal(pid: str, prop_id: str) -> tuple[ProjectGraph, dict[str, Any]]:
    """저장된 제안을 프로젝트에 적용하고 저장한다 (프로젝트 잠금 안에서). 대화 기록에 결과를 남긴다."""
    from ..web import chatlog, store
    with store.locked(pid):
        g, runs = store.load(pid)
        prop = chatlog.get_proposal(pid, prop_id)
        if prop is None:
            raise KeyError(prop_id)
        blobs, index = chatlog.proposal_blobs(pid, prop_id)
        new, info = apply_to_graph(g, prop, blobs, index)
        chatlog.save_snapshot(pid, g)                       # 적용 전 상태 (rev = base_rev) — 복원 기준
        store.save(pid, new, runs)
        chatlog.save_proposal(pid, {**prop, "applied": True, "applied_rev": new.rev, "apply_mode": info["mode"]})
        chatlog.append(pid, {"role": "system", "kind": "applied", "proposal_id": prop_id,
                             "rev_before": g.rev, "rev_after": new.rev, "ops": prop.get("ops_text", []),
                             "mode": info["mode"], "differs": info["differs"], "note": info["note"]})
    return new, info
