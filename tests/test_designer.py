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
