"""웹 서비스 계층: 웹 요청 하나 = 프로젝트 잠금 → 그래프 읽기 → 엔진(E0 오케스트레이터) 호출 → 저장.

엔진은 CLI 와 같은 길로 부른다 (hwcopilot/cli.py):
  새 프로젝트  Orchestrator.start / 답변 answer / 값 변경 change / 자연어 handle
  조립 단계    Job("E9", Task("check_log"|"confirm", targets=[단계], constraints={"step", "log"|"value"}))
  시험 기록    Job("E10", Task("record", constraints={"test", "log"|"result", "condition", "n_samples"}))
  안전 확인    services.safety.confirm      되돌리기  graph.store.revert_patch → 관문 → 영향받는 엔진 재실행
화면용 데이터는 view() 가 그래프에서 모은다 (화면은 그래프를 읽기만 한다 — 설계서 원칙 1).
"""
from __future__ import annotations

import io
import json
import tempfile
import zipfile
from pathlib import Path
from typing import Any

from ..ai_discard import proposal_counts
from ..engines.base import RunResult, Task
from ..engines.e0_orchestrator import Job, Orchestrator
from ..engines.e13_verify import Gate
from ..graph.store import ProjectGraph, RevertConflict, revert_patch
from ..llm import LLM
from ..services import artifacts, docs, gaps, safety, wiring
from . import store

DOC_FILES = ("research_log.md", "ai_usage.md", "report_skeleton.md", "ai_usage.json",
             "repro/manifest.json", "repro/bom.csv", "repro/wiring.csv")
MAX_BRIEF = 2000
MAX_LOG = 200_000


class UserError(ValueError):
    """사용자에게 그대로 보여 줄 오류 (HTTP 400)."""


def _runs_to_log(runs: list[dict[str, Any]]) -> list[RunResult]:
    return [RunResult(r["engine"], r["status"], r.get("message", "")) for r in runs]


def _results(rs: list[RunResult]) -> list[dict[str, Any]]:
    return [{"engine": r.engine, "status": r.status, "message": r.message} for r in rs]


class Session:
    """with Session(pid) as s: s.o.answer(...)  — 잠금·읽기·저장을 한 번에."""

    def __init__(self, pid: str, create: bool = False, name: str = "project") -> None:
        self.pid = pid
        self.create = create
        self.name = name
        self._cm = store.locked(pid)

    def __enter__(self) -> "Session":
        self._cm.__enter__()
        try:
            if self.create:
                self.g, self.runs = ProjectGraph(self.name), []
            else:
                self.g, self.runs = store.load(self.pid)
        except Exception:
            self._cm.__exit__(None, None, None)
            raise
        self.o = Orchestrator(self.g, LLM())
        self.o.log = _runs_to_log(self.runs)
        self.n0 = len(self.o.log)
        return self

    def new_results(self) -> list[dict[str, Any]]:
        return _results(self.o.log[self.n0:])

    def __exit__(self, exc_type, exc, tb) -> None:
        try:
            if exc_type is None:
                store.save(self.pid, self.g, _results(self.o.log))
                gaps.record(self.g, self.pid)     # 저장이 성공했을 때만. 실패해도 예외를 내지 않는다
        finally:
            self._cm.__exit__(exc_type, exc, tb)


# ---------------------------------------------------------------- 쓰기
def create(brief: str, answers: dict[str, Any] | None = None) -> dict[str, Any]:
    brief = (brief or "").strip()
    if not brief:
        raise UserError("만들고 싶은 기계를 한두 문장으로 설명해 주세요.")
    if len(brief) > MAX_BRIEF:
        raise UserError(f"설명은 {MAX_BRIEF}자 이하로 써 주세요.")
    pid = store.new_id()
    clean = {k: v for k, v in (answers or {}).items() if v not in (None, "", [])}
    with Session(pid, create=True, name=brief[:40]) as s:
        s.o.start(brief, {"answers": clean})
        out = s.new_results()
    return {"id": pid, "results": out}


def answer(pid: str, key: str, value: Any) -> dict[str, Any]:
    if not key:
        raise UserError("질문 key 가 필요합니다.")
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except json.JSONDecodeError:
            pass
    with Session(pid) as s:
        s.o.answer(key, value)
        return {"results": s.new_results()}


def change(pid: str, node_id: str, fields: dict[str, Any]) -> dict[str, Any]:
    if not fields:
        raise UserError("바꿀 값이 없습니다.")
    with Session(pid) as s:
        if node_id not in s.g.nodes:
            raise UserError(f"없는 항목: {node_id}")
        s.o.change(node_id, **fields)
        return {"results": s.new_results()}


