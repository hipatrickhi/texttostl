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


# ── 1-D E3 AI 제안 경로 ──────────────────────────────────────────────────

class FakeLLM:
    """응답을 호출 순서가 아니라 스키마(무엇을 묻는가)로 고른다 — E3 의 절충 설명(explanations)과
    부품 제안(proposals)이 섞이지 않게. 실제 API 는 부르지 않는다."""

    def __init__(self, proposals: list[dict[str, Any]] | None = None, on: bool = True,
                 blocks: list[dict[str, str]] | None = None):
        self.proposals = proposals or []
        self.blocks = blocks or []
        self.on = on
        self.calls: list[dict[str, Any]] = []

    def available(self):
        return self.on

    def json(self, *, system, prompt, schema, engine, log=None, **kw):
        key = next(iter(schema.get("properties", {})), "")
        self.calls.append({"engine": engine, "key": key, "prompt": prompt})
        if log is not None:
            log.append({"engine": engine, "prompt": prompt, "response": "{}"})
        if key == "proposals":
            return {"proposals": self.proposals}
        if key == "explanations":
            return {"explanations": []}
        if key == "blocks" and engine == "E2":
            return {"blocks": self.blocks}
        return None

    def n(self, key: str) -> int:
        return sum(1 for c in self.calls if c["key"] == key)


def _prop(block: str, name: str, **kw) -> dict[str, Any]:
    base = {"block": block, "name": name, "maker": None, "mpn": None, "interfaces": ["I2C"],
            "key_specs": [{"key": "i_typ", "value": 20, "unit": "mA"}], "pins": MOUSE_PINS[:2],
            "why": f"{name} 이 이 기능을 맡는다", "search_query": f"{name} module"}
    base.update(kw)
    return base


MOUSE_PROPOSALS = [
    _prop("motion_sensor", "PAW3395 광센서 모듈",
          key_specs=[{"key": "i_typ", "value": 20, "unit": "mA"}, {"key": "dpi", "value": 26000, "unit": ""}],
          pins=MOUSE_PINS),
    _prop("button_input", "Omron D2FC-F-7N 마이크로 스위치", interfaces=[],
          pins=[{"name": "COM", "function": "gnd"}, {"name": "NO", "function": "digital_out"}]),
    _prop("controller", "아무 보드"),                    # 제어 보드는 제안 대상이 아니다 → 버림
]


def _add_block(g: ProjectGraph, role: str, name: str, n: int) -> str:
    bid = f"BLK-{n:03d}"
    g.nodes[bid] = {"id": bid, "type": "FunctionBlock", "role": role, "name": name, "verified": "ai_estimate"}
    return bid


def _mouse_graph() -> ProjectGraph:
    g, _ = build()
    _add_block(g, "motion_sensor", "움직임 감지", 80)
    _add_block(g, "button_input", "클릭 버튼", 81)
    return g


def _run_e3(g: ProjectGraph, llm) -> Any:
    from hwcopilot.engines.e3_parts import PartsEngine
    return PartsEngine(g, llm).run(Task("again"))


def _inst(g: ProjectGraph, bid: str) -> dict[str, Any] | None:
    return next((p for p in g.by_type("PartInstance") if p.get("block") == bid), None)


def test_e3_ai_proposal_fake_llm():
    g = _mouse_graph()
    fake = FakeLLM(MOUSE_PROPOSALS)
    res = _run_e3(g, fake)
    assert res.status in ("ok", "needs_review"), res.message
    assert fake.n("proposals") == 1 and fake.n("explanations") == 1     # 빠진 블록 전부를 한 번에 묻는다
    sent = json.loads(next(c["prompt"] for c in fake.calls if c["key"] == "proposals"))
    assert {b["block"] for b in sent["blocks"]} == {"motion_sensor", "button_input"}   # 제어 보드는 묻지 않음
    sensor, button = _inst(g, "BLK-080"), _inst(g, "BLK-081")
    for p in (sensor, button):
        assert p and p["origin"] == "ai_proposed" and p["catalog_id"] is None and p["verified"] == "ai_estimate"
        assert p["search_query"] and p["why"] and "specs" not in p and p["offer"] is None
    assert {"key": "i_typ", "value": 20, "unit": "mA"} in sensor["key_specs"]
    assert not any(s["key"] == "dpi" for s in sensor["key_specs"])       # 단위 없는 수치는 버린다
    assert sensor["interfaces"] == [{"kind": "I2C"}] and sensor["pins"] == MOUSE_PINS
    spec = next(s for s in g.by_type("PartSpec") if s["block"] == "BLK-080")
    assert spec["unverified"] is True and spec["ai_proposed"] is True
    assert "AI 제안 2개" in res.message
    assert [e for e in g.ai_log if e.get("kind") == "discarded" and "controller" in e["item"]]
    assert _inst(g, "BLK-001") and _inst(g, "BLK-001")["catalog_id"]     # 제어 보드는 카탈로그 그대로


