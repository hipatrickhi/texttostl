"""E0 오케스트레이터 — 사용자와 대화하는 유일한 에이전트.

AI가 맡는 부분 : 의도 분류, 결과 설명  [HWCOPILOT_USE_AI=1 일 때. 없으면 키워드 규칙]
일반 코드     : 상태 기계(10단계), 버전 관리(그래프 rev), 작업 큐, ChangeRequest 배분, stale 재계산

엔진 등록 규칙: hwcopilot/engines/<모듈>.py 에 ENGINE = <Engine 하위 클래스> 를 두면 자동으로 붙는다.
모듈이 없으면 그 단계는 "미구현"으로 표시하고 건너뛴다.
"""
from __future__ import annotations

import importlib
import re
from collections import deque
from dataclasses import dataclass, field
from typing import Any

from ..graph.schema import owners_of
from ..graph.store import Patch, ProjectGraph
from ..llm import LLM
from .base import Engine, RunResult, Task
from .e13_verify import Gate

# 엔진 코드 -> (모듈 이름, 담당)
ENGINE_MODULES: dict[str, tuple[str, str]] = {
    "E1": ("e1_requirements", "Claude(완료)"),
    "E2": ("e2_architecture", "Claude(완료)"),
    "E3": ("e3_parts", "팀원 A"),
    "E4": ("e4_catalog", "팀원 A"),
    "E5": ("e5_wiring", "팀원 B"),
    "E6": ("e6_cad", "본인"),
    "E7": ("e7_layout", "본인"),
    "E8": ("e8_manufacturing", "본인"),
    "E9": ("e9_assembly", "본인"),
    "E10": ("e10_firmware", "본인"),
    "E11": ("e11_analysis", "본인"),
    "E12": ("e12_docs", "본인"),
    "E14": ("e14_safety", "본인"),
}

# 사용 흐름 10단계 (설계서 '사용 흐름')
STAGES: list[tuple[str, str, list[str]]] = [
    ("describe", "1. 설명 입력", ["E1"]),
    ("requirements", "2. 요구사항 확정", ["E1"]),
    ("architecture", "3. 시스템 구성", ["E2"]),
    ("parts", "4. 부품 선정", ["E3", "E4"]),
    ("wiring", "5. 배선", ["E5"]),
    ("custom_parts", "6. 전용 부품 설계", ["E6", "E7"]),
    ("manufacturing", "7. 제작 경로", ["E8"]),
    ("build", "8. 조립 지침과 시험 코드", ["E9", "E10"]),
    ("support", "9. 제작 중 지원", ["E9"]),
    ("research", "10. 연구 (불확도·연구일지)", ["E11", "E12"]),
]
ALWAYS_AFTER = ["E14"]  # 안전 엔진은 매 실행 끝에 돈다

INTENTS = ("new_project", "answer", "change_requirement", "question", "report_issue")


def classify_intent(text: str, has_project: bool) -> str:
    """키워드 규칙 (AI 가 꺼져 있을 때의 대체 경로)."""
    t = text.strip().lower()
    if not has_project:
        return "new_project"
    if re.search(r"(안 ?돼|안 ?됨|고장|오류|에러|타|연기|불꽃|error|broken|doesn.t work|재부팅)", t):
        return "report_issue"
    if re.search(r"(바꿔|바꾸|변경|늘려|줄여|올려|낮춰|change|increase|decrease)", t):
        return "change_requirement"
    if t.endswith("?") or re.search(r"(왜|어떻게|뭐|무엇|how|why|what)", t):
        return "question"
    return "answer"


@dataclass
class Job:
    engine: str
    task: Task
    reason: str = ""


