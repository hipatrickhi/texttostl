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


# ---------------------------------------------------------------- (B) 초안의 카탈로그 밖 제안 재사용
from hwcopilot.engines.e3_parts import draft_proposal  # noqa: E402


def _draft_part(role, name, query="sensor module", why="이 기능을 맡는다"):
    return {"block_role": role, "catalog_id": None, "why": why, "alternatives_rejected": [],
            "proposal": {"name": name, "search_query": query,
                         "key_specs": [{"key": "i_typ", "value": "20", "unit": "mA"},
                                       {"key": "dpi", "value": "약 많음", "unit": ""}]}}


def _mouse_with_draft(parts):
    g = _mouse_graph()
    draft = {"type": "DesignDraft", "functions": [], "parts": parts, "key_connections": [], "open_risks": [],
             "blocks": [], "input_hash": "x"}
    assert Gate(g).submit(Patch("E15", g.rev).add_node(draft)).ok
    return g


def test_draft_proposal_shape_converted():
    pr = draft_proposal(_draft_part("Motion Sensor", "PAW3395 광센서 모듈"))
    assert pr["block"] == "motion_sensor" and pr["why"] and pr["pins"] == []
    assert pr["key_specs"] == [{"key": "i_typ", "value": 20.0, "unit": "mA"}]   # 숫자가 아닌 값은 뺌
    assert draft_proposal({"block_role": "x", "catalog_id": "cat:a", "proposal": None}) is None


def test_draft_proposal_used_without_second_call():
    g = _mouse_with_draft([_draft_part("motion_sensor", "PAW3395 광센서 모듈"),
                           _draft_part("button_input", "Omron D2FC 마이크로 스위치", query="D2FC-F-7N")])
    fake = FakeLLM(MOUSE_PROPOSALS)
    PartsEngine(g, fake).run(Task("again"))
    assert fake.n("proposals") == 0                                    # 다시 묻지 않음
    m = _inst(g, "BLK-080")
    assert m["origin"] == "ai_proposed" and m["name"] == "PAW3395 광센서 모듈" and m["from_draft"]
    assert m["key_specs"] == [{"key": "i_typ", "value": 20.0, "unit": "mA"}]
    assert _inst(g, "BLK-081")["name"] == "Omron D2FC 마이크로 스위치"


def test_incomplete_draft_proposal_falls_back_to_propose():
    g = _mouse_with_draft([_draft_part("motion_sensor", "PAW3395 광센서 모듈", query=""),   # 검색어 없음
                           _draft_part("button_input", "Omron D2FC 마이크로 스위치", query="D2FC-F-7N")])
    fake = FakeLLM(MOUSE_PROPOSALS)
    PartsEngine(g, fake).run(Task("again"))
    asked = [c["prompt"] for c in fake.calls if c["key"] == "proposals"]
    assert len(asked) == 1 and "motion_sensor" in asked[0] and "button_input" not in asked[0]
    assert not _inst(g, "BLK-080").get("from_draft") and _inst(g, "BLK-081")["from_draft"]
    assert any("설계 초안 제안을 못 씀" in e.get("reason", "") for e in g.ai_log)


# ---------------------------------------------------------------- (C) 초안 proposal 이 E3 제안과 같은 칸 (핀·인터페이스)
from hwcopilot.engines.e15_designer import DRAFT_SCHEMA, clean_draft  # noqa: E402

from test_ai_proposed_parts import MOUSE_PINS  # noqa: E402


def _new_shape_part(role, name, pins, interfaces, query="PAW3395 module"):
    return {"block_role": role, "catalog_id": None, "why": "이 기능을 맡는다", "alternatives_rejected": [],
            "proposal": {"name": name, "maker": "PixArt", "mpn": "PAW3395", "search_query": query,
                         "key_specs": [{"key": "i_typ", "value": 20, "unit": "mA"}],
                         "interfaces": interfaces, "pins": pins}}


def test_draft_proposal_schema_matches_e3():
    from hwcopilot.engines.e3_parts import PIN_FUNCTIONS, _PROPOSE_SCHEMA
    prop = DRAFT_SCHEMA["properties"]["parts"]["items"]["properties"]["proposal"]["anyOf"][1]
    e3 = _PROPOSE_SCHEMA["properties"]["proposals"]["items"]["properties"]
    assert set(prop["properties"]) == set(e3) - {"block", "why"}
    assert prop["properties"]["pins"]["items"]["properties"]["function"]["enum"] == list(PIN_FUNCTIONS)
    assert prop["properties"]["key_specs"]["items"]["properties"]["value"]["type"] == "number"


def test_draft_proposal_with_pins_wires():
    from hwcopilot.engines.e5_wiring import WiringEngine
    from hwcopilot.services import wiring
    raw = {"reasoning": "", "functions": [], "key_connections": [], "open_risks": [],
           "blocks": [{"role": "motion_sensor", "name": "움직임 감지", "why": ""},
                      {"role": "button_input", "name": "클릭 버튼", "why": ""}],
           "parts": [_new_shape_part("motion_sensor", "PAW3395 광센서 모듈", MOUSE_PINS, ["I2C"]),
                     _new_shape_part("button_input", "Omron D2FC 마이크로 스위치",
                                     [{"name": "COM", "function": "gnd"}, {"name": "NO", "function": "digital_out"}],
                                     [], query="D2FC-F-7N")]}
    draft, dropped = clean_draft(raw)          # E15 가 저장할 모양 그대로
    assert not dropped and draft["parts"][0]["proposal"]["pins"] == MOUSE_PINS
    g = _mouse_with_draft(draft["parts"])
    fake = FakeLLM(MOUSE_PROPOSALS)
    PartsEngine(g, fake).run(Task("again"))
    assert fake.n("proposals") == 0
    m = _inst(g, "BLK-080")
    assert m["from_draft"] and m["pins"] == MOUSE_PINS and m["interfaces"] == [{"kind": "I2C"}]
    assert m["maker"] == "PixArt" and m["mpn"] == "PAW3395" and m["key_specs"][0]["value"] == 20
    res = WiringEngine(g).run(Task("recheck"))
    assert res.status == "ok", res.message
    nets = [n for n in g.by_type("Net") if any(wiring.base_id(x) == m["id"] for x in n["members"])]
    names = {n["name"] for n in nets}
    assert {"I2C0_SDA", "I2C0_SCL"} <= names
    assert all(n["note"] == "실물의 인쇄 표기를 확인하세요" for n in nets)


def test_old_draft_shape_still_accepted():
    g = _mouse_with_draft([_draft_part("motion_sensor", "PAW3395 광센서 모듈"),
                           _draft_part("button_input", "Omron D2FC 마이크로 스위치", query="D2FC-F-7N")])
    PartsEngine(g, FakeLLM(MOUSE_PROPOSALS)).run(Task("again"))
    m = _inst(g, "BLK-080")
    assert m["from_draft"] and m["pins"] == [] and m["interfaces"] == [] and m["maker"] is None
    assert m["key_specs"] == [{"key": "i_typ", "value": 20.0, "unit": "mA"}]
