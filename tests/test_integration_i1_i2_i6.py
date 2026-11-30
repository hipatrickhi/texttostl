"""통합 브랜치: 지시 1(AI 제안 부품)·2(설계 초안)·6(대화로 블록 빼기)이 만나는 경우."""
from hwcopilot.engines.base import Task
from hwcopilot.engines.e2_architecture import ArchitectureEngine
from hwcopilot.engines.e3_parts import PartsEngine
from hwcopilot.engines.e13_verify import Gate
from hwcopilot.graph import Patch

from test_ai_proposed_parts import MOUSE_PROPOSALS, FakeLLM, _inst, _mouse_graph
from test_i6_chat import _removed, _roles


def test_excluded_block_survives_draft():
    """초안(E15)에 있는 역할을 사용자가 뺐으면, 초안을 쓰는 E2 재실행 뒤에도 빠져 있다."""
    g, _o, b, _ = _removed("drive_motor")
    draft = {"type": "DesignDraft", "functions": [], "parts": [], "key_connections": [], "open_risks": [],
             "blocks": [{"role": "drive_motor", "name": "구동 모터", "why": "바퀴 구동"},
                        {"role": "controller", "name": "제어 보드", "why": "두뇌"}], "input_hash": "x"}
    assert Gate(g).submit(Patch("E15", g.rev).add_node(draft)).ok
    ArchitectureEngine(g).run(Task("again"))
    PartsEngine(g).run(Task("again"))
    motors = [x for x in g.by_type("FunctionBlock") if x["role"] == "drive_motor"]
    assert len(motors) == 1 and motors[0]["id"] == b["id"] and motors[0]["excluded"]
    assert "drive_motor" not in _roles(g)
    assert not [lk for lk in g.by_type("BlockLink") if b["id"] in (lk["src"], lk["dst"])]


def test_excluded_block_gets_no_ai_proposal():
    """대화로 뺀 블록에는 카탈로그 밖 AI 부품 제안도 묻지 않는다."""
    g = _mouse_graph()
    g.nodes["BLK-080"]["excluded"] = True          # motion_sensor 를 뺌
    fake = FakeLLM(MOUSE_PROPOSALS)
    PartsEngine(g, fake).run(Task("again"))
    asked = [c["prompt"] for c in fake.calls if c["key"] == "proposals"]
    assert asked and all("motion_sensor" not in p for p in asked)
    assert _inst(g, "BLK-080") is None and _inst(g, "BLK-081") is not None


# ---------------------------------------------------------------- (A) 초안 블록 role 정규화
from hwcopilot.engines.e0_orchestrator import Orchestrator  # noqa: E402
from hwcopilot.graph import ProjectGraph  # noqa: E402


def _with_draft(blocks, parts=None, brief="밝기를 재는 로봇카"):
    g = ProjectGraph()
    o = Orchestrator(g)
    o.start(brief, {"today": "2026-11-29"})
    draft = {"type": "DesignDraft", "functions": [], "parts": parts or [], "key_connections": [], "open_risks": [],
             "blocks": blocks, "input_hash": "x"}
    assert Gate(g).submit(Patch("E15", g.rev).add_node(draft)).ok
    return g


def test_draft_role_normalized():
    g = _with_draft([{"role": "controller", "name": "제어 보드", "why": "두뇌"},
                     {"role": "Light Sensor", "name": "조도 센서", "why": "밝기 측정"}])
    ArchitectureEngine(g).run(Task("again"))
    b = [x for x in g.by_type("FunctionBlock") if x["role"] == "light_sensor"]
    assert len(b) == 1 and b[0]["origin"] == "designer"


def test_draft_bad_role_logged():
    g = _with_draft([{"role": "controller", "name": "제어 보드", "why": "두뇌"},
                     {"role": "조도 센서", "name": "조도 센서", "why": "밝기 측정"}])
    ArchitectureEngine(g).run(Task("again"))
    logged = [e for e in g.ai_log if e.get("engine") == "E2" and e.get("kind") == "discarded"]
    assert any(e["reason"] == "역할 이름 형식" and "조도" in e["item"] for e in logged)
