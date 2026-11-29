"""E2 시스템 구성 — 기능 블록으로 나누고, 빠지기 쉬운 블록(전원, 구동 회로 등)을 채운다.

AI가 맡는 부분 : 문장에만 있는 추가 블록 제안 (예: "카메라로 촬영")  [HWCOPILOT_USE_AI=1 일 때]
일반 코드     : 도메인 팩의 구성 패턴 선택, 완전성 규칙 검사(rules.completeness), 블록 연결

쓰는 노드: FunctionBlock, BlockLink     연결: FunctionBlock -satisfies-> Requirement
"""
from __future__ import annotations

from typing import Any

from ..services import domain
from .base import Engine, RunResult, Task

MAX_RULE_PASSES = 10


def completeness(blocks: list[dict[str, Any]], pack_id: str | None) -> list[dict[str, Any]]:
    """rules.completeness: 빠진 블록을 찾는다. 결과 = [{rule, block, why}] (순수 함수)."""
    roles = {b["role"] for b in blocks}
    missing: list[dict[str, Any]] = []
    for _ in range(MAX_RULE_PASSES):
        added = False
        for rule in domain.completeness_rules(pack_id):
            if rule["require_role"] in roles:
                continue
            if roles & set(rule["if_any_role"]):
                b = dict(rule["block"])
                missing.append({"rule": rule["id"], "block": b, "why": rule["why"]})
                roles.add(b["role"])
                added = True
        if not added:
            break
    return missing


def block_links(roles: set[str]) -> list[dict[str, str]]:
    """공통 연결 규칙 중 양 끝 블록이 모두 있는 것."""
    return [r for r in domain.common()["link_rules"] if r["from_role"] in roles and r["to_role"] in roles]


_AI_SCHEMA = {
    "type": "object",
    "properties": {"blocks": {"type": "array", "items": {
        "type": "object",
        "properties": {"role": {"type": "string"}, "name": {"type": "string"}, "why": {"type": "string"}},
        "required": ["role", "name", "why"], "additionalProperties": False}}},
    "required": ["blocks"], "additionalProperties": False,
}
_AI_SYSTEM = ("너는 하드웨어 시스템 구성 보조다. 이미 있는 블록 목록과 사용자 설명을 보고, 설명에 분명히 "
              "필요하다고 적힌 기능 중 목록에 없는 것만 블록으로 제안한다. 전원·모터 드라이버 같은 보조 블록은 "
              "규칙 검사기가 채우므로 제안하지 않는다. role 은 영어 snake_case.")


