"""E2 시스템 구성 — 기능 블록으로 나누고, 빠지기 쉬운 블록(전원, 구동 회로 등)을 채운다.

AI가 맡는 부분 : 문장에만 있는 추가 블록 제안 (예: "카메라로 촬영")  [HWCOPILOT_USE_AI=1 일 때]
일반 코드     : 도메인 팩의 구성 패턴 선택, 완전성 규칙 검사(rules.completeness), 블록 연결

조사 보고서 반영:
  - 유도성 부하(릴레이·솔레노이드·펌프)에는 드라이버와 환류 다이오드 블록을 규칙으로 붙인다 (CMP-008).
  - 카메라 인식은 요구 프레임률로 연산 등급을 고른다 (data/compute_tiers.json, 제조사 측정값).
    YOLO(AGPL-3.0) 라이선스 주의를 블록 사양에 싣는다.

쓰는 노드: FunctionBlock, BlockLink     연결: FunctionBlock -satisfies-> Requirement
"""
from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path
from typing import Any

from ..ai_discard import record_discard
from ..services import domain
from ..llm import reasoning_note
from .base import Engine, RunResult, Task

MAX_RULE_PASSES = 10
DEFAULT_FPS = 1.0
_TIERS_FILE = Path(__file__).resolve().parent.parent / "data" / "compute_tiers.json"


@lru_cache(maxsize=1)
def compute_tiers() -> dict[str, Any]:
    return json.loads(_TIERS_FILE.read_text(encoding="utf-8"))


def pick_compute_tier(fps: float) -> dict[str, Any]:
    """요구 프레임률을 맞추는 가장 낮은 연산 등급 (보수적으로 측정 범위의 느린 쪽으로 판정)."""
    data = compute_tiers()
    if not fps > 0:
        raise ValueError(f"요구 프레임률은 0 보다 커야 함: {fps!r}")
    need_s = 1.0 / fps
    for t in data["tiers"]:
        if t["detect_s_per_frame"][1] <= need_s:
            return {"tier": t["id"], "tier_name": t["name"], "detect_s_per_frame": t["detect_s_per_frame"],
                    "required_fps": fps, "feasible": True, "recommend": t["recommend"],
                    "license_note": data["license_note"], "source": data["_source"], "data_grade": data["data_grade"]}
    top = data["tiers"][-1]
    return {"tier": top["id"], "tier_name": top["name"], "detect_s_per_frame": top["detect_s_per_frame"],
            "required_fps": fps, "feasible": False, "recommend": "요구 프레임률이 가장 높은 등급으로도 어렵습니다. 목표를 낮추세요.",
            "license_note": data["license_note"], "source": data["_source"], "data_grade": data["data_grade"]}


def completeness(blocks: list[dict[str, Any]], pack_id: str | None) -> list[dict[str, Any]]:
    """rules.completeness: 빠진 블록을 찾는다. 결과 = [{rule, block, why}] (순수 함수)."""
    roles = {b["role"] for b in blocks}
    missing: list[dict[str, Any]] = []
    for _ in range(MAX_RULE_PASSES):
        added = False
        for rule in domain.completeness_rules(pack_id):
            if rule["require_role"] in roles:
                continue
            if roles & set(rule.get("unless_any_role", [])):
                continue        # 예: USB 로 컴퓨터에 꽂아 쓰는 장치(마우스·키보드)는 배터리 규칙을 건너뛴다 (정확한 역할 이름만)
            if roles & set(rule["if_any_role"]):
                b = dict(rule["block"])
                missing.append({"rule": rule["id"], "block": b, "why": rule["why"]})
                roles.add(b["role"])
                added = True
        if not added:
            break
    return missing


def norm_role(role: Any) -> str:
    """AI 가 낸 role 을 snake_case 로: 소문자, 공백·하이픈 -> _, 그 밖의 문자 제거."""
    s = re.sub(r"[\s\-]+", "_", str(role).strip().lower())
    s = re.sub(r"[^a-z0-9_]", "", s)
    return re.sub(r"_+", "_", s).strip("_")


def block_links(roles: set[str]) -> list[dict[str, str]]:
    """공통 연결 규칙 중 양 끝 블록이 모두 있는 것."""
    return [r for r in domain.common()["link_rules"] if r["from_role"] in roles and r["to_role"] in roles]


