"""E14 안전·규정 — 위험 분류와 확인 절차 (설계서 원칙 8: 위험은 먼저, 크게).

AI가 맡는 부분 : 위험 요소 식별 보조 [HWCOPILOT_USE_AI=1 일 때]. 규칙표에 있는 위험 이름 중에서만 고르고,
                 AI 가 찾은 위험은 "확인 필요"까지만 올린다 (차단은 규칙만 한다). 규칙이 찾은 위험을 지우지 못한다.
일반 코드     : 위험 규칙표(data/safety/hazards.json) 판정, 구조 검사, 차단 규칙(관문), 확인 절차.

동작 (E0 가 매 실행 끝에 Task("check") 로 부른다, ALWAYS_AFTER):
  1. services.safety.identify 로 위험을 찾는다. 근거: 도메인 팩 hazards, 부품 역할·전지 화학·이름, 설명(Brief) 문장,
     보유 장비, 제작 공정(ProcessPlan), 레일 전압·전류(Rail, E5).
  2. 위험마다 Issue 노드 하나 (key="safety:<위험>"): 수준(차단/위험/경고/주의/규정 확인), 경고문, 대비책, 관련 단계,
     확인 필요 여부와 확인자("보호자 또는 지도교사").
       - 차단(error)   : 220 V·60 V 초과 회로. 관문 규칙 safety.mains_voltage 가 그런 레일을 새로 만드는 패치를 거부하고,
                         이미 있으면 E5 에 변경 요청.
       - 위험·경고·규정 확인(confirm): 해당 단계 맨 앞에 경고, 보호자·지도교사 확인 전까지 그 단계 잠금 (safety.step_gate).
       - 주의(warning) : 경고만.
  3. 구조 검사 (key="safety:<위험>:<검사>"): 리튬 배터리 레일의 퓨즈 -> 없으면 E5 에 변경 요청, 100 Wh 초과 배터리 안내.
  4. 더 이상 해당하지 않는 위험은 지우지 않고 active=False (확인 기록 보존).
  5. 조립 단계(Step, E9)에 위험이 걸려 있는데 Step.hazards 에 표시가 없으면 E9 에 변경 요청 (경고를 단계 맨 앞에).

확인 절차: services.safety.confirm(graph, "ISS-…", by="이름", role="지도교사"|"보호자") — 사용자 패치라 잠기고
E14 가 덮어쓰지 않는다. 차단 항목은 확인으로 풀 수 없다.

쓰는 노드: Issue (owner E14), ChangeRequest.
"""
from __future__ import annotations

import hashlib
import json
from typing import Any

from ..ai_discard import record_discard
from ..services import safety
from ..llm import reasoning_note
from .base import Engine, RunResult, Task

_AI_SYSTEM = ("너는 학생 하드웨어 프로젝트의 안전 검토 보조다. 주어진 설명과 부품 목록에서, 아직 찾지 못한 위험을 "
              "주어진 위험 이름 목록 안에서만 고른다. 확실하지 않으면 고르지 않는다. 숫자나 규정을 지어내지 않는다.")
# 같은 입력(설명·부품·남은 위험 목록)에 대한 AI 답은 같은 LLM 연결 안에서 다시 묻지 않는다. E14 는 매 실행 끝에 돌아
# 한 번의 사용자 요청에도 여러 번 실행되는데, 입력이 같으면 AI 호출(비용)만 늘고 결과는 같아야 한다.
_AI_CACHE_MAX = 64


