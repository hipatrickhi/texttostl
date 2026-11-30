"""E15 설계자 — Claude 한 번이 요구사항·구성·부품·핵심 연결을 한 문맥에서 함께 생각해 설계 초안(DesignDraft)을 쓴다.

AI가 맡는 부분 : 전체 초안. 도구(services/design_tools.py)로 카탈로그·사이징·전원/호환·완전성을 직접 확인하며 쓴다.
일반 코드     : 입력 해시(같으면 다시 부르지 않음), 형식 검사, 저장. 초안은 "제안"이다 —
               E2 는 초안 블록을 기본으로 쓰되 완전성 규칙으로 빠진 것을 채우고, E3 는 초안 부품이 호환성 검사를
               통과할 때만 유지한다 (아니면 다른 부품을 고르고 이유를 남긴다).

AI 가 꺼져 있거나, 도구 호출을 모르는 모델(가짜 LLM 등)이거나, 실패·시간 초과면 "skipped" — 결과는 E15 가 없을 때와 같다.

쓰는 노드: DesignDraft
"""
from __future__ import annotations

import hashlib
import json
import re
from typing import Any

from ..services import catalog, design_tools
from .base import Engine, RunResult, Task

DEADLINE_S = 90.0     # 설계자 단계 시간 상한 (Vercel 함수 300초 안에 전체 생성이 끝나야 함)
MAX_TURNS = 8
ROLE_RE = re.compile(r"[a-z][a-z0-9_]{1,40}")

_NULLABLE_STR = {"anyOf": [{"type": "string"}, {"type": "null"}]}


def _proposal_schema() -> dict[str, Any]:
    """카탈로그 밖 부품 제안 칸 = E3 _PROPOSE_SCHEMA 의 제안 한 줄에서 block·why 를 뺀 것 (한곳에서 관리).
    block 은 부품 항목의 block_role, 이유는 부품 항목의 why 를 쓴다."""
    from .e3_parts import _PROPOSE_SCHEMA
    item = _PROPOSE_SCHEMA["properties"]["proposals"]["items"]
    props = {k: v for k, v in item["properties"].items() if k not in ("block", "why")}
    return {"anyOf": [{"type": "null"}, {"type": "object", "additionalProperties": False,
                                          "required": [k for k in item["required"] if k in props],
                                          "properties": props}]}


_PROPOSAL = _proposal_schema()


def _obj(props: dict[str, Any]) -> dict[str, Any]:
    return {"type": "object", "additionalProperties": False, "required": list(props), "properties": props}


S = {"type": "string"}
DRAFT_SCHEMA = _obj({
    "reasoning": S,
    "functions": {"type": "array", "items": _obj({"id": S, "name": S, "requirement": S})},
    "blocks": {"type": "array", "items": _obj({"role": S, "name": S, "why": S})},
    "parts": {"type": "array", "items": _obj({"block_role": S, "catalog_id": _NULLABLE_STR, "proposal": _PROPOSAL,
                                              "why": S, "alternatives_rejected": {"type": "array", "items": S}})},
    "key_connections": {"type": "array", "items": _obj({"from_role": S, "to_role": S, "kind": S, "why": S})},
    "open_risks": {"type": "array", "items": S},
})

_SYSTEM = (
    "너는 학생 하드웨어 프로젝트의 수석 설계자다. 설명과 요구사항을 보고 기능 → 블록(역할) → 부품 → 핵심 연결을 "
    "한 번에 설계한다. 도구로 카탈로그를 찾아보고, 사이징 계산기와 전원·호환성 검사로 조합을 확인한 뒤 고른다. "
    "카탈로그에 맞는 부품이 있으면 catalog_id 를 쓰고, 없으면 catalog_id 는 null 로 두고 proposal 에 실제로 살 수 있는 "
    "구체적인 부품(이름·제조사·부품 번호·핵심 수치(숫자와 단위)·인터페이스·검색어)을 적고, 핀은 모듈의 실제 핀 표기와 "
    "기능까지 채운다 (정해진 기능 어휘에 맞는 것이 없거나 모르면 other). 수치를 지어내지 않는다 — 도구 결과나 널리 알려진 사양만 쓴다. "
    "role 은 영어 snake_case (예: controller, drive_motor, motor_driver, power_source, power_regulation, servo, "
    "sensor_distance). 고른 이유와 버린 대안을 짧게 적고, 확인하지 못한 위험은 open_risks 에 남긴다. "
    "reasoning 은 600자 이내."
)


