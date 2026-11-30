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


# ---------------------------------------------------------------- 결정 1: host_interface = 살 부품이 없는 연결
@pytest.mark.parametrize("on", [False, True])
def test_host_interface_needs_no_part(on, tmp_path):
    from hwcopilot.services import gaps
    fake = FakeLLM([], on=on, blocks=MOUSE_BLOCKS)           # 켜도 부품 제안은 하나도 주지 않음
    g, roles = _mouse(fake)
    assert "host_interface" in roles
    host = next(s for s in g.by_type("PartSpec") if s["role"] == "host_interface")
    assert host["no_part"] and host["options"] == [] and not host["unverified"] and host["verified"] == "rule"
    assert "USB 포트" in host["reason"]
    hb = host["block"]
    assert not [i for i in g.by_type("Issue") if i.get("rule_id") == "E4-NOT-IN-CATALOG" and hb in i.get("targets", [])]
    assert all("host_interface" not in c["prompt"] for c in fake.calls if c["key"] == "proposals")
    path = tmp_path / "gaps.json"
    gaps.record(g, "P", path)
    assert not [k for k in gaps.load(path)["items"] if k.startswith("host_interface")]
    row = next(p for p in to_design(g, "P", "USB 마우스")["parts"] if p.get("role") == "host_interface")
    assert row["noPurchase"] and row["spec"].startswith("구매 불필요")


# ---------------------------------------------------------------- 결정 2: "제안 없음" 기억
def test_no_proposal_remembered_until_input_changes():
    from test_ai_proposed_parts import _mouse_graph, _run_e3
    g = _mouse_graph()
    empty = FakeLLM([])                                    # 답은 오지만 제안이 없음
    _run_e3(g, empty)
    assert empty.n("proposals") == 1
    spec = next(s for s in g.by_type("PartSpec") if s["role"] == "motion_sensor")
    assert spec["ai_proposal_none"] and spec["unverified"]
    _run_e3(g, empty)                                      # 같은 입력 → 다시 묻지 않음
    assert empty.n("proposals") == 1
    g.profile.setdefault("answers", {})["environment"] = "실내"   # 입력이 바뀜 → 다시 물음, 이번엔 제안이 옴
    full = FakeLLM(MOUSE_PROPOSALS)
    _run_e3(g, full)
    assert full.n("proposals") == 1
    spec = next(s for s in g.by_type("PartSpec") if s["role"] == "motion_sensor")
    assert not spec.get("ai_proposal_none") and spec.get("ai_proposed")
    failed = FakeLLM([])                                   # 호출 자체가 실패(None)면 기억하지 않는다
    failed.json = lambda **kw: None
    g2 = _mouse_graph()
    _run_e3(g2, failed)
    assert not next(s for s in g2.by_type("PartSpec") if s["role"] == "motion_sensor").get("ai_proposal_none")
