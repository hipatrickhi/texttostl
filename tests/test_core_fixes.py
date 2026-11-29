"""그래프·관문·E0·E1·E2 코어 버그 수정 회귀 시험."""
import pytest

from hwcopilot.cli import main
from hwcopilot.engines.e0_orchestrator import Orchestrator, classify_intent
from hwcopilot.engines.e1_requirements import parse_answer, parse_brief
from hwcopilot.engines.e2_architecture import pick_compute_tier
from hwcopilot.engines.e13_verify import Gate, register_calc
from hwcopilot.graph.store import Patch, ProjectGraph
from hwcopilot.services import units

TODAY = {"today": "2026-11-01"}


def _new(brief):
    g = ProjectGraph()
    o = Orchestrator(g)
    o.start(brief, dict(TODAY))
    return g, o


def _req(g, metric):
    return next(r for r in g.by_type("Requirement") if r["metric"] == metric)


def _open(g):
    return {q["key"]: q for q in g.by_type("OpenQuestion") if q.get("state") == "open"}


# ---------------------------------------------------------------- #1 답 해석
def test_parse_answer_formats():
    assert parse_answer("budget_krw", "15만원") == 150000
    assert parse_answer("budget_krw", "150,000원") == 150000
    assert parse_answer("budget_krw", 150000) == 150000
    assert parse_answer("deadline", "12월 20일", "2026-11-01") == "2026-12-20"
    assert parse_answer("deadline", "2월 3일", "2026-11-01") == "2027-02-03"   # 지난 날짜면 다음 해
    assert parse_answer("deadline", "2026.12.20", "2026-11-01") == "2026-12-20"
    assert parse_answer("runtime_min", "1시간") == 60
    assert parse_answer("accept_shrink:speed", "아니요") is False
    assert parse_answer("accept_shrink:speed", "네") is True
    for key, bad in [("budget_krw", "많이"), ("deadline", "다음 달"), ("deadline", "2026-02-30")]:
        with pytest.raises(ValueError):
            parse_answer(key, bad, "2026-11-01")


def test_text_answers_do_not_crash_e1():
    g, o = _new("라인을 따라가는 로봇카")
    rs = o.answer("budget_krw", "15만원")
    assert all(r.status != "needs_review" or r.engine != "E1" for r in rs)
    assert _req(g, "budget")["target"] == 150000
    o.answer("deadline", "12월 20일")
    assert _req(g, "deadline")["target"] == "2026-12-20"


def test_unreadable_answer_keeps_question_open():
    g, o = _new("라인을 따라가는 로봇카")
    rs = o.answer("deadline", "다음 달쯤")
    assert rs[0].engine == "E0" and rs[0].status == "needs_review"
    assert "deadline" in _open(g) and "deadline" not in g.profile["answers"]


def test_bad_answer_already_in_profile_is_reasked_not_crash():
    g, o = _new("라인을 따라가는 로봇카")
    g.profile["answers"]["budget_krw"] = "많이"   # E0 를 거치지 않고 들어온 값
    o.answer("skill", "처음")
    assert "budget_krw" in _open(g)


def test_handle_routes_free_text_to_matching_question():
    g, o = _new("최고 속도 10 m/s 로봇카")
    assert "accept_shrink:speed" in _open(g)
    o.handle("15만원 정도요")
    assert g.profile["answers"].get("budget_krw") == 150000
    assert "accept_shrink:speed" not in g.profile["answers"]


# ---------------------------------------------------------------- #2 사용자가 바꾼 예산·마감
def test_user_changed_budget_and_deadline_recomputed():
    g, o = _new("라인을 따라가는 로봇카, 예산 15만원, 2026-12-20까지")
    o.change(_req(g, "budget")["id"], target=30000)
    b = _req(g, "budget")
    assert b["target"] == 30000 and b["slack_krw"] == 30000 - 60000 and b["feasible"] is False
    o.change(_req(g, "deadline")["id"], target="2026-11-03")
    d = _req(g, "deadline")
    assert d["slack_days"] < 0 and d["feasible"] is False


