"""E11 한계·오차 분석 — 측정 불확도와 타당성 판정, 한계와 보완 실험 계획.

AI가 맡는 부분 : 설명문 [HWCOPILOT_USE_AI=1 일 때, 숫자는 만들지 않음]. 예상 질문은 규칙(데이터)으로 고른다.
일반 코드     : 불확도 전파(GUM: B형 a/√3, A형 s/√n, 합성 √Σu², 곱·나눗셈의 상대 불확도, U=k·u_c),
                판정 규칙, 반복 횟수 계산 (services/uncertainty.py, 계산기는 관문이 다시 계산해 확인).

판정 규칙
  - 요구사항 확인 가능성: 목표값에서의 확장 불확도 U ≤ 허용오차(Requirement.tolerance) 이면 "측정으로 판정 가능".
  - 조건 비교: |평균₁ − 평균₂| > k·√(u₁² + u₂²) 이면 "두 조건이 다르다", 아니면 "결론 내릴 수 없음" (약 95%).
    k 는 Welch–Satterthwaite 유효 자유도의 t 계수 (반복이 적으면 2 보다 큼, 반복이 많거나 B형뿐이면 2).
    u = √(u_A² + u_B²) (반복 흩어짐 + 도구·센서 정확도). 같은 도구의 계통 오차를 모두 넣는 보수적 판정.

입력: Requirement(metric, target, tolerance, unit), 정량 센서 PartInstance(카탈로그 ID 로 data/research/uncertainty.json
      의 센서 표를 찾음), Test.result({"quantity","unit","condition","values","calibrated"?}, E10·사용자).
쓰는 노드: UncertaintyBudget (key="unc:<양>:<요구사항|센서|tests>"), Limitation, MitigationPlan.
연결: UncertaintyBudget -verifies-> Requirement / 센서 PartInstance / Test (바뀌면 다시 분석).
출처: 계산 기록에 from(요구사항·센서·시험)/to(예산·한계·계획)를 적어, 센서 정확도가 추정이면 결과도 "추정"으로 (E13 G-010).
매번 전부 다시 계산한다 (recomputes_all). 더 이상 해당하지 않는 노드는 지운다.
"""
from __future__ import annotations

import json
from typing import Any

from ..ai_discard import record_discard
from ..services import uncertainty
from .base import Engine, RunResult, Task

OWN_TYPES = ("UncertaintyBudget", "Limitation", "MitigationPlan")
_AI_SYSTEM = ("너는 고등학생 연구의 측정 불확도 설명을 돕는다. 주어진 계산 결과를 바꾸거나 새 숫자를 만들지 말고, "
              "학생이 이해할 수 있게 한두 문장으로 무엇이 가장 큰 오차 원인인지와 판정의 뜻만 설명한다. "
              "결론이나 논문 문장은 쓰지 않는다.")