def test_e3_ai_off_unchanged():
    g = _mouse_graph()
    fake = FakeLLM(MOUSE_PROPOSALS, on=False)
    _run_e3(g, fake)
    assert not fake.calls
    assert _inst(g, "BLK-080") is None and _inst(g, "BLK-081") is None
    spec = next(s for s in g.by_type("PartSpec") if s["block"] == "BLK-080")
    assert spec["unverified"] is True and not spec.get("ai_proposed")


def test_e3_rerun_no_second_call():
    g = _mouse_graph()
    fake = FakeLLM(MOUSE_PROPOSALS)
    _run_e3(g, fake)
    before = dict(_inst(g, "BLK-080"))
    fake.proposals = [_prop("motion_sensor", "다른 센서")]
    _run_e3(g, fake)
    assert fake.n("proposals") == 1                                     # 이미 AI 제안이 있으면 다시 묻지 않음
    assert _inst(g, "BLK-080")["name"] == before["name"]
    # AI 를 끈 뒤 다시 돌려도 이미 받은 제안은 남는다
    _run_e3(g, FakeLLM(on=False))
    assert _inst(g, "BLK-080")["origin"] == "ai_proposed"


def test_e3_catalog_replaces_ai_unsets_fields():
    g, _ = build()
    drv = _make_ai(g, "motor_driver")                  # 카탈로그에 후보가 있는 역할을 AI 제안으로 바꿔 둔다
    _run_e3(g, FakeLLM(on=False))
    p = g.nodes[drv["id"]]
    assert p["catalog_id"] and p.get("snapshot") and p.get("tier")
    for k in ("origin", "key_specs", "pins", "why", "search_query"):
        assert k not in p, k


def test_e3_ai_replaces_catalog_unsets_fields():
    g = _mouse_graph()
    from hwcopilot.services import catalog
    real = catalog.get("cat:mcu/rpi_pico")
    old = {"type": "PartInstance", "block": "BLK-080", "role": "motion_sensor", "qty": 1,
           "catalog_id": real["id"], "name": "옛 부품", "kind": "canonical", "snapshot": {"x": 1}, "tier": "budget",
           "data_grade": "estimate", "verified": "ai_estimate", "offer": None, "mech": {}}
    g.nodes["PRT-080"] = {"id": "PRT-080", **old}
    _run_e3(g, FakeLLM(MOUSE_PROPOSALS))
    p = g.nodes["PRT-080"]
    assert p["origin"] == "ai_proposed" and p["catalog_id"] is None
    for k in ("snapshot", "tier", "data_grade", "kind"):
        assert k not in p, k


def test_e3_locked_ai_part_kept():
    g, _ = build()
    drv = _make_ai(g, "motor_driver")
    drv["locked_fields"] = ["catalog_id"]
    _run_e3(g, FakeLLM(on=False))
    assert g.nodes[drv["id"]]["origin"] == "ai_proposed" and g.nodes[drv["id"]]["catalog_id"] is None


# ── 1-B2 AI 핀으로 배선 ──────────────────────────────────────────────────

def test_ai_pins_mapped_with_print_check_note():
    from hwcopilot.engines.e5_wiring import WiringEngine
    from hwcopilot.services import wiring
    g, _ = build()
    pins = MOUSE_PINS + [{"name": "MOSI", "function": "other"}, {"name": "LED", "function": "other"}]
    inst = add_ai_part(g, pins=pins)
    pp = wiring.pins_for(inst)
    assert {"pin": "VCC", "rail": "logic"} in pp["power"] and {"pin": "GND", "rail": "gnd"} in pp["power"]
    assert pp["signals"] == [{"pin": "MOT", "need": "int"}] and pp["bus"]["i2c"] == ["SDA", "SCL"]
    res = WiringEngine(g).run(Task("recheck"))
    assert res.status == "ok", res.message
    nets = [n for n in g.by_type("Net") if any(wiring.base_id(m) == inst["id"] for m in n["members"])]
    names = {n["name"] for n in nets}
    assert {"GND", "I2C0_SDA", "I2C0_SCL"} <= names and len(nets) >= 5        # 전원·접지·I2C 2개·인터럽트
    for n in nets:
        assert n["note"] == "실물의 인쇄 표기를 확인하세요" and n["estimate"] is True
    other = [n for n in g.by_type("Net") if not any(wiring.base_id(m) == inst["id"] for m in n["members"])]
    assert other and not any(n.get("estimate") for n in other)
    unknown = [i for i in open_issues(g, "E5-AI-PIN-UNKNOWN") if inst["id"] in i["targets"]]
    assert unknown and "MOSI (SPI 미지원)" in unknown[0]["message"] and "LED (모르는 기능" in unknown[0]["message"]
    assert not [i for i in g.by_type("Issue") if i.get("state", "open") == "open" and i["severity"] == "error"
                and str(i["rule_id"]).startswith(("E5", "ERC"))]


