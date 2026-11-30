"""설계자 단계 (지시 2): E3 순수 함수, 설계 도구, DesignDraft, run_tools, E15, E2·E3 의 초안 사용.

실제 API 는 부르지 않는다. 가짜 모델·가짜 client 로만 시험한다.
"""
from hwcopilot.engines.e0_orchestrator import Orchestrator
from hwcopilot.engines.e3_parts import build_selection, sizing_context
from hwcopilot.graph import ProjectGraph
from hwcopilot.services import catalog

TODAY = {"today": "2026-11-29"}
ROVER = "바퀴 4개 달린 탐사 로버, 경사 10도를 오르고 30분 주행"


def run(brief, llm=None, profile=None):
    g = ProjectGraph()
    o = Orchestrator(g, llm) if llm else Orchestrator(g)
    o.start(brief, {**TODAY, **(profile or {})})
    return g


# ---------------------------------------------------------------- 2-A E3 순수 함수
def test_build_selection_matches_engine():
    g = run(ROVER)
    req = {r["metric"]: r for r in g.by_type("Requirement")}
    blocks = {b["role"]: b for b in g.by_type("FunctionBlock")}
    insts = {p["role"]: p for p in g.by_type("PartInstance") if p.get("catalog_id")}
    assert {"drive_motor", "motor_driver", "power_source"} <= set(insts)
    ctx = sizing_context(req, blocks)
    assert "drive" in ctx and ctx["calcs"]
    combo = {r: catalog.get(p["catalog_id"]) for r, p in insts.items()}
    sel = build_selection(combo, blocks, ctx)
    assert {r: x["qty"] for r, x in sel.items()} == {r: p["qty"] for r, p in insts.items()}


# ---------------------------------------------------------------- 2-B 설계 도구
import json  # noqa: E402

from hwcopilot.services import design_tools as dt  # noqa: E402

ROVER_PARTS = [{"role": "controller", "catalog_id": "cat:mcu/arduino_uno_r3"},
               {"role": "drive_motor", "catalog_id": "cat:motor/jga25_370_12v_170", "qty": 4},
               {"role": "power_source", "catalog_id": "cat:batt/lipo_3s_2200"}]


def test_tools_json_serializable():
    assert set(dt.HANDLERS) == {t["name"] for t in dt.TOOLS}
    calls = {
        "catalog_search": {"role": "motor_driver"},
        "catalog_get": {"id": "cat:driver/l298n_module"},
        "size": {"name": "drive_requirements", "inputs": {"mass_kg": 1.5, "speed_mps": 0.3, "incline_deg": 10,
                                                          "n_motors": 4}},
        "check_power": {"parts": ROVER_PARTS + [{"role": "motor_driver", "catalog_id": "cat:driver/l298n_module"}],
                        "requirements": {"mass": 1.5, "runtime": 30}},
        "check_compat": {"parts": ROVER_PARTS + [{"role": "motor_driver", "catalog_id": "cat:driver/l298n_module"}]},
        "completeness": {"roles": ["controller", "drive_motor"]},
        "compute_tier": {"fps": 5},
    }
    for name, fn in dt.HANDLERS.items():
        out = fn(calls[name])
        assert "error" not in out, (name, out)
        json.dumps(out, ensure_ascii=False)
    assert dt.catalog_search({"role": "motor_driver"})["parts"][0].keys() >= {"id", "specs", "price_krw"}
    assert "offers" not in dt.catalog_get({"id": "cat:driver/l298n_module"})
    assert {m["role"] for m in dt.completeness({"roles": ["controller", "drive_motor"]})["missing"]} >= {"motor_driver"}


def test_check_compat_flags_bad_driver():
    # 3S 리포(최대 12.6 V)는 DRV8833 (모터 전원 최대 10.8 V) 범위를 넘는다
    bad = dt.check_compat({"parts": ROVER_PARTS + [{"role": "motor_driver",
                                                     "catalog_id": "cat:driver/drv8833_module"}]})
    assert bad["ok"] is False
    assert any(i["rule"] == "CMP-DRV-VM" and i["severity"] == "error" for i in bad["issues"])
    power = dt.check_power({"parts": ROVER_PARTS + [{"role": "motor_driver",
                                                      "catalog_id": "cat:driver/drv8833_module"}]})
    assert any(i["rule"] == "CMP-DRV-VM" for i in power["issues"]) and "i_peak_a" in power["derived"]
    good = dt.check_compat({"parts": ROVER_PARTS + [{"role": "motor_driver",
                                                      "catalog_id": "cat:driver/l298n_module"}]})
    assert not any(i["rule"] == "CMP-DRV-VM" for i in good["issues"])
    assert good["qty"]["motor_driver"] == 2   # 모터 4개 / 2채널


def test_unknown_part_error():
    assert "error" in dt.catalog_get({"id": "cat:nope"})
    assert "error" in dt.check_compat({"parts": [{"role": "controller", "catalog_id": "cat:nope"}]})
    assert "error" in dt.size({"name": "rm_rf", "inputs": {}})
    assert "error" in dt.size({"name": "drive_requirements", "inputs": {"bogus": 1}})
    assert "error" in dt.catalog_search({})
    assert "error" in dt.compute_tier({"fps": 0})


def test_handlers_never_raise_on_bad_types():
    bad_inputs = [{}, {"role": 3}, {"id": None}, {"name": 5, "inputs": "x"}, {"parts": "abc"},
                  {"parts": [{"role": "controller", "catalog_id": "cat:mcu/arduino_uno_r3", "qty": "many"}]},
                  {"parts": {"a": 1}, "requirements": [1, 2]}, {"parts": [5, "x"]}, {"roles": "controller"},
                  {"roles": {"a": 1}, "pack_id": 7}, {"fps": "fast"}, {"fps": [1]}, {"tags": "x", "role": "servo"}]
    for name, fn in dt.HANDLERS.items():
        for args in bad_inputs + ["not a dict", None]:
            out = fn(args)
            assert isinstance(out, dict), (name, args)
            json.dumps(out, ensure_ascii=False)


# ---------------------------------------------------------------- 2-D DesignDraft 노드
from hwcopilot.engines.e13_verify import Gate  # noqa: E402
from hwcopilot.graph import Patch, build_view  # noqa: E402

DRAFT = {"type": "DesignDraft", "functions": [], "parts": [], "key_connections": [], "open_risks": [],
         "blocks": [{"role": "drive_motor", "name": "구동 모터", "why": "바퀴 구동"}], "input_hash": "x"}


def test_gate_accepts_draft_from_e15_rejects_e2():
    g = ProjectGraph()
    ok = Gate(g).submit(Patch("E15", g.rev).add_node(dict(DRAFT)))
    assert ok.ok, ok.errors_text()
    assert g.by_type("DesignDraft")[0]["id"] == "DRF-001"
    bad = Gate(g).submit(Patch("E2", g.rev).add_node(dict(DRAFT)))
    assert not bad.ok and any(i["rule_id"] == "G-003" for i in bad.issues)
    nodes = build_view(g, "design")["nodes"]
    assert any(n["type"] == "DesignDraft" for n in (nodes.values() if isinstance(nodes, dict) else nodes))