class AnalysisEngine(Engine):
    code = "E11"
    name = "한계·오차 분석"
    view = "research"
    recomputes_all = True
    inputs = ("Requirement", "PartInstance", "Test")   # 바뀌면 E0 가 다시 돌린다

    def execute(self, task: Task) -> RunResult:
        g = self.graph
        budgets = self.tool("calc.uncertainty", uncertainty.analyze, g)
        explain = self._ai_explain(budgets) if budgets and self.llm.available() else {}

        existing = {n["key"]: n for t in OWN_TYPES for n in g.by_type(t) if n.get("key")}
        p = self.new_patch("측정 불확도 분석과 보완 실험 계획 (GUM 전파, 판정 규칙)", ai=bool(explain))
        seen: set[str] = set()
        n_lim = n_mit = n_bad = 0

        for b in budgets:
            key = b["key"]
            seen.add(key)
            bref = self._ref(existing, key, "unc")
            deps = [x for x in [b.get("requirement"), b.get("sensor")] if x] + \
                sorted({tid for m in b["measured"] for tid in m["tests"]})
            node = {"type": "UncertaintyBudget", "key": key, "quantity": b["quantity"], "unit": b["unit"],
                    "nominal": b["nominal"], "method": b["method"], "components": b["components"],
                    "u_c": b["u_c"], "k": b["k"], "U": b["U"], "rel_U": b.get("rel_U"),
                    "requirement": b.get("requirement"), "sensor": b.get("sensor"), "inputs": b.get("inputs"),
                    "verdict": b["verdict"], "measured": b["measured"], "comparisons": b["comparisons"],
                    "questions": b["questions"], "flags": b["flags"], "explanation": explain.get(key),
                    "verified": "calculated"}
            self._upsert(p, existing.get(key), node, bref)
            for d in deps:
                if d in g.nodes and (existing.get(key, {}).get("id"), "verifies", d) not in g.edges:
                    p.add_edge(bref, "verifies", d)
            if b["verdict"].get("can_verify") is False:
                n_bad += 1

            to = [bref]
            for i, lim in enumerate(b["limitations"]):
                lk = f"lim:{key}:{lim['kind']}:{i}"
                seen.add(lk)
                ref = self._ref(existing, lk, "lim")
                self._upsert(p, existing.get(lk), {"type": "Limitation", "key": lk, "text": lim["text"],
                                                   "kind": lim["kind"], "severity": lim["severity"], "budget": bref,
                                                   "verified": "calculated"}, ref)
                to.append(ref)
                n_lim += 1
            for i, mit in enumerate(b["mitigations"]):
                mk = f"mit:{key}:{mit['kind']}:{i}"
                seen.add(mk)
                ref = self._ref(existing, mk, "mit")
                self._upsert(p, existing.get(mk), {"type": "MitigationPlan", "key": mk, "budget": bref,
                                                   "verified": "calculated", **mit}, ref)
                to.append(ref)
                n_mit += 1
            for c in b["calcs"]:
                p.calcs.append({**c, "from": [d for d in deps if d in g.nodes], "to": to})

        for key, n in sorted(existing.items()):
            if key not in seen:
                p.remove_node(n["id"])

        revs: list[int] = []
        if p.ops:
            res = self.propose(p)
            if not res.ok:
                return RunResult(self.code, "needs_review", "관문 반려:\n" + res.errors_text(), issues=res.issues)
            if res.rev:
                revs.append(res.rev)
        if not budgets:
            return RunResult(self.code, "ok", "분석할 측정량 없음 (요구사항 지표·정량 센서·시험 결과 없음)", revs)
        return RunResult(self.code, "ok", f"불확도 예산 {len(budgets)}개 (판정 불가 {n_bad}), 한계 {n_lim}, "
                                          f"보완 계획 {n_mit}", revs)

    # ------------------------------------------------------------ 도우미
    @staticmethod
    def _ref(existing: dict[str, dict[str, Any]], key: str, prefix: str) -> str:
        return existing[key]["id"] if key in existing else f"${prefix}_{key}"

    @staticmethod
    def _upsert(p, existing: dict[str, Any] | None, node: dict[str, Any], ref: str) -> None:
        if existing is None:
            p.add_node({"id": ref, **node})
            return
        locked = set(existing.get("locked_fields", []))
        changed = {k: v for k, v in node.items() if k != "type" and k not in locked and existing.get(k) != v}
        if changed:
            p.update(existing["id"], **changed)

    def _ai_explain(self, budgets: list[dict[str, Any]]) -> dict[str, str]:
        keys = [b["key"] for b in budgets]
        schema = {"type": "object", "additionalProperties": False, "required": ["explanations"],
                  "properties": {"explanations": {"type": "array", "items": {
                      "type": "object", "additionalProperties": False, "required": ["key", "text"],
                      "properties": {"key": {"type": "string", "enum": keys}, "text": {"type": "string"}}}}}}
        brief = [{k: b.get(k) for k in ("key", "quantity", "unit", "method", "components", "U", "verdict",
                                         "comparisons")} for b in budgets]
        ai = self.tool("llm.explain", self.llm.json, system=_AI_SYSTEM, prompt=json.dumps(brief, ensure_ascii=False),
                       schema=schema, engine=self.code, log=self.graph.ai_log)
        out = {}
        for e in (ai or {}).get("explanations", []):
            if e.get("key") in keys:
                out[e["key"]] = e["text"]
            else:
                record_discard(self.graph.ai_log, self.code, e, "없는 예산 key 의 설명")
        return out


ENGINE = AnalysisEngine