_AI_SCHEMA = {   # reasoning 이 맨 앞: 블록을 고르기 전에 판단 근거부터 쓰게 한다 (600자, Decision 근거로만 저장)
    "type": "object",
    "properties": {"reasoning": {"type": "string"}, "blocks": {"type": "array", "items": {
        "type": "object",
        "properties": {"role": {"type": "string"}, "name": {"type": "string"}, "why": {"type": "string"}},
        "required": ["role", "name", "why"], "additionalProperties": False}}},
    "required": ["reasoning", "blocks"], "additionalProperties": False,
}
_AI_SYSTEM = ("너는 하드웨어 시스템 구성 보조다. 이미 있는 블록 목록과 사용자 설명을 보고, 설명에 분명히 "
              "필요하다고 적힌 기능 중 목록에 없는 것만 블록으로 제안한다. 전원·모터 드라이버 같은 보조 블록은 "
              "규칙 검사기가 채우므로 제안하지 않는다. role 은 영어 snake_case. "
              "reasoning 에는 먼저 설명의 기능을 어떻게 나눴는지 판단 근거를 600자 이내로 쓴다.")


def blocks_from_draft(draft: dict[str, Any], pattern: list[dict[str, Any]],
                      log: list | None = None) -> list[dict[str, Any]]:
    """E15 설계 초안의 블록을 기본으로 쓴다. 같은 역할의 분야 패턴 블록이 있으면 그 사양(개수 등)·satisfies 를
    물려받는다 (초안은 숫자 사양을 주지 않으므로). 문장 키워드 규칙 블록(카메라·유도성 부하)은 안전 규칙이라 그대로 남긴다.
    분야 패턴에만 있고 초안에 없는 블록은 쓰지 않는다 — 빠진 보조 블록은 완전성 규칙이 다시 채운다."""
    by_role = {b["role"]: b for b in pattern}
    out: list[dict[str, Any]] = []
    for d in draft.get("blocks", []):
        role = norm_role(d.get("role", ""))   # "Light Sensor" -> light_sensor
        if not re.fullmatch(r"[a-z][a-z0-9_]{1,40}", role):
            record_discard(log, "E2", d, "역할 이름 형식")
            continue
        if role in {x["role"] for x in out}:
            record_discard(log, "E2", d, "초안 안에서 같은 role 중복", kind="overridden")
            continue
        base = by_role.get(role, {})
        out.append({"role": role, "name": d.get("name") or base.get("name") or role,
                    "spec": dict(base.get("spec", {})), "satisfies": list(base.get("satisfies", [])),
                    "origin": "designer", "why": d.get("why", ""), "verified": "ai_estimate"})
    roles = {x["role"] for x in out}
    out += [b for b in pattern if b.get("origin") == "keyword_pattern" and b["role"] not in roles]
    return out


