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
from datetime import date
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
    "E3": ("e3_parts", "Claude(완료)"),
    "E4": ("e4_catalog", "Claude(완료)"),
    "E5": ("e5_wiring", "Claude(완료)"),
    "E6": ("e6_cad", "본인"),
    "E7": ("e7_layout", "본인"),
    "E8": ("e8_manufacturing", "본인"),
    "E9": ("e9_assembly", "본인"),
    "E10": ("e10_firmware", "본인"),
    "E11": ("e11_analysis", "본인"),
    "E12": ("e12_docs", "본인"),
    "E14": ("e14_safety", "본인"),
    "E15": ("e15_designer", "Claude(완료)"),
}

# 사용 흐름 10단계 (설계서 '사용 흐름')
STAGES: list[tuple[str, str, list[str]]] = [
    ("describe", "1. 설명 입력", ["E1"]),
    ("requirements", "2. 요구사항 확정", ["E1"]),
    ("architecture", "3. 시스템 구성", ["E15", "E2"]),   # E15 설계자 초안 → E2 가 검사·보완
    ("parts", "4. 부품 선정", ["E3", "E4"]),
    ("wiring", "5. 배선", ["E5"]),
    ("custom_parts", "6. 전용 부품 설계", ["E6", "E7"]),
    ("manufacturing", "7. 제작 경로", ["E8"]),
    ("build", "8. 조립 지침과 시험 코드", ["E9", "E10"]),
    ("support", "9. 제작 중 지원", ["E9"]),
    ("research", "10. 연구 (불확도·연구일지)", ["E11", "E12"]),
]
ALWAYS_AFTER = ["E14"]  # 안전 엔진은 매 실행 끝에 돈다
OPTIONAL_ENGINES = {"E15"}  # AI 가 없으면 건너뛰는 엔진 (건너뛰어도 단계는 완료로 본다)

INTENTS = ("new_project", "answer", "change_requirement", "question", "report_issue")


