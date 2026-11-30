"""카탈로그 밖 부품을 "AI 제안 · 미검증" PartInstance 로 살리기 (지시 1).

AI 부품 모양: PartInstance{catalog_id: None, origin: "ai_proposed", verified: "ai_estimate", key_specs, pins, why,
search_query, offer: None, mech: {}}. 수치는 key_specs 에만 둔다 (specs 에 두면 안전 판정이 조용히 쓴다).
실제 API 는 부르지 않는다 (HWCOPILOT_USE_AI=0 으로 돌리고, AI 경로는 가짜 모델).
"""
from typing import Any

from hwcopilot.engines.base import Task
from hwcopilot.engines.e0_orchestrator import Orchestrator
from hwcopilot.graph import ProjectGraph
from hwcopilot.llm import LLM

MOUSE_PINS = [{"name": "VCC", "function": "vcc"}, {"name": "GND", "function": "gnd"},
              {"name": "SDA", "function": "sda"}, {"name": "SCL", "function": "scl"},
              {"name": "MOT", "function": "interrupt"}]


def build(brief: str = "로봇카") -> tuple[ProjectGraph, Orchestrator]:
    g = ProjectGraph("t")
    o = Orchestrator(g, LLM(enabled=False))
    o.start(brief, {"today": "2026-11-29", "answers": {"equipment": ["fdm", "soldering", "multimeter"]}})
    return g, o


def add_ai_part(g: ProjectGraph, role: str = "motion_sensor", name: str = "PAW3395 광센서 모듈", *,
                pins: list[dict[str, str]] | None = None, key_specs: list[dict[str, Any]] | None = None,
                interfaces: list[Any] | None = None, n: int = 90) -> dict[str, Any]:
    """그래프에 AI 제안 부품 하나를 직접 넣는다 (E3 1-D 결과 모양). 반환: PartInstance."""
    bid, sid, pid = f"BLK-{n:03d}", f"SPC-{n:03d}", f"PRT-{n:03d}"
    g.nodes[bid] = {"id": bid, "type": "FunctionBlock", "role": role, "name": name, "verified": "ai_estimate"}
    g.nodes[sid] = {"id": sid, "type": "PartSpec", "block": bid, "role": role, "options": [], "unverified": True,
                    "ai_proposed": True, "reason": "카탈로그에 없음", "verified": "unverified"}
    inst = {"id": pid, "type": "PartInstance", "block": bid, "role": role, "qty": 1, "catalog_id": None,
            "origin": "ai_proposed", "verified": "ai_estimate", "name": name, "maker": None, "mpn": None,
            "key_specs": key_specs if key_specs is not None else [{"key": "i_typ", "value": 20, "unit": "mA"}],
            "interfaces": interfaces if interfaces is not None else [{"kind": "I2C"}],
            "pins": pins if pins is not None else [], "why": "마우스 움직임을 읽는 광학 센서",
            "search_query": "PAW3395 optical sensor module", "offer": None, "mech": {}}
    g.nodes[pid] = inst
    return inst


def open_issues(g: ProjectGraph, rule: str) -> list[dict[str, Any]]:
    return [i for i in g.by_type("Issue") if i["rule_id"] == rule and i.get("state", "open") == "open"]


# ── 1-A E4 ──────────────────────────────────────────────────────────────

def test_e4_ai_proposed_part_no_id_missing():
    from hwcopilot.engines.e4_catalog import CatalogEngine
    g, _ = build()
    inst = add_ai_part(g)
    res = CatalogEngine(g).run(Task("recheck"))
    assert res.status != "failed"
    assert not [i for i in open_issues(g, "E4-ID-MISSING") if inst["id"] in i["targets"]]
    ai = [i for i in open_issues(g, "E4-AI-PROPOSED") if inst["id"] in i["targets"]]
    assert ai and ai[0]["severity"] == "warning"


# ── 1-B1 E5 ─────────────────────────────────────────────────────────────

def test_wiring_skips_ai_part_without_pins():
    from hwcopilot.engines.e5_wiring import WiringEngine
    from hwcopilot.services import wiring
    assert wiring.board(None) is None
    g, _ = build()
    n_before = len(g.by_type("Net"))
    inst = add_ai_part(g, pins=[])
    res = WiringEngine(g).run(Task("recheck"))
    assert res.status == "ok", res.message
    assert [i for i in open_issues(g, "E5-AI-NO-PINS") if inst["id"] in i["targets"]]
    assert not [i for i in g.by_type("Issue") if i.get("state", "open") == "open" and i["severity"] == "error"
                and str(i["rule_id"]).startswith(("E5", "ERC"))]
    assert n_before and len(g.by_type("Net")) >= n_before
    assert not [i for i in wiring.erc(g) if i["severity"] == "error" and inst["id"] in i["targets"]]