@dataclass
class Orchestrator:
    graph: ProjectGraph
    llm: LLM = field(default_factory=lambda: LLM(enabled=False))
    log: list[RunResult] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.gate = Gate(self.graph)
        self.queue: deque[Job] = deque()
        self.registry: dict[str, type[Engine]] = {}
        self.missing: dict[str, str] = {}
        for code, (mod, owner) in ENGINE_MODULES.items():
            try:
                m = importlib.import_module(f"hwcopilot.engines.{mod}")
                self.registry[code] = m.ENGINE
            except ModuleNotFoundError as e:
                if e.name and e.name.endswith(mod):
                    self.missing[code] = owner
                else:
                    raise

    # ------------------------------------------------------------ 사용자 입력
    def start(self, brief: str, profile: dict[str, Any] | None = None) -> list[RunResult]:
        """새 프로젝트: Brief 를 쓰고 처음부터 실행."""
        self.graph.profile.update(profile or {})
        self.graph.profile.setdefault("answers", {})
        p = Patch(actor="E0", base_rev=self.graph.rev, rationale="사용자 설명 입력")
        p.add_node({"id": "$brief", "type": "Brief", "text": brief, "verified": "rule"})
        res = self.gate.submit(p)
        assert res.ok, res.errors_text()
        self.enqueue_all("새 프로젝트")
        return self.run()

    def answer(self, key: str, value: Any) -> list[RunResult]:
        """열린 질문에 답하기. 답은 사용자 프로필(4계층)에 저장되고 E1 이 다시 돈다."""
        self.graph.profile.setdefault("answers", {})[key] = value
        q = next((q for q in self.graph.by_type("OpenQuestion")
                  if q.get("key") == key and q.get("state") == "open"), None)
        if q:
            p = Patch(actor="E0", base_rev=self.graph.rev, rationale=f"질문 {q['id']} 답변: {value}")
            p.update(q["id"], state="answered", answer=value)
            self.gate.submit(p)
        self.queue.append(Job("E1", Task("recheck"), f"답변 {key}"))
        results = self.run()
        self.enqueue_stale(f"답변 {key}", include_e1=False)
        return results + self.run()

    def change(self, node_id: str, **fields: Any) -> list[RunResult]:
        """사용자가 값을 직접 바꿈 -> 잠금(locked) 처리, 영향받는 뒤 단계만 다시 계산."""
        p = Patch(actor="user", base_rev=self.graph.rev, rationale=f"사용자 변경 {node_id}: {fields}")
        p.update(node_id, **fields)
        res = self.gate.submit(p)
        if not res.ok:
            return [RunResult("E0", "needs_review", res.errors_text(), issues=res.issues)]
        self.enqueue_stale(f"{node_id} 변경")
        return self.run()

    def handle(self, text: str) -> dict[str, Any]:
        """자연어 메시지 하나를 처리한다. 의도와 실행 결과를 돌려준다."""
        intent = classify_intent(text, bool(self.graph.by_type("Brief")))
        if intent == "new_project":
            return {"intent": intent, "results": self.start(text)}
        if intent == "answer":
            q = next((q for q in self.graph.by_type("OpenQuestion") if q.get("state") == "open"), None)
            if q:
                return {"intent": intent, "results": self.answer(q["key"], text)}
        # 질문·고장 보고·요구 변경의 해석은 E9(제작 중 지원)/AI 설명 몫. 지금은 기록만 한다.
        p = Patch(actor="E0", base_rev=self.graph.rev, rationale=f"사용자 메시지 ({intent})")
        p.add_node({"id": "$q", "type": "OpenQuestion", "key": f"user_{intent}", "text": text,
                    "state": "open", "asked_by": "user"})
        self.gate.submit(p)
        return {"intent": intent, "results": []}

    # ------------------------------------------------------------ 작업 큐
    def enqueue_all(self, reason: str) -> None:
        seen: set[str] = set()
        for _sid, _label, engines in STAGES:
            for e in engines:
                if e not in seen:
                    seen.add(e)
                    self.queue.append(Job(e, Task("draft"), reason))
        for e in ALWAYS_AFTER:
            self.queue.append(Job(e, Task("check"), reason))

    def enqueue_stale(self, reason: str, include_e1: bool = True) -> None:
        """stale 노드의 소유 엔진만, 단계 순서대로 다시 돌린다."""
        stale_owners = {n.get("owner") for n in self.graph.nodes.values() if n.get("status") == "stale"}
        stale_owners |= {e for n in self.graph.nodes.values() if n.get("status") == "stale"
                         for e in owners_of(n["type"]) if e != "*"}
        order = [e for _s, _l, es in STAGES for e in es]
        # 요구사항이 바뀌면 E1 도 다시 (실현성 재계산)
        targets = (["E1"] if include_e1 else []) + [e for e in dict.fromkeys(order) if e in stale_owners and e != "E1"]
        for e in targets:
            self.queue.append(Job(e, Task("recheck"), reason))
        for e in ALWAYS_AFTER:
            self.queue.append(Job(e, Task("check"), reason))

    def _dispatch_change_requests(self) -> None:
        for cr in self.graph.by_type("ChangeRequest"):
            if cr.get("state") == "open":
                self.queue.append(Job(cr["to"], Task("change_request", targets=cr["targets"],
                                                     constraints={"reason": cr["reason"], "cr": cr["id"]}),
                                      f"{cr['frm']} 의 변경 요청"))
                p = Patch(actor="E0", base_rev=self.graph.rev, rationale=f"{cr['id']} 작업 큐 등록")
                p.update(cr["id"], state="queued")
                self.gate.submit(p)

    def run(self, max_jobs: int = 100) -> list[RunResult]:
        results: list[RunResult] = []
        done_this_round: set[tuple[str, str]] = set()
        n = 0
        while self.queue and n < max_jobs:
            job = self.queue.popleft()
            key = (job.engine, job.task.kind + str(job.task.targets))
            if key in done_this_round:
                continue
            done_this_round.add(key)
            n += 1
            cls = self.registry.get(job.engine)
            if cls is None:
                owner = self.missing.get(job.engine, "?")
                results.append(RunResult(job.engine, "skipped", f"미구현 (담당: {owner})"))
                continue
            r = cls(self.graph, self.llm).run(job.task)
            results.append(r)
            self._dispatch_change_requests()
        self.log.extend(results)
        return results

    # ------------------------------------------------------------ 상태
    def status(self) -> dict[str, Any]:
        g = self.graph
        last: dict[str, RunResult] = {}
        for r in self.log:
            last[r.engine] = r
        stages = []
        for sid, label, engines in STAGES:
            states = []
            for e in engines:
                if e in self.missing:
                    states.append("미구현")
                elif e in last:
                    states.append({"ok": "완료", "needs_review": "확인 필요", "skipped": "대기"}[last[e].status])
                else:
                    states.append("대기")
            stages.append({"stage": sid, "label": label, "engines": engines, "states": states})
        return {
            "rev": g.rev,
            "stages": stages,
            "open_questions": [{"id": q["id"], "key": q.get("key"), "text": q["text"]}
                               for q in g.by_type("OpenQuestion") if q.get("state") == "open"],
            "stale": sorted(nid for nid, n in g.nodes.items() if n.get("status") == "stale"),
            "infeasible": [{"id": r["id"], "text": r["text"], "shrink": r.get("shrink")}
                           for r in g.by_type("Requirement") if r.get("feasible") is False],
        }


ENGINE = None  # E0 는 다른 엔진처럼 큐에서 호출되지 않는다
