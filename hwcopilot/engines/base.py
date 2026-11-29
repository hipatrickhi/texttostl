"""전문 에이전트 공통 틀.

연결 규칙 (설계서):
  - 에이전트끼리 서로 호출하지 않는다. 필요한 정보는 그래프 뷰에서 읽는다.
  - 그래프를 고치는 길은 propose() -> 검증 관문 하나뿐이다.
  - 다른 엔진이 고칠 문제는 change_request() 로 ChangeRequest 노드를 남긴다.
  - 한 번 실행에 도구 호출 12회, 검증 반려 후 재시도 3회가 상한. 넘으면 "needs_review".
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable

from ..graph.store import Patch, ProjectGraph
from ..graph.views import build_view
from ..llm import LLM
from .e13_verify import Gate, GateResult

MAX_TOOL_CALLS = 12
MAX_RETRIES = 3


class BudgetExceeded(Exception):
    pass


@dataclass
class Task:
    kind: str                      # 작업 종류 (예: "draft", "recheck", "answer")
    targets: list[str] = field(default_factory=list)
    constraints: dict[str, Any] = field(default_factory=dict)
    max_tool_calls: int = MAX_TOOL_CALLS


@dataclass
class RunResult:
    engine: str
    status: str                    # "ok" | "needs_review" | "skipped"
    message: str = ""
    revs: list[int] = field(default_factory=list)
    issues: list[dict[str, Any]] = field(default_factory=list)


class Engine:
    code = "E?"
    name = ""
    view = "brief"

    def __init__(self, graph: ProjectGraph, llm: LLM | None = None) -> None:
        self.graph = graph
        self.gate = Gate(graph)
        self.llm = llm or LLM(enabled=False)
        self._tool_calls = 0
        self._max_tool_calls = MAX_TOOL_CALLS

    # ----- 공통 도구 -----
    def tool(self, name: str, fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
        """서비스(계산기, 규칙 검사기 등) 호출. 호출 수를 센다."""
        self._tool_calls += 1
        if self._tool_calls > self._max_tool_calls:
            raise BudgetExceeded(f"{self.code}: 도구 호출 {self._max_tool_calls}회 초과 ({name})")
        return fn(*args, **kwargs)

    def read_view(self, targets: list[str] | None = None) -> dict[str, Any]:
        return build_view(self.graph, self.view, targets)

    def new_patch(self, rationale: str = "", ai: bool = False) -> Patch:
        return Patch(actor=self.code, base_rev=self.graph.rev, rationale=rationale, ai_generated=ai)

    def propose(self, patch: Patch, fix: Callable[[Patch, GateResult], Patch | None] | None = None) -> GateResult:
        """관문에 제출. 반려되면 fix(patch, result) 로 고친 패치를 받아 최대 3회 재시도."""
        result = self.gate.submit(patch)
        tries = 0
        while not result.ok and fix is not None and tries < MAX_RETRIES:
            tries += 1
            patch = fix(patch, result)
            if patch is None:
                break
            result = self.gate.submit(patch)
        return result

    def change_request(self, to: str, targets: list[str], reason: str) -> GateResult:
        p = self.new_patch(f"{to} 에 변경 요청")
        p.add_node({"id": "$cr", "type": "ChangeRequest", "frm": self.code, "to": to,
                    "targets": targets, "reason": reason, "state": "open"})
        return self.gate.submit(p)

    # ----- 실행 -----
    # True 면 execute 가 자기 소유 노드를 매번 전부 다시 계산한다는 뜻.
    # 성공 후 남은 stale 표시를 지운다 (바뀐 값이 없어 패치가 비어도 "확인 완료").
    recomputes_all = False
    # 다른 엔진이 쓰는 노드 중 이 엔진이 읽는 종류. E0 는 이 종류가 이 엔진의 마지막 실행 뒤에 바뀌면 다시 돌린다
    # (예: E7 의 Placement 가 생기면 E5 가 전선 길이를 다시 잰다).
    inputs: tuple[str, ...] = ()

    def run(self, task: Task) -> RunResult:
        self._tool_calls = 0
        self._max_tool_calls = task.max_tool_calls
        try:
            result = self.execute(task)
        except BudgetExceeded as e:
            return RunResult(self.code, "needs_review", f"확인 필요: {e}")
        if result.status == "ok" and self.recomputes_all:
            self._clear_stale()
        return result

    def _clear_stale(self) -> None:
        from ..graph.schema import owners_of
        stale = [n for n in self.graph.nodes.values()
                 if n.get("status") == "stale" and self.code in owners_of(n["type"])]
        if stale:
            p = self.new_patch()
            for n in stale:
                p.update(n["id"], status="valid")
            self.gate.submit(p)

    def execute(self, task: Task) -> RunResult:  # 각 엔진이 구현
        raise NotImplementedError
