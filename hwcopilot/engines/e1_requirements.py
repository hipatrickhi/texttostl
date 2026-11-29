"""E1 요구사항 — 아이디어를 수치가 있는 요구사항으로 바꾼다.

AI가 맡는 부분 : 질문 생성 보조, 문장에서 수치 추출(요구사항 초안)  [HWCOPILOT_USE_AI=1 일 때]
일반 코드     : 분야 판정, 수치 파싱, 스키마 검사(관문), 실현성 계산과 축소안

쓰는 노드: Requirement, Assumption, OpenQuestion
"""
from __future__ import annotations

import re
from datetime import date
from typing import Any

from ..services import calc, domain
from .base import Engine, RunResult, Task

MAX_QUESTIONS = 7

# ---------------------------------------------------------------- 수치 파싱 (일반 코드)
_NUM = r"(\d+(?:[.,]\d+)?)"


def _f(s: str) -> float:
    return float(s.replace(",", ""))


def parse_brief(text: str) -> dict[str, Any]:
    """설명 문장에서 숫자가 붙은 조건을 뽑는다. 못 뽑은 것은 질문으로 넘긴다."""
    t = text.lower()
    out: dict[str, Any] = {}

    m = re.search(r"(\d+(?:\.\d+)?)\s*만\s*원?", t)
    if m:
        out["budget_krw"] = int(_f(m.group(1)) * 10000)
    else:
        m = re.search(r"(\d[\d,]*)\s*(원|krw|won)", t)
        if m:
            out["budget_krw"] = int(_f(m.group(1)))

    m = re.search(r"(20\d\d)[-./](\d{1,2})[-./](\d{1,2})", t)
    if m:
        out["deadline"] = date(int(m.group(1)), int(m.group(2)), int(m.group(3))).isoformat()

    m = re.search(_NUM + r"\s*(m/s|km/h|㎞/h)", t)
    if m:
        v = _f(m.group(1))
        out["speed"] = round(v / 3.6, 3) if "km" in m.group(2) or "㎞" in m.group(2) else v

    m = re.search(_NUM + r"\s*(분|min)", t)
    if m:
        out["runtime"] = _f(m.group(1))
    else:
        m = re.search(_NUM + r"\s*(시간|hours?|h)\s*(동안|이상|연속|작동|동작|비행|주행)", t)
        if m:
            out["runtime"] = _f(m.group(1)) * 60

    m = re.search(r"(깊이|수심|depth)\s*" + _NUM + r"\s*m\b", t) or re.search(_NUM + r"\s*m\s*(깊이|수심|까지 잠수|잠수)", t)
    if m:
        nums = [g for g in m.groups() if g and re.fullmatch(r"\d+(?:[.,]\d+)?", g)]
        out["depth"] = _f(nums[0])

    m = re.search(r"(반경|reach)\s*" + _NUM + r"\s*(mm|cm)", t) or re.search(_NUM + r"\s*(mm|cm)\s*(반경|거리까지)", t)
    if m:
        nums = [g for g in m.groups() if g and re.fullmatch(r"\d+(?:[.,]\d+)?", g)]
        unit = "cm" if "cm" in m.group(0) else "mm"
        out["reach"] = _f(nums[0]) * (10 if unit == "cm" else 1)

    m = re.search(_NUM + r"\s*(kg|g)\b", t)
    if m:
        kg = _f(m.group(1)) / (1000 if m.group(2) == "g" else 1)
        key = "payload" if re.search(r"(들|집|옮기|payload|물체)", t) else "mass"
        out[key] = kg

    m = re.search(_NUM + r"\s*(도|°)\s*(경사|언덕|오르)", t)
    if m:
        out["incline"] = _f(m.group(1))

    m = re.search(_NUM + r"\s*(축|자유도|dof)", t)
    if m:
        out["dof"] = int(_f(m.group(1)))
    return out


# ---------------------------------------------------------------- AI 초안 (선택)
_AI_SCHEMA = {
    "type": "object",
    "properties": {
        "values": {
            "type": "object",
            "properties": {k: {"type": ["number", "null"]} for k in
                           ("budget_krw", "speed", "runtime", "depth", "reach", "mass", "payload", "incline", "dof",
                            "flight_time", "sample_rate")},
            "required": ["budget_krw", "speed", "runtime", "depth", "reach", "mass", "payload", "incline", "dof",
                         "flight_time", "sample_rate"],
            "additionalProperties": False,
        },
        "extra_requirements": {
            "type": "array",
            "items": {"type": "object", "properties": {
                "text": {"type": "string"}, "metric": {"type": "string"}, "target": {"type": ["number", "null"]},
                "unit": {"type": "string"}}, "required": ["text", "metric", "target", "unit"],
                "additionalProperties": False},
        },
    },
    "required": ["values", "extra_requirements"],
    "additionalProperties": False,
}
_AI_SYSTEM = ("너는 학생 하드웨어 프로젝트의 요구사항 추출기다. 사용자 문장에 명시된 수치만 values 에 넣고, "
              "문장에 없는 값은 null 로 둔다. 추측하지 않는다. extra_requirements 에는 문장에 분명히 있는 "
              "추가 조건만 넣는다. 단위: speed m/s, runtime·flight_time 분, depth m, reach mm, mass·payload kg, "
              "incline 도, budget_krw 원.")