class SafetyEngine(Engine):
    code = "E14"
    name = "안전·규정"
    view = "build"
    recomputes_all = True
    inputs = ("PartInstance", "FunctionBlock", "Rail", "ProcessPlan", "Step", "Brief", "Assumption")

    def execute(self, task: Task) -> RunResult:
        g = self.graph
        findings = self.tool("safety.identify", safety.identify, g)
        checks = self.tool("safety.checks", safety.structural_checks, g, findings)
        self._ai_note = ""
        ai_found = self._ai_assist(findings) if self.llm.available() else []
        findings = findings + ai_found

        existing = {n["key"]: n for n in g.by_type("Issue")
                    if n.get("owner") == "E14" and str(n.get("key", "")).startswith(safety.KEY_PREFIX)}
        p = self.new_patch("안전 위험 분류와 확인 절차 (위험 규칙표)" + self._ai_note, ai=bool(ai_found))
        seen: set[str] = set()
        crs: list[tuple[str, list[str], str]] = []
        tab = safety.table()

        for f in findings:
            h = tab["hazards"][f["hazard"]]
            lv = safety.level_info(f["level"])
            key = f"{safety.KEY_PREFIX}{f['hazard']}"
            seen.add(key)
            steps = safety.steps_for(g, f["hazard"], f["targets"])
            node: dict[str, Any] = {
                "type": "Issue", "key": key, "rule_id": f"SAFE-{f['hazard']}", "severity": f["severity"],
                "targets": f["targets"], "message": h["warning"], "fixes": h["controls"],
                "hazard": f["hazard"], "level": f["level"], "level_label": lv["label"], "title": h["title"],
                "controls": h["controls"], "stages": h.get("stages", []), "steps": steps, "why": f["why"],
                "confirm_required": f["confirm"], "confirm_by": tab["policy"]["supervisor"] if f["confirm"] else None,
                "regulation": h.get("regulation"), "verify_note": h.get("verify_note"),
                "origin": f.get("origin", "rule"), "active": True,
                "verified": "ai_estimate" if f.get("origin") == "ai_suggested" else "rule",
            }
            ex = existing.get(key)
            if ex is None:
                node["state"] = "pending" if f["confirm"] else "n/a"
            elif "state" not in ex.get("locked_fields", []):
                node["state"] = ex.get("state") if ex.get("state") == "confirmed" else ("pending" if f["confirm"] else "n/a")
            self._upsert(p, ex, node)

            if f["severity"] == "error" and h.get("fix_engine"):
                rails = [x for x in f["targets"] if x in g.nodes and g.nodes[x]["type"] == "Rail"]
                if rails:
                    crs.append((h["fix_engine"], rails, h["fix_reason"]))
            # 단계에 위험 표시가 빠졌으면 E9 에 (경고를 단계 맨 앞에 두도록)
            unmarked = [s for s in steps if f["hazard"] not in (g.nodes[s].get("hazards") or [])]
            if unmarked:
                crs.append(("E9", unmarked, f"단계 맨 앞에 '{h['title']}' 경고 필요: Step.hazards 에 "
                                            f"'{f['hazard']}' 를 넣어 주세요 (E14 확인 절차와 연결)"))

        for c in checks:
            key = f"{safety.KEY_PREFIX}{c['hazard']}:{c['check']}"
            seen.add(key)
            node = {"type": "Issue", "key": key, "rule_id": f"SAFE-{c['hazard']}-{c['check']}",
                    "severity": c["severity"], "targets": c["targets"], "message": c["message"],
                    "fixes": [c["fix_reason"]] if c.get("fix_reason") else [], "hazard": c["hazard"],
                    "level": "check", "level_label": "검사", "title": c["message"], "controls": [],
                    "steps": [], "confirm_required": False, "state": "n/a", "active": True, "origin": "rule",
                    "verified": "rule"}
            self._upsert(p, existing.get(key), node)
            if c.get("fix_engine"):
                crs.append((c["fix_engine"], c["targets"], c["fix_reason"]))

        for key, ex in sorted(existing.items()):
            if key not in seen and ex.get("active", True) and "active" not in ex.get("locked_fields", []):
                p.update(ex["id"], active=False)

        open_crs = {(cr["to"], tuple(cr["targets"]), cr["reason"]) for cr in g.by_type("ChangeRequest")
                    if cr.get("frm") == self.code and cr.get("state") not in ("done", "rejected")}
        for n, (to, targets, reason) in enumerate(crs):
            if (to, tuple(targets), reason) in open_crs:
                continue
            open_crs.add((to, tuple(targets), reason))
            p.add_node({"id": f"$cr{n}", "type": "ChangeRequest", "frm": self.code, "to": to,
                        "targets": targets, "reason": reason, "state": "open"})

        if p.ops:
            res = self.propose(p)
            if not res.ok:
                return RunResult(self.code, "needs_review", "관문 반려:\n" + res.errors_text(), issues=res.issues)
            revs = [res.rev] if res.rev else []
        else:
            revs = []

        s = safety.summary(g)
        msg = (f"위험 {len(findings)}건 — 차단 {len(s['blocked'])}, 확인 대기 {len(s['pending_confirm'])}, "
               f"확인됨 {len(s['confirmed'])}, 주의·참고 {len(s['notes'])}")
        if s["blocked"]:
            return RunResult(self.code, "needs_review", msg + " (차단 항목은 설계를 바꿔야 합니다)", revs)
        return RunResult(self.code, "ok", msg, revs)

    # ------------------------------------------------------------ 도우미
    def _upsert(self, p, existing: dict[str, Any] | None, node: dict[str, Any]) -> None:
        if existing is None:
            p.add_node({"id": f"$iss_{node['key']}", **node})
            return
        locked = set(existing.get("locked_fields", []))
        changed = {k: v for k, v in node.items() if k != "type" and k not in locked and existing.get(k) != v}
        if changed:
            p.update(existing["id"], **changed)

    def _ai_assist(self, findings: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """규칙이 놓친 위험 후보 (규칙표 이름 중에서만). 차단 수준은 올리지 않는다."""
        g = self.graph
        tab = safety.table()
        have = {f["hazard"] for f in findings}
        choices = sorted(h for h in tab["hazards"] if h not in have and tab["hazards"][h]["level"] != "block")
        if not choices:
            return []
        brief = " ".join(b.get("text", "") for b in g.by_type("Brief"))
        parts = [{"id": n["id"], "name": n.get("name"), "role": n.get("role")} for n in g.by_type("PartInstance")]
        # reasoning 이 맨 앞 (600자, Decision 근거로만 저장). 위험 판정은 여전히 규칙표 이름 안에서만
        schema = {"type": "object", "additionalProperties": False, "required": ["reasoning", "hazards"],
                  "properties": {"reasoning": {"type": "string"}, "hazards": {"type": "array", "items": {
                      "type": "object", "additionalProperties": False, "required": ["hazard", "reason"],
                      "properties": {"hazard": {"type": "string", "enum": choices}, "reason": {"type": "string"}}}}}}
        prompt = json.dumps({"설명": brief, "부품": parts,
                             "고를 수 있는 위험": {h: tab["hazards"][h]["title"] for h in choices}}, ensure_ascii=False)
        ck = hashlib.sha256(json.dumps([_AI_SYSTEM, prompt, schema], ensure_ascii=False, sort_keys=True)
                            .encode("utf-8")).hexdigest()
        cache = self.llm.__dict__.setdefault("_e14_hazard_cache", {})
        if ck in cache:
            ai = cache[ck]
            # API 를 다시 부르지 않았으므로 호출 수에는 넣지 않고, AI 상태 통계(entry_outcome)는 ok 로 센다
            record_discard(g.ai_log, self.code, {"cache_key": ck[:16]}, "같은 요청의 이전 AI 답을 다시 씀",
                           kind="cached")
        else:
            ai = self.tool("llm.hazards", self.llm.json, system=_AI_SYSTEM, prompt=prompt, schema=schema,
                           engine=self.code, log=g.ai_log)
            if ai is not None:   # 실패한 호출은 저장하지 않는다 (다음 실행에서 다시 시도)
                if len(cache) >= _AI_CACHE_MAX:
                    cache.pop(next(iter(cache)))
                cache[ck] = ai
        self._ai_note = reasoning_note(ai)
        out = []
        for x in (ai or {}).get("hazards", []):
            hid = x.get("hazard")
            if hid in choices and hid not in {o["hazard"] for o in out}:
                lv = tab["hazards"][hid]["level"]
                out.append({"hazard": hid, "level": lv, "severity": "confirm", "title": tab["hazards"][hid]["title"],
                            "targets": [], "why": [f"AI 제안: {x.get('reason', '')}"], "confirm": True,
                            "origin": "ai_suggested"})
            else:   # 후보 밖(차단 등급·이미 찾은 위험·없는 이름)이나 중복: 그대로 버리고 기록만 한다
                record_discard(g.ai_log, self.code, x, "후보 밖 위험" if hid not in choices else "중복 위험")
        return out


ENGINE = SafetyEngine