def classify_intent(text: str, has_project: bool) -> str:
    """키워드 규칙 (AI 가 꺼져 있을 때의 대체 경로)."""
    t = text.strip().lower()
    if not has_project:
        return "new_project"
    # "타"·"연기" 하나만 보면 "타입", "마감 연기(미룸)" 에도 걸린다. 탄 냄새·연기 남처럼 고장 표현일 때만.
    if re.search(r"(안 ?돼|안 ?됨|고장|오류|에러|탔|타버|타는 ?냄새|연기가|연기 ?나|불꽃|error|broken|doesn.t work|재부팅)", t):
        return "report_issue"
    if re.search(r"(바꿔|바꾸|변경|늘려|줄여|올려|낮춰|연기해|미뤄|늦춰|당겨|change|increase|decrease)", t):
        return "change_requirement"
    # "모터를 더 센 것으로", "덜 비싼 걸로 해 줘" 처럼 비교 표현 + "(으)로" 는 바꾸자는 말 ("왜 더 센 걸로 했어?" 는 질문)
    if not re.search(r"(왜|why)", t) and re.search(r"(?:^|\s)(더|덜)\s+\S+\s*(것|거|걸|놈|모델|부품|제품)?\s*(으)?로", t):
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
        """열린 질문에 답하기. 답은 사용자 프로필(4계층)에 저장되고 E1 이 다시 돈다.

        답은 질문 형식(금액·날짜·숫자·예/아니요)에 맞게 바꿔 저장한다 ("15만원" -> 150000, "12월 20일" -> ISO 날짜).
        읽을 수 없으면 저장하지 않고 질문을 열어 둔 채 needs_review 를 돌려준다.
        """
        from .e1_requirements import parse_answer
        raw = value
        try:
            value = parse_answer(key, value, self._today())
        except ValueError as e:
            return [RunResult("E0", "needs_review", f"[{key}] 답 {raw!r} 을(를) 읽지 못했습니다: {e}. 질문은 열어 둡니다.")]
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
        if node_id not in self.graph.nodes:
            return [RunResult("E0", "needs_review", f"없는 노드: {node_id}")]
        p = Patch(actor="user", base_rev=self.graph.rev, rationale=f"사용자 변경 {node_id}: {fields}")
        p.update(node_id, **fields)
        node_type = self.graph.nodes[node_id]["type"]
        res = self.gate.submit(p)
        if not res.ok:
            return [RunResult("E0", "needs_review", res.errors_text(), issues=res.issues)]
        # 바뀐 노드의 소유 엔진도 다시 확인한다 (예: 사용자가 부품을 바꾸면 E3 가 나머지 조합을 다시 맞춤)
        for owner in owners_of(node_type):
            if owner in self.registry and owner != "E1":
                self.queue.append(Job(owner, Task("recheck"), f"{node_id} 변경"))
        self.enqueue_stale(f"{node_id} 변경")
        return self.run()

    def handle(self, text: str) -> dict[str, Any]:
        """자연어 메시지 하나를 처리한다. 의도와 실행 결과를 돌려준다."""
        intent = classify_intent(text, bool(self.graph.by_type("Brief")))
        if intent == "new_project":
            return {"intent": intent, "results": self.start(text)}
        if intent == "answer":
            q = self._question_for(text)
            if q:
                return {"intent": intent, "results": self.answer(q["key"], text)}
        # 질문·고장 보고·요구 변경의 해석은 E9(제작 중 지원)/AI 설명 몫. 지금은 기록만 한다.
        p = Patch(actor="E0", base_rev=self.graph.rev, rationale=f"사용자 메시지 ({intent})")
        p.add_node({"id": "$q", "type": "OpenQuestion", "key": f"user_{intent}", "text": text,
                    "state": "open", "asked_by": "user"})
        self.gate.submit(p)
        return {"intent": intent, "results": []}

    def _today(self) -> str:
        return self.graph.profile.get("today") or date.today().isoformat()

    def _question_for(self, text: str) -> dict[str, Any] | None:
        """자유 문장이 어느 열린 질문의 답인지 고른다 (AI 없이).

        형식이 정해진 질문(금액·날짜·숫자·예/아니요)은 문장이 그 형식으로 읽힐 때만 고른다.
        그런 질문이 없으면 형식이 자유로운 질문 — 단, 열린 질문이 그것 하나뿐일 때만 (여럿이면 어느 답인지 모르므로
        엉뚱한 질문(environment·skill)의 답으로 저장하지 않는다). 사용자가 남긴 메시지(user_*)는 답할 질문이 아니다.
        """
        from .e1_requirements import parse_answer, question_kind
        open_qs = [q for q in self.graph.by_type("OpenQuestion")
                   if q.get("state") == "open" and q.get("asked_by") != "user" and q.get("key")]
        for q in open_qs:
            if question_kind(q["key"]) == "text":
                continue
            try:
                parse_answer(q["key"], text, self._today(), strict=True)
                return q
            except ValueError:
                continue
        return open_qs[0] if len(open_qs) == 1 and question_kind(open_qs[0]["key"]) == "text" else None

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
        stale_owners: set[Any] = set()
        for n in self.graph.nodes.values():   # 한 번 훑으며 stale 노드의 실제 소유자와 소유 가능 엔진을 모은다
            if n.get("status") == "stale":
                stale_owners.add(n.get("owner"))
                stale_owners.update(e for e in owners_of(n["type"]) if e != "*")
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
        while n < max_jobs:
            if not self.queue:
                # 앞 엔진이 고친 결과로 뒤 엔진 노드가 새로 stale 이 되었으면 그 엔진만 이어서 돌린다
                if any(nd.get("status") == "stale" for nd in self.graph.nodes.values()):
                    self.enqueue_stale("앞 단계 변경 전파", include_e1=False)
                # 엔진이 읽는 입력(inputs)이 그 엔진의 마지막 실행 뒤에 바뀌었으면 다시 (예: E7 배치 → E5 전선 길이)
                self._enqueue_changed_inputs()
                pending = [(j.engine, j.task.kind + str(j.task.targets)) for j in self.queue]
                if not pending or all(k in done_this_round for k in pending):  # 이미 돌린 것뿐이면 멈춤 (무한 반복 방지)
                    self.queue.clear()
                    break
                continue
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
            self.graph.profile.setdefault("last_run_rev", {})[job.engine] = self.graph.rev
            # 다음 CLI 실행(새 Orchestrator)에서도 단계 상태를 보여 주도록 마지막 결과를 그래프에 남긴다
            self.graph.profile.setdefault("last_status", {})[job.engine] = r.status
            self._dispatch_change_requests()
        self.log.extend(results)
        return results

    def _enqueue_changed_inputs(self) -> None:
        last = self.graph.profile.get("last_run_rev", {})
        order = [e for _s, _l, es in STAGES for e in es] + ALWAYS_AFTER
        # 노드를 한 번만 훑어 (종류, 소유자)별 가장 최근 rev 를 모은다 (엔진마다 그래프 전체를 다시 훑지 않게)
        newest_by: dict[str, dict[Any, int]] = {}
        for n in self.graph.nodes.values():
            per = newest_by.setdefault(n["type"], {})
            o, r = n.get("owner"), n.get("rev_updated", 0)
            if r > per.get(o, -1):
                per[o] = r
        for code in dict.fromkeys(order):
            cls = self.registry.get(code)
            types = getattr(cls, "inputs", ()) if cls else ()
            if not types or code not in last:
                continue
            newest = max((r for t in types for o, r in newest_by.get(t, {}).items() if o != code), default=0)
            if newest > last[code]:
                self.queue.append(Job(code, Task("inputs_changed"), "입력 변경"))

    # ------------------------------------------------------------ 상태
    def status(self) -> dict[str, Any]:
        g = self.graph
        # 이번 실행 기록이 우선, 없으면 저장된 그래프의 마지막 결과 (CLI 는 명령마다 새 Orchestrator)
        last: dict[str, str] = dict(g.profile.get("last_status", {}))
        for r in self.log:
            last[r.engine] = r.status
        stages = []
        for sid, label, engines in STAGES:
            # 선택 엔진(AI 가 켜졌을 때만 도는 E15)이 건너뛰었거나 안 돌았으면 단계 상태에서 뺀다 (영원히 "대기" 로 보이지 않게)
            engines = [e for e in engines if not (e in OPTIONAL_ENGINES and last.get(e) in (None, "skipped"))]
            states = []
            for e in engines:
                if e in self.missing:
                    states.append("미구현")
                elif e in last:
                    states.append({"ok": "완료", "needs_review": "확인 필요", "skipped": "대기"}.get(last[e], "대기"))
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
            "bom": self.bom(),
            "safety": self._safety(),
            "checklist": self._checklist(),
        }

    def _checklist(self) -> list[dict[str, Any]] | None:
        try:
            from ..services import docs
        except ImportError:
            return None
        return docs.checklist(self.graph)

    def _safety(self) -> dict[str, Any] | None:
        try:
            from ..services import safety
        except ImportError:
            return None
        return safety.summary(self.graph)

    def bom(self) -> dict[str, Any]:
        """부품표 요약. 가격은 견적이 아니라 추정 범위. 제휴 링크가 있으면 고지 의무 표시."""
        rows, lo, hi, affiliate = [], 0, 0, False
        for p in sorted(self.graph.by_type("PartInstance"), key=lambda x: x["id"]):
            o = p.get("offer") or {}
            pr = o.get("price_krw", [0, 0])
            rows.append({"id": p["id"], "name": p["name"], "qty": p["qty"], "price_krw": [pr[0] * p["qty"], pr[1] * p["qty"]],
                         "domestic": o.get("domestic"), "lead_days": o.get("lead_days"), "verified": p.get("verified"),
                         "origin": p.get("origin")})
            lo += pr[0] * p["qty"]
            hi += pr[1] * p["qty"]
            affiliate |= bool(o.get("affiliate"))
        review = [s["block"] for s in self.graph.by_type("PartSpec") if s.get("unverified")]
        make = [s["block"] for s in self.graph.by_type("PartSpec") if s.get("make")]
        return {"rows": rows, "total_krw": [lo, hi], "needs_review": review, "make": make,
                "affiliate_disclosure": "이 목록에는 제휴 링크가 있어 구매 시 수수료를 받습니다." if affiliate else None}


ENGINE = None  # E0 는 다른 엔진처럼 큐에서 호출되지 않는다