def message(pid: str, text: str) -> dict[str, Any]:
    text = (text or "").strip()
    if not text:
        raise UserError("메시지가 비어 있습니다.")
    with Session(pid) as s:
        r = s.o.handle(text[:MAX_BRIEF])
        return {"intent": r.get("intent"), "results": s.new_results()}


def confirm_safety(pid: str, issue_id: str, by: str, role: str, note: str = "") -> dict[str, Any]:
    with Session(pid) as s:
        try:
            res = safety.confirm(s.g, issue_id, by, role, note)
        except ValueError as e:
            raise UserError(str(e)) from e
        if not res.ok:
            raise UserError(res.errors_text())
        s.o.enqueue_stale(f"안전 확인 {issue_id}", include_e1=False)
        s.o.run()
        return {"results": s.new_results()}


def judge_step(pid: str, step_id: str, log: str | None = None, value: float | None = None,
               done: bool = False, by: str = "", role: str = "") -> dict[str, Any]:
    with Session(pid) as s:
        st = s.g.nodes.get(step_id)
        if not st or st["type"] != "Step":
            raise UserError(f"없는 조립 단계: {step_id}")
        if log is not None:
            if len(log) > MAX_LOG:
                raise UserError("직렬 로그가 너무 깁니다.")
            task = Task("check_log", targets=[step_id], constraints={"step": step_id, "log": log})
        elif value is not None or done:
            c: dict[str, Any] = {"step": step_id, "value": value}
            if by:
                c["by"] = by        # 안전 단계는 보호자·지도교사 이름과 역할이 필요하다 (E9)
            if role:
                c["role"] = role
            task = Task("confirm", targets=[step_id], constraints=c)
        else:
            raise UserError("직렬 로그, 잰 값, 완료 확인 중 하나가 필요합니다.")
        s.o.queue.append(Job("E9", task, "웹: 사용자 단계 판정"))
        s.o.run()
        return {"results": s.new_results(), "step": _strip(s.g.nodes.get(step_id, {}))}


def record_test(pid: str, test_id: str, log: str | None = None, result: Any = None, condition: str | None = None,
                n_samples: int | None = None, calibrated: list[str] | None = None) -> dict[str, Any]:
    c: dict[str, Any] = {"test": test_id}
    if log is not None:
        if len(log) > MAX_LOG:
            raise UserError("직렬 로그가 너무 깁니다.")
        c["log"] = log
    elif result is not None:
        c["result"] = result
    else:
        raise UserError("직렬 로그나 측정값이 필요합니다.")
    for k, v in (("condition", condition), ("n_samples", n_samples), ("calibrated", calibrated)):
        if v not in (None, "", []):
            c[k] = v
    with Session(pid) as s:
        s.o.queue.append(Job("E10", Task("record", constraints=c), "웹: 시험 결과 기록"))
        s.o.run()
        s.o.enqueue_stale("시험 결과", include_e1=False)
        s.o.queue.append(Job("E11", Task("recheck"), "시험 결과 분석"))
        s.o.run()
        return {"results": s.new_results()}


def revert(pid: str, rev: int, force: bool = False) -> dict[str, Any]:
    with Session(pid) as s:
        try:
            inv = revert_patch(s.g, int(rev), force=force)
        except RevertConflict as e:
            raise UserError("되돌리기 충돌: " + "; ".join(e.conflicts) + " (강제로 되돌리려면 force)") from e
        except KeyError as e:
            raise UserError(f"rev {rev} 기록이 없습니다.") from e
        res = Gate(s.g).submit(inv)
        if not res.ok:
            raise UserError("되돌리기 반려: " + res.errors_text())
        s.o.enqueue_stale(f"rev {rev} 되돌리기")
        s.o.run()
        return {"results": s.new_results()}


def rerun(pid: str) -> dict[str, Any]:
    with Session(pid) as s:
        s.o.enqueue_all("웹: 전체 다시 계산")
        s.o.run()
        return {"results": s.new_results()}


def delete(pid: str) -> bool:
    with store.locked(pid):
        return store.delete(pid)


# ---------------------------------------------------------------- 읽기
def _strip(n: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in n.items() if k not in ("snapshot",)}


def _nodes(g: ProjectGraph, t: str, key=lambda n: n["id"]) -> list[dict[str, Any]]:
    return [_strip(n) for n in sorted(g.by_type(t), key=key)]