class RequirementsEngine(Engine):
    code = "E1"
    name = "요구사항"
    view = "requirements"
    recomputes_all = True

    def execute(self, task: Task) -> RunResult:
        g = self.graph
        briefs = g.by_type("Brief")
        if not briefs:
            return RunResult(self.code, "skipped", "Brief 가 없습니다. E0 가 먼저 Brief 를 만들어야 합니다.")
        brief_text = " ".join(b["text"] for b in briefs)
        view = self.read_view()

        # 1) 분야 판정 (도메인 팩)
        found = self.tool("domain.lookup", domain.lookup, brief_text)
        pack = domain.load_pack(found["pack"]) if found["pack"] else None

        # 2) 수치 추출: 규칙 파서 + (선택) AI 초안. 사용자가 답한 값(profile)이 우선.
        parsed = self.tool("parse_brief", parse_brief, brief_text)
        origin: dict[str, str] = {k: "brief" for k in parsed}
        extra_ai: list[dict[str, Any]] = []
        if self.llm.available():
            ai = self.tool("llm.extract", self.llm.json, system=_AI_SYSTEM, prompt=brief_text,
                           schema=_AI_SCHEMA, engine=self.code, log=g.ai_log)
            if ai:
                for k, v in ai["values"].items():
                    if v is not None and k not in parsed:
                        parsed[k] = v
                        origin[k] = "ai_extracted"
                extra_ai = ai.get("extra_requirements", [])
        answers = dict(parsed)
        accepted_shrinks: set[str] = set()
        for k, v in view["profile"].get("answers", {}).items():
            if k.startswith("accept_shrink:"):
                if str(v).strip().lower() in ("true", "yes", "y", "네", "예", "응", "1"):
                    accepted_shrinks.add(k.split(":", 1)[1])
                continue
            answers[k] = v
            origin[k] = "user"
        if "runtime_min" in answers and "runtime" not in answers:
            answers["runtime"] = answers["runtime_min"]
            origin["runtime"] = origin.get("runtime_min", "user")

        p = self.new_patch("요구사항 초안 작성", ai=bool(extra_ai))
        existing_req = {r["metric"]: r for r in g.by_type("Requirement")}
        existing_q = {q.get("key"): q for q in g.by_type("OpenQuestion") if q.get("state", "open") == "open"}
        existing_asm = {a.get("key"): a for a in g.by_type("Assumption")}

        # 분야 기록 (범위 밖이면 미검증)
        dom_text = f"분야: {pack['name']}" if pack else "분야: 범위 밖 (검증된 도메인 팩 없음, 결과는 미검증)"
        self._upsert(p, existing_asm.get("domain_pack"),
                     {"type": "Assumption", "key": "domain_pack", "value": found["pack"], "text": dom_text,
                      "hits": found["hits"], "verified": "rule" if pack else "unverified"})

        # 3) 요구사항 표
        today = view["profile"].get("today") or date.today().isoformat()
        req_specs = list(pack["requirements"]) if pack else []
        for e in extra_ai:
            if e["metric"] not in {r["metric"] for r in req_specs}:
                req_specs.append({"metric": e["metric"], "text": e["text"], "unit": e["unit"], "default": e["target"],
                                  "tolerance": None, "priority": "should", "verify_by": "test", "_ai": True})
        new_questions: list[dict[str, Any]] = []
        for spec in req_specs:
            metric = spec["metric"]
            target = answers.get(metric, spec.get("default"))
            src = origin.get(metric, "ai_extracted" if spec.get("_ai") else "domain_default")
            ex = existing_req.get(metric)
            if ex and "target" in ex.get("locked_fields", []):  # 사용자가 직접 정한 목표
                target, src = ex["target"], "user"
            if target is None:
                new_questions.append({"key": metric, "text": f"'{spec['text']}' 목표값은 얼마인가요? ({spec['unit']})"})
                continue
            node = {"type": "Requirement", "text": spec["text"], "metric": metric, "target": target,
                    "tolerance": spec.get("tolerance"), "unit": spec["unit"], "priority": spec["priority"],
                    "verify_by": spec["verify_by"], "origin": src,
                    "verified": "rule" if src in ("user", "brief") else ("ai_estimate" if src == "ai_extracted" else "unverified")}
            # 실현성: 분야 한계를 넘으면 계산 근거와 함께 축소안
            if metric in accepted_shrinks and spec.get("limit_max") is not None and isinstance(target, (int, float)):
                c = self.tool("calc.shrink_target", calc.shrink_target, target, spec["limit_max"])
                p.calcs.append({"fn": "calc.shrink_target", "inputs": c["inputs"], "output": c["value"]})
                node["target"] = c["value"]
                node["feasible"] = True
                node["shrink"] = None
                node["shrunk_from"] = target
            elif spec.get("limit_max") is not None and isinstance(target, (int, float)) and target > spec["limit_max"]:
                c = self.tool("calc.shrink_target", calc.shrink_target, target, spec["limit_max"])
                p.calcs.append({"fn": "calc.shrink_target", "inputs": c["inputs"], "output": c["value"]})
                node["feasible"] = False
                node["shrink"] = {"target": c["value"], "reason": spec["limit_reason"], "formula": c["formula"]}
                new_questions.append({"key": f"accept_shrink:{metric}",
                                      "text": f"'{spec['text']}' 목표 {target}{spec['unit']} 는 어렵습니다. "
                                              f"{c['value']}{spec['unit']} 로 줄일까요? 이유: {spec['limit_reason']}"})
            else:
                node["feasible"] = True
                node["shrink"] = None
            self._upsert(p, existing_req.get(metric), node)

        # 예산·일정 요구사항 + 실현성
        if "budget_krw" in answers:
            node = {"type": "Requirement", "text": "총 예산", "metric": "budget", "target": answers["budget_krw"],
                    "tolerance": 0, "unit": "KRW", "priority": "must", "verify_by": "inspect",
                    "origin": origin.get("budget_krw", "user"), "verified": "rule", "feasible": True}
            if pack:
                c = self.tool("calc.budget_slack", calc.budget_slack, int(answers["budget_krw"]), pack["typical"]["min_cost_krw"])
                p.calcs.append({"fn": "calc.budget_slack", "inputs": c["inputs"], "output": c["value"]})
                node["slack_krw"] = c["value"]
                if c["value"] < 0:
                    node["feasible"] = False
                    node["shrink"] = {"target": pack["typical"]["min_cost_krw"], "formula": c["formula"],
                                      "reason": f"{pack['name']} 최소 구성 예상 비용은 약 {pack['typical']['min_cost_krw']:,}원입니다 (추정)."}
            self._upsert(p, existing_req.get("budget"), node)
        if "deadline" in answers:
            node = {"type": "Requirement", "text": "시제품 완성 마감일", "metric": "deadline", "target": answers["deadline"],
                    "tolerance": 0, "unit": "date", "priority": "must", "verify_by": "inspect",
                    "origin": origin.get("deadline", "user"), "verified": "rule", "feasible": True}
            if pack:
                t = pack["typical"]
                c = self.tool("calc.schedule_slack", calc.schedule_slack, today, answers["deadline"],
                              t["parts_lead_days"], t["build_days"])
                p.calcs.append({"fn": "calc.schedule_slack", "inputs": c["inputs"], "output": c["value"]})
                node["slack_days"] = c["value"]
                if c["value"] < 0:
                    node["feasible"] = False
                    node["shrink"] = {"target": None, "formula": c["formula"],
                                      "reason": f"부품 배송 약 {t['parts_lead_days']}일 + 제작·시험 약 {t['build_days']}일이 필요해 "
                                                f"{-c['value']}일 부족합니다. 기능을 줄이거나 국내 당일 배송 부품만 쓰세요."}
            self._upsert(p, existing_req.get("deadline"), node)

        # 4) 질문: 공통 질문 중 답이 없는 것 + 위에서 생긴 질문. 최대 7개.
        for q in domain.common()["questions"]:
            if q["key"] not in answers and q["key"] not in view["profile"].get("answers", {}):
                if q["key"] == "runtime_min" and "runtime" in answers:
                    continue
                new_questions.append({"key": q["key"], "text": q["text"]})
        asked = 0
        for q in new_questions:
            if asked >= MAX_QUESTIONS:
                break
            if q["key"] in existing_q:
                asked += 1
                continue
            p.add_node({"id": f"$q{asked}", "type": "OpenQuestion", "key": q["key"], "text": q["text"],
                        "state": "open", "asked_by": self.code})
            asked += 1

        if not p.ops:
            return RunResult(self.code, "ok", "바뀐 것 없음")
        res = self.propose(p)
        if not res.ok:
            return RunResult(self.code, "needs_review", "관문 반려:\n" + res.errors_text(), issues=res.issues)
        n_req = len(g.by_type("Requirement"))
        n_q = len([q for q in g.by_type("OpenQuestion") if q.get("state") == "open"])
        return RunResult(self.code, "ok", f"요구사항 {n_req}개, 열린 질문 {n_q}개", revs=[res.rev or 0])

    # 이미 있으면 바뀐 필드만 고치고(사용자가 잠근 값은 건드리지 않음), 없으면 추가
    def _upsert(self, p, existing: dict[str, Any] | None, node: dict[str, Any]) -> None:
        if existing is None:
            p.add_node(node)
            return
        locked = set(existing.get("locked_fields", []))
        if existing.get("status") == "locked":
            return
        changed = {k: v for k, v in node.items()
                   if k != "type" and k not in locked and existing.get(k) != v}
        if changed:
            p.update(existing["id"], **changed)


ENGINE = RequirementsEngine
