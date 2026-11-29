"""safety — E14 안전·규정 서비스 (같은 입력 -> 같은 출력, AI 없음).

  identify(graph)               위험 규칙표(data/safety/hazards.json)로 위험을 찾는다
  structural_checks(graph, fs)  위험별 구조 검사 (배터리 레일 퓨즈, 배터리 에너지)
  steps_for(graph, hazard, targets)  그 위험이 걸린 조립 단계(Step, E9)
  step_gate(graph, step_id)     단계 맨 앞에 붙일 경고와, 확인 전 잠금 여부 (E0·E9 가 부른다)
  confirm(graph, issue_id, by, role)  보호자·지도교사 확인을 기록하는 사용자 패치를 관문에 낸다
  summary(graph)                차단 / 확인 대기 / 확인됨 / 참고 요약 (화면·CLI 용)

관문 규칙 (register_rule): "safety.mains_voltage" — 정책 전압(policy.max_dc_v, 교류) 넘는 Rail 이 새로 생기는 패치를
거부한다 (원칙 8, 차단). stale 레일은 건너뛴다 (상류 엔진 패치가 하류 배선 때문에 반려되지 않도록, E5 규칙과 같은 방식).
"""
from __future__ import annotations

import json
from datetime import date
from functools import lru_cache
from pathlib import Path
from typing import Any

from ..engines.e13_verify import Gate, GateResult, register_rule
from ..graph.store import Patch, ProjectGraph
from . import domain

DATA = Path(__file__).resolve().parent.parent / "data" / "safety" / "hazards.json"
CONFIRM_ROLES = ("보호자", "지도교사", "guardian", "teacher", "supervisor")
KEY_PREFIX = "safety:"


@lru_cache(maxsize=None)
def table() -> dict[str, Any]:
    return json.loads(DATA.read_text(encoding="utf-8"))


def level_info(level: str) -> dict[str, Any]:
    return table()["levels"][level]


# ---------------------------------------------------------------- 읽기 도우미
def _pack_id(graph: ProjectGraph) -> str | None:
    asm = next((a for a in graph.by_type("Assumption") if a.get("key") == "domain_pack"), None)
    return asm.get("value") if asm else None


def _pack_hazards(graph: ProjectGraph) -> set[str]:
    pid = _pack_id(graph)
    if not pid:
        return set()
    try:
        return set(domain.load_pack(pid).get("hazards", []))
    except FileNotFoundError:
        return set()


def _equipment(graph: ProjectGraph) -> list[str]:
    eq = (graph.profile.get("answers") or {}).get("equipment") or []
    if isinstance(eq, str):
        eq = [eq]
    return [str(x).lower() for x in eq]


def _specs(part: dict[str, Any]) -> dict[str, Any]:
    return (part.get("snapshot") or {}).get("specs") or part.get("specs") or {}


def _chemistry(part: dict[str, Any]) -> str | None:
    return ((part.get("snapshot") or {}).get("tags") or {}).get("chemistry") or (part.get("tags") or {}).get("chemistry")


def _norm(text: str) -> str:
    """키워드 비교용: 소문자, '볼트' -> 'v' ('220볼트'·'220 볼트' 도 '220v'·'220 v' 키워드에 걸리게)."""
    return text.lower().replace("볼트", "v")


def _has_protection(prot: Any, needs: list[str]) -> bool:
    """레일 protection 에 보호 소자가 실제로 있는가. 값이 없는 칸(예: {"fuse_a": null})은 없는 것으로 본다."""
    def strip(x: Any) -> Any:
        if isinstance(x, dict):
            return {k: strip(v) for k, v in x.items() if v is not None and strip(v) not in ({}, [], "")}
        if isinstance(x, list):
            return [strip(v) for v in x if v is not None]
        return x
    s = strip(prot)
    if not s:
        return False
    text = json.dumps(s, ensure_ascii=False).lower()
    return any(k in text for k in needs)


def rail_over_policy(rail: dict[str, Any]) -> bool:
    pol = table()["policy"]
    v = rail.get("nominal_v")
    if rail.get("ac") or str(rail.get("kind", "")).lower() == "ac":
        return v is None or v > pol["max_ac_vrms"]
    return isinstance(v, (int, float)) and v > pol["max_dc_v"]


def _rail_current(rail: dict[str, Any]) -> float | None:
    for k in ("i_load", "i_max"):
        if isinstance(rail.get(k), (int, float)):
            return float(rail[k])
    return None