def view(pid: str) -> dict[str, Any]:
    with store.locked(pid):
        g, runs = store.load(pid)
    o = Orchestrator(g, LLM(enabled=False))
    o.log = _runs_to_log(runs)
    st = o.status()
    last = {r["engine"]: r for r in runs}
    steps = _nodes(g, "Step", key=lambda n: (n.get("order", 0), n["id"]))
    for s_ in steps:
        try:
            s_["gate"] = safety.step_gate(g, s_["id"])
        except Exception:  # noqa: BLE001 - 안전 정보는 보조. 실패해도 화면은 그린다
            s_["gate"] = None
    issues = _nodes(g, "Issue")
    safety_issues = [i for i in issues if str(i.get("key", "")).startswith(safety.KEY_PREFIX) and i.get("active", True)]
    other_issues = [i for i in issues if i not in safety_issues and i.get("state") != "resolved" and i.get("active", True)]
    try:
        svg_ok = bool(g.by_type("Net"))
    except Exception:  # noqa: BLE001
        svg_ok = False
    brief = next((b.get("text") for b in g.by_type("Brief")), "")
    return {
        "id": pid, "name": g.name, "rev": g.rev, "brief": brief, "status": st,
        "runs": {e: {"status": r["status"], "message": r.get("message", "")} for e, r in last.items()},
        "requirements": _nodes(g, "Requirement"), "assumptions": _nodes(g, "Assumption"),
        "questions": [q for q in _nodes(g, "OpenQuestion") if q.get("state") == "open"],
        "blocks": _nodes(g, "FunctionBlock"), "links": _nodes(g, "BlockLink"),
        "specs": _nodes(g, "PartSpec"), "parts": _nodes(g, "PartInstance"),
        "nets": _nodes(g, "Net", key=lambda n: (n.get("cls", ""), n.get("name") or n["id"])),
        "rails": _nodes(g, "Rail"), "bindings": _nodes(g, "Binding"), "has_wiring_svg": svg_ok,
        "custom_parts": _nodes(g, "CustomPart"), "cad": _nodes(g, "CadSource"),
        "placements": _nodes(g, "Placement"), "mates": _nodes(g, "Mate"),
        "plans": _nodes(g, "ProcessPlan"), "vendor_guides": _nodes(g, "VendorGuide"),
        "steps": steps, "tests": _nodes(g, "Test"), "code": _nodes(g, "CodeArtifact"),
        "budgets": _nodes(g, "UncertaintyBudget"), "limitations": _nodes(g, "Limitation"),
        "mitigations": _nodes(g, "MitigationPlan"),
        "safety_issues": safety_issues, "issues": other_issues,
        "change_requests": [c for c in _nodes(g, "ChangeRequest") if c.get("state") not in ("done", "rejected")],
        "log": docs.log_entries(g)[-80:],
        "docs": list(DOC_FILES), "ai_enabled": LLM().available(),
        "ai_discards": [e for e in g.ai_log if e.get("kind") in ("discarded", "overridden")],
        "ai_proposals": proposal_counts(g),
    }


def doc(pid: str, name: str) -> tuple[str, str]:
    if name not in DOC_FILES:
        raise KeyError(name)
    with store.locked(pid):
        g, _ = store.load(pid)
    text = docs.build_all(g)[name]
    ctype = {"md": "text/markdown", "json": "application/json", "csv": "text/csv"}[name.rsplit(".", 1)[1]]
    return text, ctype


def wiring_svg(pid: str) -> str:
    with store.locked(pid):
        g, _ = store.load(pid)
    return wiring.render_svg(g)


def artifact(pid: str, sha: str) -> tuple[bytes, dict[str, Any]]:
    """이 프로젝트가 참조하는 산출물만 내려보낸다."""
    with store.locked(pid):
        g, _ = store.load(pid)
    ref = next((a for a in docs.artifacts_of(g) if a["sha256"] == sha), None)
    if ref is None:
        raise KeyError(sha)
    data = artifacts.store().get(ref)
    if data is None:
        raise KeyError(sha)
    return data, ref


def export_zip(pid: str) -> bytes:
    with store.locked(pid):
        g, _ = store.load(pid)
    buf = io.BytesIO()
    with tempfile.TemporaryDirectory() as tmp:
        files = docs.export(g, tmp)
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            for f in files:
                z.write(f, Path(f).relative_to(tmp).as_posix())
    return buf.getvalue()
