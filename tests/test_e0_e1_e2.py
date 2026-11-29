"""E0 오케스트레이터, E1 요구사항, E2 시스템 구성 테스트 (AI 꺼짐 = 규칙 기반 경로)."""
from hwcopilot.engines.e0_orchestrator import Orchestrator, classify_intent
from hwcopilot.engines.e1_requirements import parse_brief
from hwcopilot.engines.e2_architecture import completeness
from hwcopilot.graph import ProjectGraph

TODAY = {"today": "2026-11-29"}


def run(brief, profile=None):
    g = ProjectGraph()
    o = Orchestrator(g)
    o.start(brief, {**TODAY, **(profile or {})})
    return g, o


def roles(g):
    return {b["role"] for b in g.by_type("FunctionBlock")}


def reqs(g):
    return {r["metric"]: r for r in g.by_type("Requirement")}


# ---------------- E1
def test_parse_brief_units():
    p = parse_brief("예산 15만원, 2026-12-20까지, 3.6 km/h, 30분 동작, 수심 5 m")
    assert p["budget_krw"] == 150000 and p["deadline"] == "2026-12-20"
    assert p["speed"] == 1.0 and p["runtime"] == 30 and p["depth"] == 5


def test_requirements_have_numbers_and_units():
    g, _ = run("라인을 따라가는 로봇카, 예산 15만원, 2026-12-20까지")
    r = reqs(g)
    assert {"speed", "mass", "runtime", "budget", "deadline"} <= set(r)
    for x in r.values():
        assert x["unit"] and x["target"] is not None
    assert r["budget"]["target"] == 150000 and r["budget"]["verified"] == "rule"
    assert r["speed"]["origin"] == "domain_default" and r["speed"]["verified"] == "unverified"


def test_infeasible_target_gets_shrink_with_calc():
    g, _ = run("로봇카, 5 m/s 로 달리기")
    s = reqs(g)["speed"]
    assert s["feasible"] is False and s["shrink"]["target"] == 2.0
    q = [q for q in g.by_type("OpenQuestion") if q["key"] == "accept_shrink:speed"]
    assert q, "축소안 질문이 있어야 함"
    dec = [n for n in g.by_type("Decision") if n.get("calcs")]
    assert any(c["fn"] == "calc.shrink_target" for d in dec for c in d["calcs"])


def test_schedule_infeasible():
    g, _ = run("수중 드론 2026-12-05까지")  # 6일 남음, 수중 팩은 7+28일 필요
    d = reqs(g)["deadline"]
    assert d["feasible"] is False and d["slack_days"] < 0


def test_at_most_seven_questions():
    g, _ = run("로봇")
    assert len([q for q in g.by_type("OpenQuestion") if q["state"] == "open"]) <= 7


def test_unknown_domain_is_unverified():
    g, _ = run("뭔가 멋진 기계")
    dom = next(a for a in g.by_type("Assumption") if a["key"] == "domain_pack")
    assert dom["value"] is None and dom["verified"] == "unverified"
    assert all(b["verified"] == "unverified" for b in g.by_type("FunctionBlock") if b["origin"] == "domain_pattern")


# ---------------- E2
def test_ground_vehicle_blocks_and_auto_fill():
    g, _ = run("장애물을 피하는 로봇카")
    r = roles(g)
    assert {"controller", "drive_motor", "sensor_distance"} <= r
    assert {"motor_driver", "power_source", "power_regulation", "power_protection"} <= r  # 빠지기 쉬운 블록
    assert "sensor_line" not in r  # 라인 언급 없음
    md = next(b for b in g.by_type("FunctionBlock") if b["role"] == "motor_driver")
    assert md["added_by_rule"] == "CMP-001" and md["why"]


def test_underwater_requires_enclosure_and_leak_sensor():
    g, _ = run("수심 3 m 수중 드론")
    assert {"waterproof_enclosure", "leak_sensor", "esc", "thruster"} <= roles(g)


def test_robot_arm_servo_power_and_qty():
    g, _ = run("5축 로봇팔로 100g 물체 집기")
    assert "servo_power" in roles(g)
    servo = next(b for b in g.by_type("FunctionBlock") if b["role"] == "servo")
    assert servo["spec"]["qty"] == 5
    assert reqs(g)["payload"]["target"] == 0.1


def test_blocks_satisfy_requirements_edges():
    g, _ = run("로봇카")
    motor = next(b for b in g.by_type("FunctionBlock") if b["role"] == "drive_motor")
    speed = reqs(g)["speed"]
    assert (motor["id"], "satisfies", speed["id"]) in g.edges


def test_completeness_is_closed():
    blocks = [{"role": "servo"}]
    added = {m["block"]["role"] for m in completeness(blocks, None)}
    # servo -> servo_power, controller -> power_source -> power_regulation, power_protection
    assert {"servo_power", "controller", "power_source", "power_regulation", "power_protection"} <= added


# ---------------- E0
def test_intent_classification():
    assert classify_intent("드론 만들래", False) == "new_project"
    assert classify_intent("모터가 안 돼요", True) == "report_issue"
    assert classify_intent("속도를 1 m/s 로 바꿔줘", True) == "change_requirement"
    assert classify_intent("왜 드라이버가 필요해?", True) == "question"


def test_missing_engines_reported_not_crashing():
    _, o = run("로봇카")
    st = o.status()
    research = next(s for s in st["stages"] if s["stage"] == "research")
    assert len(research["states"]) == 2  # 없는 엔진이 있어도 상태표가 만들어짐


def test_answer_reruns_and_closes_question():
    g, o = run("로봇카, 5 m/s")
    o.answer("accept_shrink:speed", "네")
    assert reqs(g)["speed"]["target"] == 2.0 and reqs(g)["speed"]["feasible"] is True
    q = next(q for q in g.by_type("OpenQuestion") if q["key"] == "accept_shrink:speed")
    assert q["state"] == "answered"
    assert not [n for n in g.nodes.values() if n["status"] == "stale"]


def test_user_change_locks_and_only_reruns_affected():
    g, o = run("로봇카")
    rid = reqs(g)["runtime"]["id"]
    results = o.change(rid, target=60)
    ran = [r.engine for r in results if r.status != "skipped"]
    assert ran[:3] == ["E1", "E2", "E3"]   # 동작 시간이 바뀌면 배터리 선택(E3)도 다시
    assert "E14" in ran                    # 안전 엔진은 매번
    # 뒤 단계(E5·E7 등)는 stale 전파로 다시 돌 수 있다 — 중요한 것은 끝나고 stale 이 남지 않는 것
    assert reqs(g)["runtime"]["target"] == 60 and "target" in reqs(g)["runtime"]["locked_fields"]
    assert not [n for n in g.nodes.values() if n["status"] == "stale"]


def test_rerun_is_idempotent():
    g, o = run("로봇카, 예산 10만원")

    def design_nodes():
        return sorted(nid for nid, n in g.nodes.items() if n["type"] != "Decision")

    before, rev = design_nodes(), g.rev
    o.enqueue_all("again")
    o.run()
    assert design_nodes() == before
    assert g.rev == rev  # 바뀐 것이 없으면 새 버전도 없다