def test_ai_pins_unpaired_bus_is_unmapped():
    from hwcopilot.services import wiring
    inst = {"origin": "ai_proposed", "catalog_id": None, "pins": [{"name": "TX", "function": "uart_tx"},
                                                                  {"name": "SDA", "function": "sda"}]}
    pp = wiring.pins_for(inst)
    assert pp["bus"] == {} and {u["pin"] for u in pp["unmapped"]} == {"TX", "SDA"}
    assert wiring.pins_for({"origin": "ai_proposed", "catalog_id": None, "pins": []}) is None


# ── 1-E 추정 전원 예산 ───────────────────────────────────────────────────

def _spec_of(g: ProjectGraph, role: str) -> dict[str, Any]:
    return next(s for s in g.by_type("PartSpec") if s["role"] == role)


def test_power_budget_marked_estimate():
    from hwcopilot.engines.e5_wiring import WiringEngine
    g = _mouse_graph()
    base = dict(_spec_of(g, "power_regulation"))
    _run_e3(g, FakeLLM(MOUSE_PROPOSALS))
    reg = _spec_of(g, "power_regulation")
    assert base["verified"] != "ai_estimate"
    assert reg["verified"] == "ai_estimate"                         # G-010: 추정 입력으로 계산됨
    assert reg["derived"]["ai_logic_a"] == 0.04                     # 20 mA × 2
    assert reg["derived"]["logic_rail_a"] > base["derived"]["logic_rail_a"]
    assert _spec_of(g, "power_source")["verified"] == "ai_estimate"
    WiringEngine(g).run(Task("recheck"))
    rails = [r for r in g.by_type("Rail") if any(l.get("estimate") for l in r.get("loads", []))]
    assert rails and all(r["verified"] == "ai_estimate" for r in rails)
    ai_load = next(l for r in rails for l in r["loads"] if l["part"] == _inst(g, "BLK-080")["id"])
    assert ai_load["i_a"] == 0.02                                    # 기본값 0.02 가 아니라 key_specs 의 20 mA
    assert all(r["verified"] == "rule" for r in g.by_type("Rail") if r not in rails)


def test_ai_part_without_current_warns():
    g = _mouse_graph()
    props = [_prop("motion_sensor", "전류 모르는 센서", key_specs=[{"key": "dpi", "value": 800, "unit": "cpi"}]),
             _prop("button_input", "스위치", key_specs=[{"key": "i_max", "value": 1, "unit": "A"}])]
    _run_e3(g, FakeLLM(props))
    compat_issues = [i for s in g.by_type("PartSpec") for i in s.get("compat") or []]
    assert any(i["rule"] == "CMP-AI-CURRENT" and "전류 모르는 센서" in i["message"] for i in compat_issues)
    assert _spec_of(g, "power_regulation")["derived"]["ai_logic_a"] == 1.0   # 아는 것만 더함


def test_ai_power_part_no_margins_and_off_unchanged():
    from hwcopilot.services import compat, sizing
    assert sizing.ai_current_a({"key_specs": [{"key": "i_typ", "value": 300, "unit": "uA"}]}) == 0.0003
    assert sizing.ai_current_a({"key_specs": [{"key": "i_typ", "value": 3, "unit": "V"}]}) is None
    assert compat.ai_checks({}, [], {}) is None                     # AI 부품 없으면 그대로
    res = compat.ai_checks({}, [{"role": "power_source", "name": "AI 배터리"}], {})
    assert res["margins"] == {} and any(i["rule"] == "CMP-AI-POWER" for i in res["issues"])


# ── 1-H 끝까지: "USB 마우스" ─────────────────────────────────────────────

MOUSE_BLOCKS = [{"role": "motion_sensor", "name": "움직임 감지 광센서", "why": "마우스 이동을 읽는다"},
                {"role": "button_input", "name": "클릭 버튼", "why": "왼쪽·오른쪽 클릭"}]


