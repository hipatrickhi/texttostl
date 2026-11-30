"""통합 브랜치: main(성능 최적화·배터리 규칙·AI 상태) + 지시 1·2·4·6 이 만나는 경우."""
import pytest

from hwcopilot.ai_discard import calls, proposal_counts
from hwcopilot.engines.e0_orchestrator import Orchestrator
from hwcopilot.engines.e14_safety import SafetyEngine
from hwcopilot.engines.base import Task
from hwcopilot.graph import ProjectGraph
from hwcopilot.llm import LLM, ai_usage
from hwcopilot.services import design_tools as dt
from hwcopilot.site.adapter import ai_report, to_design

from test_ai_proposed_parts import MOUSE_BLOCKS, MOUSE_PROPOSALS, FakeLLM
from test_designer import FINAL_SCHEMA, fake_llm, recorder, reply, tool_use

OPTS = {"today": "2026-11-29", "answers": {"equipment": ["fdm", "soldering", "multimeter"]}}


def test_ai_summary_counts_designer_and_cached():
    # E15 설계자: 도구 요청 1회 + 도구 실행 1회 + 최종 2회. 요청 3회는 모두 성공 호출, tool_turn 은 세지 않음
    m = fake_llm([reply("tool_use", tool_use(1, "catalog_search", {"role": "motor_driver"})),
                  reply("end_turn", text="다 봤어요"),
                  reply("end_turn", text='{"blocks": [{"role": "drive_motor"}]}')])
    g = ProjectGraph("t")
    out = m.run_tools(system="s", prompt="p", tools=dt.TOOLS, handlers=recorder([]), final_schema=FINAL_SCHEMA,
                      engine="E15", log=g.ai_log)
    assert out == {"blocks": [{"role": "drive_motor"}]}
    assert ai_usage(g.ai_log)["E15"] == {"ok": 3, "failed": 0, "discarded": 0}
    assert len(calls(g.ai_log)) == 3                                 # 호출 수 = 요청 수 (tool_turn 제외)
    rep = ai_report(g)
    assert rep["used"] and rep["failed"] == []

    # E14: 같은 요청을 두 번 → 두 번째는 캐시. API 호출은 1회, 캐시 기록은 ok 로 셈
    g2 = ProjectGraph("t2")
    Orchestrator(g2, LLM(enabled=False)).start("장애물을 피하는 로봇카", dict(OPTS))

    class HazardLLM:
        def __init__(self):
            self.n = 0

        def available(self):
            return True

        def json(self, *, log=None, engine=None, **kw):
            self.n += 1
            if log is not None:
                log.append({"engine": engine, "model": "m", "response": "{}"})
            return {"hazards": []}

    llm = HazardLLM()
    SafetyEngine(g2, llm).run(Task("again"))
    SafetyEngine(g2, llm).run(Task("again"))
    assert llm.n == 1
    assert [e.get("kind") for e in g2.ai_log if e.get("engine") == "E14"] == [None, "cached"]
    assert ai_usage(g2.ai_log)["E14"] == {"ok": 2, "failed": 0, "discarded": 0}
    assert len(calls(g2.ai_log)) == 1


def _mouse(llm):
    g = ProjectGraph("mouse")
    Orchestrator(g, llm).start("USB 마우스", dict(OPTS))
    return g, {b["role"] for b in g.by_type("FunctionBlock")}


def test_usb_mouse_with_ai_proposal():
    g, roles = _mouse(FakeLLM(MOUSE_PROPOSALS, on=False, blocks=MOUSE_BLOCKS))      # AI 끔
    assert "host_interface" in roles and "power_source" not in roles
    g, roles = _mouse(FakeLLM(MOUSE_PROPOSALS, blocks=MOUSE_BLOCKS))                # 가짜 AI 켬
    assert "host_interface" in roles and "power_source" not in roles
    ai = {p["role"] for p in g.by_type("PartInstance") if p.get("origin") == "ai_proposed"}
    assert ai == {"motion_sensor", "button_input"}
    c = proposal_counts(g)
    assert c["used"] >= 4                       # AI 블록 2 + AI 제안 부품 2
    d = to_design(g, "PIDM", "USB 마우스")
    assert "AI 제안" in d["summary"] and d["ai"]["used"]
