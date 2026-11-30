"""카탈로그 밖 부품을 "AI 제안 · 미검증" PartInstance 로 살리기 (지시 1).

AI 부품 모양: PartInstance{catalog_id: None, origin: "ai_proposed", verified: "ai_estimate", key_specs, pins, why,
search_query, offer: None, mech: {}}. 수치는 key_specs 에만 둔다 (specs 에 두면 안전 판정이 조용히 쓴다).
실제 API 는 부르지 않는다 (HWCOPILOT_USE_AI=0 으로 돌리고, AI 경로는 가짜 모델).
"""
import json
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


# ── 1-C 하류 엔진 ────────────────────────────────────────────────────────

def _make_ai(g: ProjectGraph, role: str) -> dict[str, Any]:
    """카탈로그 부품 하나를 AI 제안 부품으로 바꾼다 (외형·판매처·사본 없음)."""
    inst = next(p for p in g.by_type("PartInstance") if p["role"] == role)
    for k in ("snapshot", "tier", "data_grade", "kind"):
        inst.pop(k, None)
    inst.update(catalog_id=None, origin="ai_proposed", verified="ai_estimate", offer=None, mech={},
                key_specs=[], pins=[], why="AI 가 고른 차체", search_query="robot car chassis kit")
    return inst


def test_ai_chassis_without_envelope_still_gets_plate():
    from hwcopilot.engines.e6_cad import CadEngine
    g, _ = build()
    _make_ai(g, "chassis")
    res = CadEngine(g).run(Task("recheck"))
    assert res.status != "failed", res.message
    assert "구매 부품" not in (res.message or "")
    assert any(c.get("template") == "base_plate" or "base_plate" in str(c.get("key", "")) for c in g.by_type("CustomPart"))


def test_e8_ai_part_buy_plan_label():
    from hwcopilot.engines.e8_manufacturing import ManufacturingEngine
    plan = ManufacturingEngine._buy_plan({"id": "PRT-090", "qty": 2, "origin": "ai_proposed", "offer": None})
    assert plan["why"].startswith("AI 제안 · 판매처 미정") and plan["cost_est"] is None
    assert plan["verified"] == "ai_estimate"
    g, o = build()
    inst = add_ai_part(g)
    assert next(r for r in o.bom()["rows"] if r["id"] == inst["id"])["origin"] == "ai_proposed"


def test_e9_string_interfaces_no_crash():
    from hwcopilot.engines.e9_assembly import AssemblyEngine
    t = AssemblyEngine._test_for(AssemblyEngine.__new__(AssemblyEngine), {"interfaces": ["I2C"]}, "motion_sensor")
    assert t["name"] and t["expect"]
    assert AssemblyEngine._i2c_addr({"interfaces": ["I2C", {"kind": "I2C", "address": 0x29}]}) is not None


# ── 1-G 화면 ────────────────────────────────────────────────────────────

def test_adapter_ai_part_badge_fields():
    from hwcopilot.site.adapter import to_design
    g, _ = build()
    inst = add_ai_part(g, key_specs=[{"key": "i_typ", "value": 20, "unit": "mA"}, {"key": "dpi", "value": 26000, "unit": ""}])
    d = to_design(g, "PID1", "로봇카")
    p = next(x for x in d["parts"] if x["id"] == inst["id"])
    assert p["aiProposed"] is True and p["why"] == inst["why"]
    assert p["query"] == "PAW3395 optical sensor module"
    assert p["spec"].startswith("AI 제안 · 미검증") and "i_typ 20 mA" in p["spec"] and "dpi 26000" in p["spec"]
    assert p["category"] == "센서"
    # 카탈로그 부품에는 배지가 없다
    assert not any(x.get("aiProposed") for x in d["parts"] if x["id"] != inst["id"])
    # 블록 쪽 '직접 골라 주세요' 항목과 겹치지 않는다
    assert not any(x["id"] == inst["block"] for x in d["parts"])


def test_adapter_unlisted_block_when_no_ai_part():
    from hwcopilot.site.adapter import to_design
    g, _ = build()
    inst = add_ai_part(g)
    del g.nodes[inst["id"]]                 # AI 가 꺼져 있으면 PartInstance 가 없다
    d = to_design(g, "PID1", "로봇카")
    p = next(x for x in d["parts"] if x["id"] == inst["block"])
    assert p["unlisted"] is True and "직접 골라 주세요" in p["spec"]


# ── 1-F 공백 대기열 ──────────────────────────────────────────────────────

def test_knowledge_gap_counted_once_per_project(tmp_path):
    from hwcopilot.services import gaps
    path = tmp_path / "knowledge_gaps.json"
    g, _ = build()
    add_ai_part(g)
    assert gaps.record(g, "PID-A", path) == 1
    assert gaps.record(g, "PID-A", path) == 0          # 같은 프로젝트 재실행 → 늘지 않음
    gaps.record(g, "PID-B", path)
    items = list(gaps.load(path)["items"].values())
    assert len(items) == 1
    it = items[0]
    assert it["count"] == 2 and it["role"] == "motion_sensor" and it["text"] == "PAW3395 광센서 모듈"
    assert it["project_type"] and "PID-A" not in json_text(path)  # 프로젝트 ID 는 해시로만


def json_text(path) -> str:
    return path.read_text(encoding="utf-8")


def test_knowledge_gap_recorded_only_after_successful_save(tmp_path, monkeypatch):
    import pytest

    from hwcopilot.web import service, store
    monkeypatch.setenv("HWCOPILOT_DATA_DIR", str(tmp_path / "webdata"))
    monkeypatch.setenv("HWCOPILOT_USE_AI", "0")
    pid = service.create("로봇카")["id"]
    gap_file = store.data_dir() / "knowledge_gaps.json"
    with pytest.raises(RuntimeError):
        with service.Session(pid) as s:
            add_ai_part(s.g)
            raise RuntimeError("중간 실패")
    assert not gap_file.exists()                        # 예외로 빠져나가면 기록하지 않음
    with service.Session(pid) as s:
        add_ai_part(s.g)
    with service.Session(pid):                          # 같은 프로젝트를 다시 열고 저장
        pass
    items = list(json.loads(gap_file.read_text(encoding="utf-8"))["items"].values())
    assert [i["count"] for i in items] == [1]


def test_knowledge_gap_failure_does_not_raise(tmp_path, monkeypatch):
    from hwcopilot.services import gaps
    g, _ = build()
    add_ai_part(g)
    monkeypatch.setattr(gaps, "load", lambda *a, **k: (_ for _ in ()).throw(OSError("디스크 오류")))
    assert gaps.record(g, "PID-A", tmp_path / "x.json") == 0