# ---------------------------------------------------------------- #3 오늘 날짜
def test_cli_new_without_today_does_not_freeze_date(tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("HWCOPILOT_ARTIFACTS", str(tmp_path / "files"))   # 전역 산출물 저장소를 바꾸지 않게
    out = tmp_path / "p.json"
    assert main(["new", "라인을 따라가는 로봇카", "--out", str(out)]) == 0
    assert "today" not in ProjectGraph.load(out).profile
    assert main(["new", "라인을 따라가는 로봇카", "--today", "2026-11-01", "--out", str(out)]) == 0
    assert ProjectGraph.load(out).profile["today"] == "2026-11-01"


# ---------------------------------------------------------------- #4 E2 규칙 블록 다시 계산
def test_vision_compute_recomputed_when_fps_changes():
    g, o = _new("카메라로 물체 인식해서 따라가는 로봇카 10fps")
    vc = next(b for b in g.by_type("FunctionBlock") if b["role"] == "vision_compute")
    assert vc["spec"]["required_fps"] == 10.0
    o.change(_req(g, "inference_fps")["id"], target=0.05)
    vc = g.nodes[vc["id"]]
    assert vc["spec"]["required_fps"] == 0.05 and vc["spec"]["tier"] != "raspberry_pi_5"


# ---------------------------------------------------------------- #5 관문이 덧붙이는 연산도 잠금을 지킴
def test_g010_does_not_touch_user_locked_node():
    register_calc("test.double", lambda x: x * 2)
    g = ProjectGraph()
    gate = Gate(g)
    p = Patch("E3", 0)
    p.add_node({"id": "$e", "type": "PartSpec", "block": "B", "options": [], "verified": "ai_estimate"})
    est = gate.submit(p).idmap["$e"]
    p = Patch("user", g.rev)
    p.add_node({"id": "$u", "type": "PartSpec", "block": "B2", "options": [], "verified": "rule"})
    u = gate.submit(p).idmap["$u"]
    p = Patch("E3", g.rev, rationale="계산")
    p.calcs.append({"fn": "test.double", "inputs": {"x": 2}, "output": 4, "from": [est], "to": [u]})
    p.update(est, options=[1])
    r = gate.submit(p)
    assert r.ok and g.nodes[u]["verified"] == "rule"
    assert any(i["rule_id"] == "G-010" and i["severity"] == "warning" for i in r.issues)


# ---------------------------------------------------------------- #6 지우면 기대던 노드는 stale
def test_remove_node_marks_dependents_stale():
    g = ProjectGraph()
    gate = Gate(g)
    p = Patch("E1", 0)
    p.add_node({"id": "$r", "type": "Requirement", "text": "t", "metric": "speed", "target": 1, "unit": "m/s",
                "priority": "must"})
    rid = gate.submit(p).idmap["$r"]
    p = Patch("E2", g.rev)
    p.add_node({"id": "$b", "type": "FunctionBlock", "role": "x", "spec": {}})
    p.add_edge("$b", "satisfies", rid)
    bid = gate.submit(p).idmap["$b"]
    p = Patch("user", g.rev)
    p.remove_node(rid)
    assert gate.submit(p).ok
    assert g.nodes[bid]["status"] == "stale"


# ---------------------------------------------------------------- #7 #8 설명문 파서
def test_parse_brief_mass_payload_and_bad_date():
    assert parse_brief("무게 2kg 이하 라인트레이서 로봇카를 만들고 싶어요") == {"mass": 2.0}
    assert "mass" not in parse_brief("5G 모듈로 원격 조종하는 로봇카")
    assert parse_brief("4축 로봇팔로 100g 물체 집기")["payload"] == pytest.approx(0.1)
    assert "deadline" not in parse_brief("라인 로봇카 2026-02-30까지")


# ---------------------------------------------------------------- #9 거절한 축소안
def test_declined_shrink_not_reasked():
    g, o = _new("최고 속도 10 m/s 로봇카")
    o.answer("accept_shrink:speed", "아니요")
    o.answer("skill", "처음")
    assert "accept_shrink:speed" not in _open(g)
    assert _req(g, "speed")["feasible"] is False


# ---------------------------------------------------------------- #10 모르는 단위
def test_unknown_unit_is_value_error():
    with pytest.raises(ValueError):
        units.to_base("speed", 10, "km/시")


# ---------------------------------------------------------------- #11 #12 관문 강화
def _asm_graph():
    g = ProjectGraph()
    gate = Gate(g)
    p = Patch("E1", 0)
    p.add_node({"id": "$a", "type": "Assumption", "text": "a"})
    p.add_node({"id": "$b", "type": "Assumption", "text": "b"})
    r = gate.submit(p)
    return g, gate, r.idmap["$a"], r.idmap["$b"]


def test_gate_rejects_type_or_owner_change():
    g, gate, a, _b = _asm_graph()
    p = Patch("E1", g.rev)
    p.update(a, type="Brief", owner="E0")
    r = gate.submit(p)
    assert not r.ok and any(i["rule_id"] == "G-002" for i in r.issues)
    assert g.nodes[a]["type"] == "Assumption"
    p = Patch("E1", g.rev)
    p.update(a, type="Assumption", text="같은 type 은 그대로 둬도 됨")
    assert gate.submit(p).ok


def test_gate_rejects_duplicate_ids_and_edges_to_removed():
    g, gate, a, b = _asm_graph()
    p = Patch("E1", g.rev)
    p.add_node({"id": "$x", "type": "Assumption", "text": "1"})
    p.add_node({"id": "$x", "type": "Assumption", "text": "2"})
    assert not gate.submit(p).ok
    p = Patch("E1", g.rev)
    p.remove_node(a)
    p.add_edge(b, "after", a)
    assert not gate.submit(p).ok
    p = Patch("E1", g.rev)
    p.remove_node(a)
    p.update(a, text="x")
    assert not gate.submit(p).ok
    assert a in g.nodes and not g.edges


def test_temp_id_does_not_overwrite_explicit_or_existing():
    g = ProjectGraph()
    gate = Gate(g)
    p = Patch("E1", 0)
    p.add_node({"id": "ASM-001", "type": "Assumption", "text": "explicit"})
    p.add_node({"id": "$a", "type": "Assumption", "text": "temp"})
    r = gate.submit(p)
    assert r.ok and r.idmap["$a"] != "ASM-001" and g.nodes["ASM-001"]["text"] == "explicit"
    g._counters.clear()   # 카운터가 없는 옛 파일
    p = Patch("E1", g.rev)
    p.add_node({"id": "$c", "type": "Assumption", "text": "new"})
    r = gate.submit(p)
    assert r.idmap["$c"] not in ("ASM-001", "ASM-002") and g.nodes["ASM-001"]["text"] == "explicit"


# ---------------------------------------------------------------- #13 #14 #15
def test_change_unknown_node_and_cli_bad_assignment(tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("HWCOPILOT_ARTIFACTS", str(tmp_path / "files"))
    g, o = _new("라인을 따라가는 로봇카")
    assert o.change("REQ-999", target=1)[0].status == "needs_review"
    out = tmp_path / "p.json"
    main(["new", "라인을 따라가는 로봇카", "--out", str(out)])
    assert main(["change", "REQ-001", "target", "--out", str(out)]) == 1
    assert main(["change", "REQ-999", "target=1", "--out", str(out)]) == 1


def test_intent_postpone_and_type_are_changes():
    assert classify_intent("마감을 일주일 연기해 주세요", True) == "change_requirement"
    assert classify_intent("배터리 타입을 바꿔 주세요", True) == "change_requirement"
    assert classify_intent("모터에서 연기가 나요", True) == "report_issue"


def test_compute_tier_rejects_zero_fps():
    with pytest.raises(ValueError):
        pick_compute_tier(0)


# ---------------------------------------------------------------- 무게·탑재물 구분, 설명에서 지정한 제어 보드
def test_parse_brief_mass_and_payload_in_same_sentence():
    assert parse_brief("1.5kg 로봇카가 200g 물체를 옮기기") == {"mass": 1.5, "payload": 0.2}
    assert parse_brief("로봇팔로 300g 짜리 컵을 집기") == {"payload": 0.3}
    assert parse_brief("카메라 짐벌 200g 드론") == {"mass": 0.2}


@pytest.mark.parametrize("brief, part", [
    ("아두이노 우노로 장애물을 피하는 로봇카", "cat:mcu/arduino_uno_r3"),
    ("ESP32로 장애물을 피하는 로봇카", "cat:mcu/esp32_devkitc"),
    ("esp-32 기반 측정기", "cat:mcu/esp32_devkitc"),
    ("라즈베리파이 피코로 만드는 측정기", "cat:mcu/rpi_pico"),
])
def test_parse_brief_controller(brief, part):
    assert parse_brief(brief)["controller"] == part


def test_parse_brief_controller_not_guessed():
    assert "controller" not in parse_brief("라즈베리파이 5로 사물 인식")   # 인식 연산 보드이지 제어 보드가 아님
    assert "controller" not in parse_brief("아두이노 나노로 만드는 측정기")  # 카탈로그에 없는 보드는 고르지 않음
    assert "controller" not in parse_brief("장애물을 피하는 로봇카")


def test_controller_requirement_reaches_e3():
    g, _o = _new("아두이노 우노로 장애물을 피하는 로봇카, 예산 15만원")
    assert _req(g, "controller")["target"] == "cat:mcu/arduino_uno_r3"
    ctrl = [pi for pi in g.by_type("PartInstance") if pi.get("catalog_id", "").startswith("cat:mcu/")]
    assert [pi["catalog_id"] for pi in ctrl] == ["cat:mcu/arduino_uno_r3"]