# ---------------------------------------------------------------- 위험 찾기
def identify(graph: ProjectGraph) -> list[dict[str, Any]]:
    """[{"hazard","level","severity","title","targets","why","confirm"}] — 규칙표 순서대로."""
    t = table()
    pack_h = _pack_hazards(graph)
    parts = sorted(graph.by_type("PartInstance"), key=lambda n: n["id"])
    blocks = sorted(graph.by_type("FunctionBlock"), key=lambda n: n["id"])
    rails = sorted(graph.by_type("Rail"), key=lambda n: n["id"])
    plans = sorted(graph.by_type("ProcessPlan"), key=lambda n: n["id"])
    brief = _norm(" ".join(b.get("text", "") for b in graph.by_type("Brief")))
    equipment = _equipment(graph)
    pack_id = _pack_id(graph)

    out: list[dict[str, Any]] = []
    for hid, h in t["hazards"].items():
        m = h.get("match", {})
        if pack_id and pack_id in m.get("not_packs", []):
            continue
        targets: set[str] = set()
        part_hits: set[str] = set()
        why: list[str] = []

        for n in parts + blocks:
            name = _norm(n.get("name") or "")
            hit = None
            if n.get("role") and n["role"] in m.get("roles", []):
                hit = f"{n['id']} 역할 {n['role']}"
            elif n["type"] == "PartInstance" and _chemistry(n) in m.get("chemistry", []):
                hit = f"{n['id']} {_chemistry(n)} 전지"
            else:
                kw = next((k for k in m.get("keywords", []) if k in name), None)
                if kw:
                    hit = f"{n['id']} 이름에 '{kw}'"
            if hit:
                targets.add(n["id"])
                if n["type"] == "PartInstance":
                    part_hits.add(n["id"])
                why.append(hit)

        kw = next((k for k in m.get("keywords", []) if k in brief), None)
        if kw:
            why.append(f"설명에 '{kw}'")
        eq = next((k for k in m.get("equipment", []) if any(k in e for e in equipment)), None)
        if eq:
            why.append(f"보유 장비에 '{eq}'")
        for pl in plans:
            if pl.get("process") in m.get("processes", []):
                targets.add(pl["id"])
                why.append(f"{pl['id']} 공정 {pl['process']}")
        if m.get("rail_over_policy"):
            for r in rails:
                if rail_over_policy(r):
                    targets.add(r["id"])
                    why.append(f"{r['id']} {r.get('nominal_v')} V{' 교류' if r.get('ac') else ''}")
        lim = m.get("current_over_a")
        if lim is not None:
            for r in rails:
                cur = _rail_current(r)
                if cur is not None and cur > lim:
                    targets.add(r["id"])
                    why.append(f"{r['id']} {cur:g} A")

        # 도메인 팩 기본 위험: 부품이 이미 골라졌는데 부품 근거가 필요한 위험이면, 부품 근거가 있을 때만
        if m.get("pack") and hid in pack_h:
            if h.get("pack_needs_part") and parts and not part_hits:
                pass
            else:
                why.insert(0, "분야(도메인 팩) 기본 위험")
        if not why:
            continue
        lv = level_info(h["level"])
        out.append({"hazard": hid, "level": h["level"], "severity": lv["severity"], "title": h["title"],
                    "targets": sorted(targets), "why": why, "confirm": lv["confirm"]})
    return out