class ArchitectureEngine(Engine):
    code = "E2"
    name = "시스템 구성"
    view = "architecture"
    recomputes_all = True

    def execute(self, task: Task) -> RunResult:
        g = self.graph
        reqs = g.by_type("Requirement")
        if not reqs:
            return RunResult(self.code, "skipped", "요구사항이 없습니다. E1 을 먼저 실행하세요.")
        dom = next((a for a in g.by_type("Assumption") if a.get("key") == "domain_pack"), None)
        pack_id = dom["value"] if dom else None
        pack = domain.load_pack(pack_id) if pack_id else None
        brief_text = " ".join(b["text"] for b in g.by_type("Brief")).lower()
        self.read_view()

        existing = {b["role"]: b for b in g.by_type("FunctionBlock")}
        req_by_metric = {r["metric"]: r for r in reqs}
        planned: list[dict[str, Any]] = []

        # 1) 도메인 팩의 구성 패턴
        for spec in (pack["blocks"] if pack else [{"role": "controller", "name": "제어 보드", "spec": {}}]):
            kws = spec.get("when_keywords")
            if kws and not any(k.lower() in brief_text for k in kws):
                continue
            s = dict(spec.get("spec", {}))
            if "qty_from_metric" in s:
                r = req_by_metric.get(s.pop("qty_from_metric"))
                s["qty"] = int(r["target"]) if r and isinstance(r["target"], (int, float)) else 1
            planned.append({"role": spec["role"], "name": spec["name"], "spec": s,
                            "satisfies": spec.get("satisfies", []), "origin": "domain_pattern",
                            "verified": "rule" if pack else "unverified"})

        # 2) (선택) AI 가 문장에서 추가 블록 제안 -> 추정 표시
        ai_used = False
        if self.llm.available():
            prompt = f"설명: {brief_text}\n이미 있는 블록: {[b['role'] for b in planned]}"
            ai = self.tool("llm.blocks", self.llm.json, system=_AI_SYSTEM, prompt=prompt, schema=_AI_SCHEMA,
                           engine=self.code, log=g.ai_log)
            for b in (ai or {}).get("blocks", []):
                if b["role"] not in {x["role"] for x in planned}:
                    planned.append({"role": b["role"], "name": b["name"], "spec": {}, "satisfies": [],
                                    "origin": "ai_suggested", "why": b["why"], "verified": "ai_estimate"})
                    ai_used = True

        # 3) 완전성 규칙: 빠진 블록 자동 채움
        all_blocks = planned + [b for r, b in existing.items() if r not in {x["role"] for x in planned}]
        for m in self.tool("rules.completeness", completeness, all_blocks, pack_id):
            b = m["block"]
            planned.append({"role": b["role"], "name": b["name"], "spec": dict(b.get("spec", {})),
                            "satisfies": [], "origin": "completeness_rule", "added_by_rule": m["rule"],
                            "why": m["why"], "verified": "rule"})

        # 전원은 동작 시간을 만족시키는 블록
        for b in planned:
            if b["role"] == "power_source":
                b["satisfies"] = sorted(set(b["satisfies"]) | {"runtime", "flight_time"})

        p = self.new_patch("기능 블록 분해와 완전성 검사", ai=ai_used)
        role_ref: dict[str, str] = {}
        for i, b in enumerate(planned):
            satisfies = b.pop("satisfies")
            if b["role"] in existing:
                cur = existing[b["role"]]
                role_ref[b["role"]] = cur["id"]
                if cur.get("status") != "locked":
                    changed = {k: v for k, v in b.items() if cur.get(k) != v and k not in cur.get("locked_fields", [])}
                    if changed:
                        p.update(cur["id"], **changed)
            else:
                ref = f"$b{i}"
                role_ref[b["role"]] = ref
                p.add_node({"id": ref, "type": "FunctionBlock", **b})
            for metric in satisfies:
                r = req_by_metric.get(metric)
                if r and (role_ref[b["role"]], "satisfies", r["id"]) not in g.edges:
                    p.add_edge(role_ref[b["role"]], "satisfies", r["id"])

        # 4) 블록 연결 (전원·신호)
        existing_links = {(l["src"], l["dst"], l["kind"]) for l in g.by_type("BlockLink")}
        for j, link in enumerate(block_links(set(role_ref))):
            src, dst = role_ref[link["from_role"]], role_ref[link["to_role"]]
            if (src, dst, link["kind"]) in existing_links:
                continue
            p.add_node({"id": f"$l{j}", "type": "BlockLink", "src": src, "dst": dst, "kind": link["kind"],
                        "verified": "rule"})

        if not p.ops:
            return RunResult(self.code, "ok", "바뀐 것 없음")
        res = self.propose(p)
        if not res.ok:
            return RunResult(self.code, "needs_review", "관문 반려:\n" + res.errors_text(), issues=res.issues)
        auto = [b for b in g.by_type("FunctionBlock") if b.get("origin") == "completeness_rule"]
        return RunResult(self.code, "ok",
                         f"기능 블록 {len(g.by_type('FunctionBlock'))}개 (규칙으로 자동 추가 {len(auto)}개), "
                         f"연결 {len(g.by_type('BlockLink'))}개", revs=[res.rev or 0])


ENGINE = ArchitectureEngine