class ArchitectureEngine(Engine):
    code = "E2"
    name = "시스템 구성"
    view = "architecture"
    recomputes_all = True
    inputs = ("DesignDraft",)   # E15 설계 초안이 바뀌면 다시

    def execute(self, task: Task) -> RunResult:
        g = self.graph
        reqs = g.by_type("Requirement")
        if not g.by_type("Brief") or not any(a.get("key") == "domain_pack" for a in g.by_type("Assumption")):
            return RunResult(self.code, "skipped", "E1 이 아직 돌지 않았습니다. E1 을 먼저 실행하세요.")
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

        # 1-2) 분야와 무관하게 문장 키워드로 붙는 블록 (카메라 인식, 유도성 부하)
        for spec in domain.common().get("keyword_blocks", []):
            if spec["role"] in {x["role"] for x in planned}:
                continue
            if any(k.lower() in brief_text for k in spec.get("unless_keywords", [])):
                continue        # 예: "블루투스 무선 마우스" 는 컴퓨터 전원이 아니라 배터리를 쓴다
            if any(k.lower() in brief_text for k in spec["when_keywords"]):
                planned.append({"role": spec["role"], "name": spec["name"], "spec": dict(spec["spec"]),
                                "satisfies": [], "origin": "keyword_pattern", "verified": "rule"})

        # 1-3) E15 설계 초안이 있으면 그 블록을 기본으로 (이때는 아래 AI 블록 제안을 부르지 않는다)
        draft = next(iter(g.by_type("DesignDraft")), None)
        if draft and draft.get("blocks"):
            planned = blocks_from_draft(draft, planned, g.ai_log)

        # 2) (선택) AI 가 문장에서 추가 블록 제안 -> 추정 표시
        ai_used = bool(draft and draft.get("blocks"))
        ai_note = ""
        if self.llm.available() and not ai_used:
            prompt = f"설명: {brief_text}\n이미 있는 블록: {[b['role'] for b in planned]}"
            ai = self.tool("llm.blocks", self.llm.json, system=_AI_SYSTEM, prompt=prompt, schema=_AI_SCHEMA,
                           engine=self.code, log=g.ai_log)
            ai_note = reasoning_note(ai)
            for b in (ai or {}).get("blocks", []):
                b = {**b, "role": norm_role(b["role"])}   # "Light Sensor" -> light_sensor
                if not re.fullmatch(r"[a-z][a-z0-9_]{1,40}", b["role"]):  # 형식이 틀린 제안은 버린다
                    record_discard(g.ai_log, self.code, b, "role 형식이 snake_case 가 아님")
                    continue
                if b["role"] not in {x["role"] for x in planned}:
                    planned.append({"role": b["role"], "name": b["name"], "spec": {}, "satisfies": [],
                                    "origin": "ai_suggested", "why": b["why"], "verified": "ai_estimate"})
                    ai_used = True
                else:
                    record_discard(g.ai_log, self.code, b, "같은 role 블록이 이미 있음", kind="overridden")

        # 3) 완전성 규칙: 빠진 블록 자동 채움.
        # 전에 규칙으로 넣은 블록은 "있는 블록"으로 치지 않고 매번 다시 도출한다 — 그래야 그 사양(예: 인식 연산 등급)과
        # satisfies 연결이 바뀐 요구사항에 맞춰 다시 계산된다 (아니면 stale 표시만 지워지고 옛 값이 남는다).
        all_blocks = planned + [b for r, b in existing.items()
                                if r not in {x["role"] for x in planned} and b.get("origin") != "completeness_rule"]
        for m in self.tool("rules.completeness", completeness, all_blocks, pack_id):
            b = m["block"]
            planned.append({"role": b["role"], "name": b["name"], "spec": dict(b.get("spec", {})),
                            "satisfies": [], "origin": "completeness_rule", "added_by_rule": m["rule"],
                            "why": m["why"], "verified": "rule"})

        # 전원은 동작 시간을 만족시키는 블록
        for b in planned:
            if b["role"] == "power_source":
                b["satisfies"] = sorted(set(b["satisfies"]) | {"runtime", "flight_time"})
            if b["role"] == "vision_compute":
                fps_req = req_by_metric.get("inference_fps")
                try:
                    fps = float(fps_req["target"]) if fps_req else DEFAULT_FPS
                except (TypeError, ValueError):
                    fps = 0.0
                fps_ok = fps > 0   # 0·음수·숫자가 아닌 목표는 쓸 수 없어 기본값으로 판정
                b["spec"] = self.tool("compute.tier", pick_compute_tier, fps if fps_ok else DEFAULT_FPS)
                b["spec"]["fps_origin"] = "requirement" if fps_req and fps_ok else "default"
                b["satisfies"] = ["inference_fps"]
                if not b["spec"]["feasible"]:
                    b["verified"] = "calculated"

        p = self.new_patch("기능 블록 분해와 완전성 검사" + ai_note, ai=ai_used)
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
        # 사용자가 대화로 뺀 블록(excluded)은 남겨 두지만 연결하지 않는다
        excluded = {r for r, b in existing.items() if b.get("excluded")}
        gone_ids = {existing[r]["id"] for r in excluded}
        for link_node in g.by_type("BlockLink"):
            if link_node["src"] in gone_ids or link_node["dst"] in gone_ids:
                p.remove_node(link_node["id"])
        for j, link in enumerate(block_links(set(role_ref) - excluded)):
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