def input_hash(g: Any) -> str:
    """설계자 입력(설명·요구사항·답변·분야 팩)의 해시. 같으면 다시 부르지 않는다."""
    reqs = sorted((r["metric"], json.dumps(r.get("target"), ensure_ascii=False, default=str), r.get("unit") or "",
                   r.get("priority") or "") for r in g.by_type("Requirement"))
    pack = next((a.get("value") for a in g.by_type("Assumption") if a.get("key") == "domain_pack"), None)
    data = {"brief": [b["text"] for b in g.by_type("Brief")], "reqs": reqs, "pack": pack,
            "answers": g.profile.get("answers", {})}
    return hashlib.sha256(json.dumps(data, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")).hexdigest()


def clean_draft(raw: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """형식 검사. 고칠 수 없는 항목은 빼고 이유를 돌려준다 (숫자 판정은 E2·E3 가 한다)."""
    dropped: list[str] = []
    blocks, seen = [], set()
    for b in raw.get("blocks") or []:
        role = str(b.get("role", "")).strip().lower().replace("-", "_").replace(" ", "_")
        if not ROLE_RE.fullmatch(role) or role in seen:
            dropped.append(f"블록 role 형식·중복: {b.get('role')!r}")
            continue
        seen.add(role)
        blocks.append({"role": role, "name": str(b.get("name") or role), "why": str(b.get("why") or "")})
    parts = []
    for x in raw.get("parts") or []:
        role = str(x.get("block_role", "")).strip().lower()
        if role not in seen:
            dropped.append(f"블록에 없는 역할의 부품: {role!r}")
            continue
        cid = x.get("catalog_id")
        if cid and not catalog.get(cid):
            dropped.append(f"카탈로그에 없는 부품 ID: {cid}")
            cid = None
        if not cid and not x.get("proposal"):
            continue
        parts.append({"block_role": role, "catalog_id": cid, "proposal": None if cid else x.get("proposal"),
                      "why": str(x.get("why") or ""), "alternatives_rejected": list(x.get("alternatives_rejected") or [])})
    draft = {"functions": list(raw.get("functions") or []), "blocks": blocks, "parts": parts,
             "key_connections": [c for c in raw.get("key_connections") or []
                                 if c.get("from_role") in seen and c.get("to_role") in seen],
             "open_risks": [str(r) for r in raw.get("open_risks") or []],
             "reasoning": str(raw.get("reasoning") or "")[:600]}
    return draft, dropped


class DesignerEngine(Engine):
    code = "E15"
    name = "설계자 (AI 설계 초안)"
    view = "design"

    def execute(self, task: Task) -> RunResult:
        g = self.graph
        if not (self.llm.available() and callable(getattr(self.llm, "run_tools", None))):
            return RunResult(self.code, "skipped", "AI 꺼짐 또는 도구 호출 미지원 — 규칙 경로")
        if not g.by_type("Brief") or not g.by_type("Requirement"):
            return RunResult(self.code, "skipped", "E1 이 아직 돌지 않았습니다.")
        h = input_hash(g)
        old = next(iter(g.by_type("DesignDraft")), None)
        if old and old.get("input_hash") == h:
            return RunResult(self.code, "ok", "입력이 같아 설계 초안을 다시 만들지 않음")

        view = self.read_view()
        pack = next((a.get("value") for a in g.by_type("Assumption") if a.get("key") == "domain_pack"), None)
        prompt = json.dumps({
            "설명": [b["text"] for b in g.by_type("Brief")],
            "요구사항": [{k: r.get(k) for k in ("metric", "text", "target", "unit", "priority")}
                      for r in g.by_type("Requirement")],
            "사용자 답변": g.profile.get("answers", {}),
            "분야 팩": pack,
            "뷰 요약": view.get("summary"),
        }, ensure_ascii=False, default=str)
        deadline = float(task.constraints.get("deadline_s", DEADLINE_S))
        raw = self.tool("llm.designer", self.llm.run_tools, system=_SYSTEM, prompt=prompt, tools=design_tools.TOOLS,
                        handlers=design_tools.HANDLERS, final_schema=DRAFT_SCHEMA, engine=self.code, log=g.ai_log,
                        max_turns=MAX_TURNS, deadline_s=deadline, effort="high")
        # AI 가 켜져 있는데 실패했으면 "ok"(단계는 규칙 경로로 완료). 실패 호출은 run_tools 가 ai_log 에 남겨
        # 화면의 "AI 호출이 실패해 규칙으로 대신한 단계" 안내에 나온다. "skipped" 는 AI 꺼짐에만 쓴다 (단계 표시에서 숨김).
        if not raw:
            return RunResult(self.code, "ok", "설계자 AI 실패·시간 초과 — 규칙 경로로 계속 (기록은 AI 사용 내역)")
        draft, dropped = clean_draft(raw)
        if not draft["blocks"]:
            return RunResult(self.code, "ok", "설계 초안에 쓸 수 있는 블록이 없음 — 규칙 경로로 계속")
        node = {"type": "DesignDraft", **draft, "dropped": dropped, "input_hash": h, "verified": "ai_estimate",
                "origin": "designer"}
        p = self.new_patch("설계자 초안: " + (draft["reasoning"][:200] or "AI 설계 초안"), ai=True)
        if old:
            p.update(old["id"], **{k: v for k, v in node.items() if k != "type"})
        else:
            p.add_node({"id": "$draft", **node})
        res = self.propose(p)
        if not res.ok:
            return RunResult(self.code, "needs_review", "설계 초안 저장 거부: " + res.errors_text())
        return RunResult(self.code, "ok", f"설계 초안: 블록 {len(draft['blocks'])}개, 부품 {len(draft['parts'])}개"
                         + (f", 형식 문제로 뺀 항목 {len(dropped)}개" if dropped else ""), revs=[res.rev] if res.rev else [])


ENGINE = DesignerEngine