def structural_checks(graph: ProjectGraph, findings: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """위험별 구조 검사. [{"hazard","check","severity","targets","message","fix_engine"?,"fix_reason"?}]"""
    t = table()
    pol = t["policy"]
    out: list[dict[str, Any]] = []
    by_h = {f["hazard"]: f for f in findings}
    for hid, f in by_h.items():
        for c in t["hazards"][hid].get("checks", []):
            if c["check"] == "rail_protection":
                batteries = [graph.nodes[x] for x in f["targets"]
                             if x in graph.nodes and graph.nodes[x]["type"] == "PartInstance"
                             and graph.nodes[x].get("role") == "power_source"]
                for b in batteries:
                    rails = [r for r in graph.by_type("Rail")
                             if str(r.get("source", "")).split("#")[0].split(".")[0] in (b["id"], b.get("block"))]
                    bad = [r["id"] for r in sorted(rails, key=lambda r: r["id"])
                       if not _has_protection(r.get("protection"), c["needs"])]
                    if bad:
                        out.append({"hazard": hid, "check": "rail_protection", "severity": "warning",
                                    "targets": [b["id"], *bad], "message": f"{b['id']}: {c['message']} ({', '.join(bad)})",
                                    "fix_engine": c.get("fix_engine"), "fix_reason": c.get("fix_reason")})
            elif c["check"] == "battery_energy":
                for x in f["targets"]:
                    n = graph.nodes.get(x)
                    if not n or n["type"] != "PartInstance":
                        continue
                    s = _specs(n)
                    if isinstance(s.get("v_nom"), (int, float)) and isinstance(s.get("capacity_mah"), (int, float)):
                        wh = s["v_nom"] * s["capacity_mah"] / 1000.0
                        if wh > pol["battery_wh_transport_note"]:
                            out.append({"hazard": hid, "check": "battery_energy", "severity": "info", "targets": [x],
                                        "message": f"{x}: {wh:.0f} Wh. {c['message']}"})
    return out


# ---------------------------------------------------------------- 단계 (E9 Step)
def steps_for(graph: ProjectGraph, hazard: str, targets: list[str]) -> list[str]:
    """그 위험이 걸린 단계: Step.hazards 에 위험 이름이 있거나, Step.refs 가 위험 대상 노드를 가리킨다."""
    tg = set(targets)
    out = []
    for s in graph.by_type("Step"):
        refs = s.get("refs") or []
        if isinstance(refs, str):
            refs = [refs]
        if hazard in (s.get("hazards") or []) or tg & set(refs):
            out.append(s["id"])
    return sorted(out)


def _safety_issues(graph: ProjectGraph) -> list[dict[str, Any]]:
    return sorted((n for n in graph.by_type("Issue") if str(n.get("key", "")).startswith(KEY_PREFIX)
                   and n.get("active", True)), key=lambda n: n["id"])


def step_gate(graph: ProjectGraph, step_id: str) -> dict[str, Any]:
    """단계 맨 앞에 붙일 경고(위험이 큰 순)와 잠금 여부. 차단 위험이 있거나 확인 대기면 locked."""
    step = graph.nodes.get(step_id) or {}
    order = {"block": 0, "danger": 1, "warning": 2, "regulation": 3, "caution": 4}
    banners, pending, blocked = [], [], []
    for n in _safety_issues(graph):
        if step_id not in (n.get("steps") or []) and n.get("hazard") not in (step.get("hazards") or []):
            continue
        banners.append({"issue": n["id"], "level": n.get("level"), "label": n.get("level_label"),
                        "title": n.get("title"), "warning": n.get("message"), "controls": n.get("controls", [])})
        if n["severity"] == "error":
            blocked.append(n["id"])
        elif n.get("confirm_required") and n.get("state") != "confirmed":
            pending.append(n["id"])
    banners.sort(key=lambda b: (order.get(b["level"], 9), b["issue"]))
    return {"step": step_id, "locked": bool(blocked or pending), "blocked": blocked, "pending": pending,
            "banners": banners}


# ---------------------------------------------------------------- 확인 절차
def confirm(graph: ProjectGraph, issue_id: str, by: str, role: str, note: str = "",
            on: str | None = None) -> GateResult:
    """보호자·지도교사가 위험 안내를 읽고 대비책을 확인했다는 기록. 사용자 패치라 E14 가 덮어쓰지 않는다(잠김)."""
    n = graph.nodes.get(issue_id)
    if not n or not str(n.get("key", "")).startswith(KEY_PREFIX):
        raise ValueError(f"{issue_id} 는 안전 확인 항목이 아님")
    if n["severity"] == "error":
        raise ValueError(f"{issue_id} 는 차단 항목이라 확인으로 풀 수 없습니다. 설계를 바꿔야 합니다: {n.get('fixes')}")
    if not n.get("confirm_required"):
        raise ValueError(f"{issue_id} 는 확인이 필요 없는 항목입니다")
    if role not in CONFIRM_ROLES:
        raise ValueError(f"확인은 {table()['policy']['supervisor']}가 합니다 (role: {', '.join(CONFIRM_ROLES[:2])})")
    if not by.strip():
        raise ValueError("확인한 사람 이름이 필요합니다")
    p = Patch(actor="user", base_rev=graph.rev, rationale=f"안전 확인 {issue_id}: {role} {by}")
    p.update(issue_id, state="confirmed", confirmed_by=by.strip(), confirmed_role=role,
             confirmed_on=on or date.today().isoformat(), confirm_note=note)
    return Gate(graph).submit(p)


def summary(graph: ProjectGraph) -> dict[str, Any]:
    out: dict[str, list[dict[str, Any]]] = {"blocked": [], "pending_confirm": [], "confirmed": [], "notes": []}
    for n in _safety_issues(graph):
        row = {"id": n["id"], "title": n.get("title"), "label": n.get("level_label"), "message": n.get("message"),
               "steps": n.get("steps", [])}
        if n["severity"] == "error":
            out["blocked"].append(row)
        elif n.get("confirm_required"):
            row["confirmed_by"] = n.get("confirmed_by")
            out["confirmed" if n.get("state") == "confirmed" else "pending_confirm"].append(row)
        else:
            out["notes"].append(row)
    return out


# ---------------------------------------------------------------- 관문 규칙 (차단)
def rule_mains_voltage(graph: ProjectGraph) -> list[dict[str, Any]]:
    h = table()["hazards"]["mains_voltage"]
    out = []
    for r in sorted(graph.by_type("Rail"), key=lambda r: r["id"]):
        if r.get("status") == "stale" or not rail_over_policy(r):
            continue
        out.append({"rule_id": "SAFE-mains_voltage", "severity": "error", "targets": [r["id"]],
                    "message": f"{r['id']} ({r.get('nominal_v')} V{' 교류' if r.get('ac') else ''}): {h['warning']}",
                    "fixes": h["controls"]})
    return out


register_rule("safety.mains_voltage", rule_mains_voltage)