def _mouse_run(llm) -> tuple[ProjectGraph, Orchestrator, list[Any]]:
    g = ProjectGraph("mouse")
    o = Orchestrator(g, llm)
    res = o.start("USB 마우스", {"today": "2026-11-29", "answers": {"equipment": ["fdm", "soldering", "multimeter"]}})
    return g, o, res


def test_usb_mouse_end_to_end_fake_llm(tmp_path):
    from hwcopilot.services import compat, gaps
    from hwcopilot.site.adapter import to_design
    fake = FakeLLM(MOUSE_PROPOSALS, blocks=MOUSE_BLOCKS)
    g, o, res = _mouse_run(fake)
    ran = {r.engine for r in res}
    assert {"E3", "E4", "E5", "E6", "E7", "E8", "E9", "E10", "E11", "E12", "E14"} <= ran
    assert not [r for r in res if r.status == "failed"], [(r.engine, r.message) for r in res if r.status == "failed"]
    # (1) 센서·스위치가 AI 제안 부품, search_query 있음
    ai = {p["role"]: p for p in g.by_type("PartInstance") if p.get("origin") == "ai_proposed"}
    assert set(ai) == {"motion_sensor", "button_input"}
    assert all(p["search_query"] and p["catalog_id"] is None for p in ai.values())
    assert fake.n("proposals") == 1
    e3 = next(r for r in res if r.engine == "E3")
    # main 23ae4fe 이후 "USB 마우스" 에는 host_interface 블록(키워드 규칙)이 생긴다. 카탈로그에도 가짜 AI 제안에도 없어
    # 사람 검토 1개로 남는다 (통합 브랜치에서 확인 — host_interface 를 제안 대상에서 뺄지는 총괄 결정 대기)
    assert "AI 제안 2개" in e3.message and "사람 검토 필요 1개" in e3.message
    assert next(s for s in g.by_type("PartSpec") if s["role"] == "host_interface")["unverified"]
    # (3) catalog_id 없는 부품이 있어도 화면 변환까지 예외 없음
    d = to_design(g, "PIDM", "USB 마우스")
    shown = [p for p in d["parts"] if p.get("aiProposed")]
    assert {p["name"] for p in shown} == {p["name"] for p in ai.values()}
    assert all("AI 제안 · 미검증" in p["spec"] for p in shown)
    assert o.bom()["rows"]
    # (5) USB 로 컴퓨터에 꽂는 마우스는 배터리·전원 블록이 없다 (main 23ae4fe). 전원 블록이 있으면 AI 추정 표시
    power = [s for s in g.by_type("PartSpec") if s["role"] in compat.POWER_ROLES]
    assert all(s["verified"] == "ai_estimate" for s in power)
    assert "power_source" not in {b["role"] for b in g.by_type("FunctionBlock")}
    # 배선: AI 부품 넷에 확인 문구
    ai_ids = set(p["id"] for p in ai.values())
    from hwcopilot.services import wiring
    ai_nets = [n for n in g.by_type("Net") if any(wiring.base_id(m) in ai_ids for m in n["members"])]
    assert ai_nets and all(n.get("note") == "실물의 인쇄 표기를 확인하세요" for n in ai_nets)
    # (4) 같은 프로젝트를 다시 실행해도 대기열 count 가 늘지 않음
    path = tmp_path / "gaps.json"
    gaps.record(g, "PIDM", path)
    o.enqueue_all("again")
    o.run()
    gaps.record(g, "PIDM", path)
    assert sorted(i["count"] for i in gaps.load(path)["items"].values()) == [1, 1, 1]   # host_interface 포함
    # 받아들인 제안(센서·스위치)은 다시 묻지 않지만, 제안이 없던 host_interface 는 재실행 때 다시 묻는다
    asked = [c["prompt"] for c in fake.calls if c["key"] == "proposals"]
    assert len(asked) == 2 and "motion_sensor" not in asked[1] and "host_interface" in asked[1]


def test_usb_mouse_ai_off_same_as_before():
    # (2) AI 를 끄면 AI 제안 부품이 없고 (지금과 같은 결과), 엔진이 실패하지 않는다
    g, _o, res = _mouse_run(FakeLLM(MOUSE_PROPOSALS, on=False, blocks=MOUSE_BLOCKS))
    assert not [r for r in res if r.status == "failed"]
    assert not [p for p in g.by_type("PartInstance") if p.get("origin") == "ai_proposed"]
    assert not [s for s in g.by_type("PartSpec") if s.get("ai_proposed")]
