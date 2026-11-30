"""대화로 묻고 고치기 (i6): 의도 분류·대화 기록·정확 복원·미리보기·적용 시험. AI 는 끈 채로 돈다."""
import copy
import importlib
import json

import pytest

from hwcopilot.engines.e0_orchestrator import Orchestrator, classify_intent
from hwcopilot.graph.store import ProjectGraph

TODAY = {"today": "2026-11-01"}


def _new(brief):
    g = ProjectGraph()
    o = Orchestrator(g)
    o.start(brief, dict(TODAY))
    return g, o


# ---------------------------------------------------------------- 6-J
def test_classify_comparative_change():
    assert classify_intent("모터를 더 센 것으로", True) == "change_requirement"
    assert classify_intent("더 싼 걸로 해 줘", True) == "change_requirement"
    assert classify_intent("왜 더 센 걸로 했어?", True) == "question"
    assert classify_intent("왜 이 드라이버야?", True) == "question"
    assert classify_intent("더위로 인해 센서가 멈췄어", True) != "change_requirement"   # "더" 가 단어 안에 있음
    assert classify_intent("더미로 테스트", True) != "change_requirement"


def test_handle_stronger_motor_not_answer():
    g, o = _new("모터 2개 로버")
    before = dict(g.profile["answers"])
    out = o.handle("모터를 더 센 것으로")
    assert out["intent"] == "change_requirement"
    assert g.profile["answers"] == before          # environment·skill 등 자유 형식 질문의 답으로 저장되지 않는다


def test_free_text_fallback_only_when_single_open_question():
    g, o = _new("모터 2개 로버")
    # 자유 형식 질문(equipment·environment·size_mm·skill)이 여럿 열려 있으면 어느 답인지 모르므로 고르지 않는다
    assert o._question_for("그냥 실내에서 써요") is None
    for q in g.by_type("OpenQuestion"):
        if q["key"] != "environment":
            q["state"] = "answered"
    assert o._question_for("그냥 실내에서 써요")["key"] == "environment"


# ---------------------------------------------------------------- 6-A

@pytest.fixture
def datadir(tmp_path, monkeypatch):
    monkeypatch.setenv("HWCOPILOT_DATA_DIR", str(tmp_path))
    return tmp_path


PID = "p" * 24


def test_chatlog_survives_reload(datadir):
    from hwcopilot.web import chatlog
    chatlog.append(PID, {"role": "user", "text": "모터를 더 센 것으로"})
    chatlog.save_proposal(PID, {"id": "prop12345", "ops": [{"op": "swap_part"}]})
    g, _ = _new("모터 2개 로버")
    chatlog.save_snapshot(PID, g)
    fresh = importlib.reload(chatlog)            # 서버를 다시 켠 것처럼 모듈 상태를 버린다
    assert fresh.recent(PID)[0]["text"] == "모터를 더 센 것으로"
    assert fresh.get_proposal(PID, "prop12345")["ops"][0]["op"] == "swap_part"
    snap = fresh.get_snapshot(PID, g.rev)
    assert snap["hash"] == g.state_hash() and fresh.snapshot_revs(PID) == [g.rev]


def test_chatlog_append_only(datadir):
    from hwcopilot.web import chatlog
    first = chatlog.append(PID, {"role": "user", "text": "a"})
    for i in range(12):
        chatlog.append(PID, {"role": "assistant", "text": str(i)})
    rows = chatlog.history(PID)
    assert rows[0] == first and [r["seq"] for r in rows] == list(range(1, 14))
    assert len(chatlog.recent(PID, 10)) == 10 and chatlog.recent(PID, 10)[-1]["text"] == "11"


def test_chatlog_rejects_bad_ids(datadir):
    from hwcopilot.web import chatlog
    with pytest.raises(KeyError):
        chatlog.append("../etc", {"text": "x"})
    assert chatlog.get_proposal(PID, "../../x") is None


# ---------------------------------------------------------------- 6-B 정확 복원
from hwcopilot.graph.store import RevertConflict, restore_patch, revert_patch  # noqa: E402
from hwcopilot.web.chatlog import snapshot_of  # noqa: E402


def _inst(g, role):
    return next(n for n in g.by_type("PartInstance") if g.nodes[n["block"]]["role"] == role)


def _car_swapped():
    """로봇카를 만들고(rev N 스냅샷) 보드를 바꿔 엔진을 다시 돌린 상태."""
    g, o = _new("장애물을 피하는 로봇카")
    snap = copy.deepcopy(snapshot_of(g))
    o.change(_inst(g, "controller")["id"], catalog_id="cat:mcu/esp32_devkitc")
    assert g.rev > snap["rev"] + 3 and g.state_hash() != snap["hash"]
    return g, o, snap


def test_restore_matches_rev_hash():
    g, o, snap = _car_swapped()
    n = snap["rev"]
    ev_hash = next(e["hash"] for e in g.events if e["rev"] == n)
    assert ev_hash == snap["hash"]
    n_decisions = len(g.by_type("Decision"))
    res = o.gate.submit(restore_patch(g, snap))
    assert res.ok, res.errors_text()
    assert g.state_hash() == ev_hash                    # 노드·연결이 rev N 과 같다 (Decision 도 남지 않음)
    assert g.profile == snap["profile"]
    assert len(g.by_type("Decision")) < n_decisions
    assert not g.events[-1]["stale"] and g.events[-1]["decision"] is None
    assert max(g._counters.values()) >= max(snap["counters"].values())   # 번호는 되감지 않는다


def test_revert_chain_does_not_match():
    """지금의 revert_patch 를 거꾸로 이어 붙이면 rev N 과 같아지지 않는다 (정확 복원이 필요한 이유 — 회귀 기록)."""
    g, o, snap = _car_swapped()
    for ev in reversed([e for e in g.events if e["rev"] > snap["rev"]]):
        try:
            o.gate.submit(revert_patch(g, ev["rev"], force=True))
        except (RevertConflict, KeyError):
            pass
    assert g.state_hash() != snap["hash"]


def test_restore_is_revertable():
    g, o, snap = _car_swapped()
    before_hash = g.state_hash()
    g.profile.setdefault("answers", {})["skill"] = "중급"      # 복원 전 프로필이 다르다
    before_profile = copy.deepcopy(g.profile)
    assert o.gate.submit(restore_patch(g, snap)).ok
    r = g.rev
    assert o.gate.submit(revert_patch(g, r)).ok
    assert g.state_hash() == before_hash and g.profile == before_profile


def test_restore_then_preview_works():
    """복원 직후에도 다시 바꾸고(엔진 재실행) 다시 복원할 수 있다. (미리보기·적용은 6-C/6-D 시험에서도 확인)"""
    g, o, snap = _car_swapped()
    assert o.gate.submit(restore_patch(g, snap)).ok
    o.change(_inst(g, "controller")["id"], catalog_id="cat:mcu/esp32_devkitc")
    assert _inst(g, "controller")["catalog_id"] == "cat:mcu/esp32_devkitc"
    assert o.gate.submit(restore_patch(g, snap)).ok and g.state_hash() == snap["hash"]


def test_restore_keeps_schema_check():
    g, o, snap = _car_swapped()
    bad = restore_patch(g, snap)
    bad.add_node({"id": "XYZ-001", "type": "NoSuchType"})
    assert not o.gate.submit(bad).ok                      # G-002 는 복원에도 그대로
    p = restore_patch(g, snap)
    p.ops.append({"op": "update_fields", "id": _inst(g, "controller")["id"], "fields": {"type": "Brief"}})
    assert not o.gate.submit(p).ok                        # id·type 은 복원도 못 바꾼다


# ---------------------------------------------------------------- 6-C 미리보기
from hwcopilot.agent.ops import OpError, check_op  # noqa: E402
from hwcopilot.agent.preview import preview  # noqa: E402
from hwcopilot.engines.e13_verify import register_rule, unregister_rule  # noqa: E402

STRONG = "cat:motor/jga25_370_12v_300"


@pytest.fixture(scope="module")
def car():
    g, o = _new("장애물을 피하는 로봇카")
    return g, o


def _stronger_motor(g):
    return [{"op": "swap_part", "part_id": _inst(g, "drive_motor")["id"], "catalog_id": STRONG}]


def _shallow_log_snapshot(self):
    """idk-11 방식 snapshot: 노드·프로필은 깊은 복사, 기록(events·ai_log·rejections)은 목록만 새로 (항목 공유)."""
    g = ProjectGraph.__new__(ProjectGraph)
    g.__dict__.update(self.__dict__)
    g.nodes = copy.deepcopy(self.nodes)
    g.edges = set(self.edges)
    g.events, g.ai_log, g.rejections = list(self.events), list(self.ai_log), list(self.rejections)
    g.profile = copy.deepcopy(self.profile)
    g._counters = dict(self._counters)
    return g


@pytest.mark.parametrize("shared_logs", [False, True])
def test_preview_does_not_touch_graph(car, tmp_path, monkeypatch, shared_logs):
    g, _ = car
    if shared_logs:
        monkeypatch.setattr(ProjectGraph, "snapshot", _shallow_log_snapshot)
    events_json = json.dumps(g.events, sort_keys=True, ensure_ascii=False, default=str)
    ai_json = json.dumps(g.ai_log, sort_keys=True, ensure_ascii=False, default=str)
    monkeypatch.setenv("HWCOPILOT_DATA_DIR", str(tmp_path))
    from hwcopilot.services import artifacts
    monkeypatch.setattr(artifacts, "_STORE", artifacts.ArtifactStore(tmp_path / "artifacts"))
    rev, h, n_ev, prof = g.rev, g.state_hash(), len(g.events), copy.deepcopy(g.profile)
    r = preview(g, _stronger_motor(g))
    assert r["ok"] and r["base_rev"] == rev and r["after_rev"] > rev
    assert (g.rev, g.state_hash(), len(g.events), g.profile) == (rev, h, n_ev, prof)
    assert not any(tmp_path.rglob("*"))                  # 산출물·대화 파일이 하나도 생기지 않는다
    assert json.dumps(g.events, sort_keys=True, ensure_ascii=False, default=str) == events_json   # 기록 항목도 그대로
    assert json.dumps(g.ai_log, sort_keys=True, ensure_ascii=False, default=str) == ai_json


def test_preview_stronger_motor_shows_driver_or_power(car):
    g, _ = car
    r = preview(g, _stronger_motor(g))
    roles = {c["role"] for c in r["parts_changed"]}
    assert "drive_motor" in roles and roles & {"motor_driver", "power_source", "power_regulation"}
    motor = next(c for c in r["parts_changed"] if c["role"] == "drive_motor")
    assert motor["before"]["catalog_id"] == "cat:motor/tt_1_48" and motor["after"]["catalog_id"] == STRONG
    assert r["bom_diff_krw"][0] != 0 and r["patches"] and r["patches"][0]["actor"] == "user"


def test_preview_reports_new_safety_issue(car):
    g, _ = car
    r = preview(g, [{"op": "add_block", "role": "propeller", "name": "프로펠러"}])
    assert r["ok"]
    assert any(i["rule_id"] and i["owner"] == "E14" for i in r["new_safety_issues"]), r["new_issues"]
    assert all(i["safety"] for i in r["new_safety_issues"])


def test_preview_gate_reject_returns_reason(car):
    g, _ = car
    req = next(r for r in g.by_type("Requirement") if r["metric"] == "speed")

    def no_fast(graph):
        return [{"rule_id": "T-FAST", "severity": "error", "targets": [r["id"]], "message": "속도 목표가 너무 큼"}
                for r in graph.by_type("Requirement") if r.get("metric") == "speed" and r.get("target", 0) > 10]
    register_rule("test.no_fast", no_fast)
    try:
        rev = g.rev
        r = preview(g, [{"op": "set_requirement", "req_id": req["id"], "target": 50}])
    finally:
        unregister_rule("test.no_fast")
    assert not r["ok"] and "속도 목표가 너무 큼" in r["reason"] and g.rev == rev
    assert r["gate_issues"] and "T-FAST" in r["gate_issues"][0]["rules"]


def test_ops_checked_before_gate(car):
    g, _ = car
    bad = [{"op": "delete_everything"},
           {"op": "swap_part", "part_id": _inst(g, "drive_motor")["id"], "catalog_id": "cat:batt/lipo_3s_2200"},
           {"op": "swap_part", "part_id": _inst(g, "drive_motor")["id"], "catalog_id": "cat:없음"},
           {"op": "set_requirement", "req_id": "REQ-999", "target": 1},
           {"op": "add_block", "role": "Bad Role!", "name": "x"}]
    for op in bad:
        with pytest.raises(OpError):
            check_op(g, op)
        assert not preview(g, [op])["ok"]


def test_preview_skips_firmware_compile(car, monkeypatch):
    from hwcopilot.services import firmware
    g, _ = car
    monkeypatch.delenv("HWCOPILOT_FW_COMPILE", raising=False)
    monkeypatch.setattr(firmware.shutil, "which", lambda tool: "/fake/" + tool)
    calls = []
    monkeypatch.setattr(firmware, "_compile_one", lambda *a, **k: calls.append(a) or {"ok": True, "tool": "x", "note": ""})
    assert firmware.compiler() == "arduino-cli"          # 미리보기 밖에서는 컴파일러를 쓴다
    r = preview(g, [{"op": "swap_part", "part_id": _inst(g, "controller")["id"], "catalog_id": "cat:mcu/esp32_devkitc"}])
    assert r["ok"] and calls == []
    assert firmware.compiler() == "arduino-cli"          # 문맥이 끝나면 원래대로
    # 대조: 미리보기 문맥 없이 같은 변경을 사본에 돌리면 컴파일 함수가 불린다 (위 calls == [] 가 의미 있음)
    from hwcopilot.agent.ops import run_ops
    from hwcopilot.services import artifacts
    s = g.snapshot()
    with artifacts.scratch():
        run_ops(Orchestrator(s), r["ops"], "대조")
    assert calls


# ---------------------------------------------------------------- 6-D 적용
from hwcopilot.agent.apply import DIFFERS_NOTE, StaleProposal, apply_proposal, apply_to_graph  # noqa: E402


def _prop(g, ops=None):
    return preview(g, ops or _stronger_motor(g), "대화: 모터를 더 센 것으로 / swap_part")


def test_apply_equals_preview_hash():
    g, _ = _new("장애물을 피하는 로봇카")
    prop = _prop(g)
    rev, h = g.rev, g.state_hash()
    new, info = apply_to_graph(g, prop, prop["_blobs"], prop["_index"])
    assert info["mode"] == "replay" and not info["differs"] and info["note"] is None
    assert new.state_hash() == prop["after_hash"] and new.rev == prop["after_rev"]
    assert (g.rev, g.state_hash()) == (rev, h)                     # 원본은 호출한 쪽이 바꿔 끼울 때까지 그대로
    first = next(e for e in new.events if e["rev"] == rev + 1)
    assert first["patch"]["rationale"].startswith("대화: 모터를 더 센 것으로")


def test_apply_keeps_unrelated_ids():
    g, _ = _new("장애물을 피하는 로봇카")
    prop = _prop(g)
    new, _ = apply_to_graph(g, prop, prop["_blobs"], prop["_index"])
    changed = {c["block"] for c in prop["parts_changed"]}
    for p in g.by_type("PartInstance"):
        if p["block"] not in changed:
            assert new.nodes[p["id"]] == p                       # 관계없는 부품은 ID·내용 그대로
    for b in g.by_type("FunctionBlock"):
        assert new.nodes[b["id"]]["role"] == b["role"]
    assert {n["id"] for n in g.by_type("PartInstance")} == {n["id"] for n in new.by_type("PartInstance")}


def test_apply_stale_base_rejected():
    g, o = _new("장애물을 피하는 로봇카")
    prop = _prop(g)
    o.change(next(r for r in g.by_type("Requirement") if r["metric"] == "speed")["id"], target=0.5)
    with pytest.raises(StaleProposal):
        apply_to_graph(g, prop)
    with pytest.raises(StaleProposal):
        apply_to_graph(g, {**_prop(g), "applied": True})


def _stored(datadir):
    from hwcopilot.web import chatlog, store
    g, _ = _new("장애물을 피하는 로봇카")
    pid = store.new_id()
    store.save(pid, g, [])
    return pid, g, chatlog, store


def test_apply_fallback_marks_difference(datadir):
    pid, g, chatlog, store = _stored(datadir)
    prop = _prop(g)
    prop["patches"][0]["ops"].append({"op": "update_fields", "id": "PRT-999", "fields": {"x": 1}})   # 재생이 깨지게
    prop_id = chatlog.save_proposal(pid, prop)
    new, info = apply_proposal(pid, prop_id)
    assert info["mode"] == "rerun" and info["note"] == DIFFERS_NOTE
    assert _inst(new, "drive_motor")["catalog_id"] == STRONG
    log = chatlog.history(pid)[-1]
    assert log["kind"] == "applied" and log["note"] == DIFFERS_NOTE and log["mode"] == "rerun"
    assert store.load(pid)[0].state_hash() == new.state_hash()
    assert chatlog.get_snapshot(pid, g.rev)["hash"] == g.state_hash()     # 적용 전 상태가 복원 기준으로 남음
    with pytest.raises(StaleProposal):
        apply_proposal(pid, prop_id)                                       # 두 번 적용하지 않는다


def test_apply_updates_design_json(datadir):
    from hwcopilot.site import server
    pid, g, chatlog, store = _stored(datadir)
    server._save_design(pid, server.to_design(g, pid, "장애물을 피하는 로봇카"), "장애물을 피하는 로봇카", "owner1",
                        "2026-11-30T00:00:00+00:00")
    prop = _prop(g)
    new, info = apply_proposal(pid, chatlog.save_proposal(pid, prop))
    assert info["mode"] == "replay"
    server.refresh_design(pid, new)
    rec = json.loads((datadir / "formlab" / "designs" / f"{pid}.json").read_text(encoding="utf-8"))
    assert rec["owner"] == "owner1" and rec["created_at"] == "2026-11-30T00:00:00+00:00"
    assert any("JGA25" in (p.get("name") or "") for p in rec["design"]["parts"])


# ---------------------------------------------------------------- 6-E 한 턴
from hwcopilot.agent.chat import turn  # noqa: E402


class FakeLLM:
    """tests/test_cad_ai.py 와 같은 형식: 정해 둔 답을 차례로 돌려주고 받은 인자를 남긴다."""

    def __init__(self, replies):
        self.replies = list(replies)
        self.calls = []

    def available(self):
        return True

    def json(self, *, log=None, **kw):
        self.calls.append(kw)
        return self.replies.pop(0) if self.replies else None


def test_why_driver_answers_from_decision_rev_unchanged(car):
    g, _ = car
    rev, h, n_ai = g.rev, g.state_hash(), len(g.ai_log)
    r = turn(g, "왜 이 드라이버야?")
    drv = _inst(g, "motor_driver")
    assert r["kind"] == "answer" and drv["name"] in r["text"]
    assert "고른 이유" in r["text"] and "다른 후보" in r["text"]          # 저장된 근거(PartSpec·Decision)로 답한다
    assert (g.rev, g.state_hash(), len(g.ai_log)) == (rev, h, n_ai)


def test_chat_rule_stronger_motor_proposal(car):
    g, _ = car
    rev = g.rev
    r = turn(g, "모터를 더 센 것으로")
    assert r["kind"] == "proposal" and r["source"] == "rule"
    roles = {c["role"] for c in r["proposal"]["parts_changed"]}
    assert "drive_motor" in roles and roles & {"motor_driver", "power_source"} and g.rev == rev
    assert r["proposal"]["patches"][0]["rationale"].startswith("대화: 모터를 더 센 것으로 / swap_part(")
    assert "적용할까요" in r["text"]


def test_chat_ambiguous_asks_one_question(car):
    g, _ = car
    r = turn(g, "좀 바꿔 줘")
    assert r["kind"] == "question" and 2 <= len(r["options"]) <= 4 and r["recommend"] in r["options"]


def test_chat_fakellm_proposal(car):
    g, _ = car
    req = next(x for x in g.by_type("Requirement") if x["metric"] == "speed")
    llm = FakeLLM([{"kind": "proposal", "text": "속도를 올려요", "options": [], "recommend": "",
                    "ops": [{"op": "set_requirement", "req_id": req["id"], "target": 0.5}]}])
    r = turn(g, "조금 더 빨랐으면 좋겠어", llm=llm)
    assert r["kind"] == "proposal" and r["source"] == "ai" and r["proposal"]["ok"]
    assert r["proposal"]["ops"] == [{"op": "set_requirement", "req_id": req["id"], "target": 0.5}]
    assert llm.calls and llm.calls[0]["engine"] == "CHAT" and "조금 더 빨랐으면" in llm.calls[0]["prompt"]


def test_chat_rejects_unknown_op(car):
    g, _ = car
    rev = g.rev
    for bad in ([{"op": "delete_all"}], [{"op": "swap_part", "part_id": "PRT-999", "catalog_id": STRONG}]):
        llm = FakeLLM([{"kind": "proposal", "text": "", "options": [], "recommend": "", "ops": bad}])
        r = turn(g, "다 지워", llm=llm)
        assert r["kind"] == "error" and "proposal" not in r and g.rev == rev


def test_chat_ai_failure_falls_back_to_rules(car):
    g, _ = car
    r = turn(g, "왜 이 드라이버야?", llm=FakeLLM([None]))
    assert r["kind"] == "answer" and r["source"] == "rule"


# ---------------------------------------------------------------- 6-F API
import hashlib  # noqa: E402

from starlette.testclient import TestClient  # noqa: E402

TOKEN = "t" * 30


def _site_project(datadir, token=TOKEN):
    from hwcopilot.site import server
    pid, g, chatlog, store = _stored(datadir)
    owner = hashlib.sha256(f"session:{token}".encode()).hexdigest()
    server._save_design(pid, server.to_design(g, pid, "장애물을 피하는 로봇카"), "장애물을 피하는 로봇카", owner,
                        "2026-11-30T00:00:00+00:00")
    return pid, g, server


def _client(server, token=TOKEN):
    c = TestClient(server.make_app())
    c.cookies.set(server.COOKIE, token)
    return c


def _lines(resp):
    return [json.loads(x) for x in resp.text.splitlines() if x.strip()]


def test_chat_stream_kinds(datadir):
    pid, g, server = _site_project(datadir)
    c = _client(server)
    base = f"/api/designs/projects/{pid}"
    ans = _lines(c.post(f"{base}/chat", json={"message": "왜 이 드라이버야?"}))
    assert ans[0]["type"] == "status" and ans[-1]["type"] == "answer" and "L298N" in ans[-1]["text"]
    q = _lines(c.post(f"{base}/chat", json={"message": "좀 바꿔 줘"}))[-1]
    assert q["type"] == "question" and q["options"]
    prop = _lines(c.post(f"{base}/chat", json={"message": "모터를 더 센 것으로"}))[-1]
    assert prop["type"] == "proposal" and prop["proposal_id"] and "patches" not in prop["proposal"]
    assert "_blobs" not in json.dumps(prop, ensure_ascii=False)
    err = _lines(c.post(f"{base}/chat", json={"message": "x", "context_refs": ["PRT-999"]}))[-1]
    assert err["type"] in ("answer", "question", "error")
    from hwcopilot.web import store
    assert store.load(pid)[0].rev == g.rev                       # 대화만으로는 설계가 바뀌지 않는다
    r = c.post(f"{base}/apply", json={"proposal_id": prop["proposal_id"]}).json()
    assert r["ok"] and r["mode"] == "replay" and any("JGA25" in p["name"] for p in r["project"]["design"]["parts"])
    assert c.post(f"{base}/apply", json={"proposal_id": prop["proposal_id"]}).status_code == 409
    hist = c.get(f"{base}/chat").json()
    assert g.rev in hist["versions"] and hist["rev"] == r["rev"]
    back = c.post(f"{base}/revert", json={"rev": g.rev}).json()
    assert back["ok"] and back["exact"] and store.load(pid)[0].state_hash() == g.state_hash()
    assert c.post(f"{base}/revert", json={"rev": 99999}).status_code == 404
    assert c.post(f"{base}/revert", json={"rev": "x"}).status_code == 400


def test_chat_other_owner_404(datadir):
    pid, _, server = _site_project(datadir)
    other = _client(server, token="o" * 30)
    base = f"/api/designs/projects/{pid}"
    assert other.post(f"{base}/chat", json={"message": "왜 이 드라이버야?"}).status_code == 404
    assert other.get(f"{base}/chat").status_code == 404
    assert other.post(f"{base}/apply", json={"proposal_id": "abcdefgh"}).status_code == 404
    assert other.post(f"{base}/revert", json={"rev": 1}).status_code == 404
    assert _client(server).post("/api/designs/projects/../x/chat", json={"message": "a"}).status_code == 404


def test_restart_keeps_chat_and_project(datadir):
    pid, g, server = _site_project(datadir)
    base = f"/api/designs/projects/{pid}"
    prop = _lines(_client(server).post(f"{base}/chat", json={"message": "모터를 더 센 것으로"}))[-1]
    c2 = _client(server)                                         # 서버를 다시 켠 것처럼 새 앱
    hist = c2.get(f"{base}/chat").json()
    assert [m["role"] for m in hist["messages"]] == ["user", "assistant"]
    assert c2.post(f"{base}/apply", json={"proposal_id": prop["proposal_id"]}).json()["ok"]
    c3 = _client(server)
    assert c3.get(f"/api/designs/projects/{pid}").json()["project"]["design"]["parts"]
    assert len(c3.get(f"{base}/chat").json()["messages"]) == 3   # user, assistant, applied


def test_chat_error_text_is_generic(datadir, monkeypatch):
    pid, _, server = _site_project(datadir)
    from hwcopilot.agent import chat as chat_mod
    monkeypatch.setattr(chat_mod, "turn", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("secret /path sk-ant-xyz")))
    last = _lines(_client(server).post(f"/api/designs/projects/{pid}/chat", json={"message": "왜?"}))[-1]
    assert last["type"] == "error" and "secret" not in last["text"] and "sk-ant" not in last["text"]


# ---------------------------------------------------------------- 6-H 질문 규칙 (규칙마다 통과·위반)
from hwcopilot.agent import ask  # noqa: E402


def _ask_until_none(state, reply="15만원"):
    keys = []
    for _ in range(10):
        q = ask.next_question(state)
        if q is None:
            break
        keys.append(q["key"])
        ask.answer(state, reply)
    return keys


def test_ask_max3():
    s = ask.new_state()
    keys = _ask_until_none(s)
    assert len(keys) == 3 == ask.rules()["max_before_draft"]           # 통과: 정확히 3개에서 멈춤
    assert keys == ["budget_krw", "deadline", "environment"]            # 우선순위 순
    assert ask.next_question(s) is None                                 # 위반 시도: 4번째는 나오지 않음


def test_ask_one_at_a_time():
    s = ask.new_state()
    q1 = ask.next_question(s)
    q2 = ask.next_question(s)                                           # 답하기 전에 다시 물어도
    assert isinstance(q1, dict) and q1 == q2 and s["asked"] == [q1["key"]]   # 새 질문이 쌓이지 않음
    ask.answer(s, "10만원")
    assert ask.next_question(s)["key"] != q1["key"]


def test_ask_dont_know_uses_recommend():
    s = ask.new_state()
    q = ask.next_question(s)
    got = ask.answer(s, "잘 모르겠어요")
    assert got["assumed"] and got["value"] == q["recommend"] == 100000
    assert s["answers"]["budget_krw"] == 100000 and "추천값" in s["assumptions"][0]
    q2 = ask.next_question(s)
    got2 = ask.answer(s, "2026-12-20")                                 # 위반 쪽: 보통 답은 추정이 아님
    assert q2["key"] == "deadline" and not got2["assumed"] and got2["value"] == "2026-12-20"
    s3 = ask.new_state()
    s3["pending"] = "deadline"                                          # 추천값이 없는 질문은 지어내지 않음
    assert not ask.answer(s3, "모르겠어")["assumed"]


def test_ask_just_build_zero():
    s = ask.new_state()
    assert ask.next_question(s, message="그냥 만들어 줘") is None and s["asked"] == []
    assert ask.next_question(s) is None                                 # 이후에도 묻지 않음
    s2 = ask.new_state()
    ask.next_question(s2)
    ask.answer(s2, "질문 없이 바로 만들어")                             # 답 대신 말해도 멈춘다
    assert ask.next_question(s2) is None and len(s2["asked"]) == 1
    assert ask.next_question(ask.new_state(), message="라인 따라가는 차 만들래") is not None   # 위반 쪽


def test_ask_skips_decided():
    s = ask.new_state()
    q = ask.next_question(s, decisions={"budget_krw": 50000, "deadline": "2026-12-01"})
    assert q["key"] == "environment"
    s2 = ask.new_state()
    assert ask.next_question(s2, candidates=["skill", "size_mm"])["key"] == "skill"   # 열린 질문 안에서만


# ---------------------------------------------------------------- 6-C2 remove_block
from hwcopilot.agent.ops import run_ops  # noqa: E402


def _removed(role):
    g, o = _new("장애물을 피하는 로봇카")
    b = next(x for x in g.by_type("FunctionBlock") if x["role"] == role)
    before = copy.deepcopy(g.nodes)
    run_ops(o, [{"op": "remove_block", "block_id": b["id"]}], f"대화: {role} 빼기")
    return g, o, b, before


def _roles(g):
    return sorted(p["role"] for p in g.by_type("PartInstance"))


def test_remove_block_persists_after_e2_rerun():
    g, o, b, _ = _removed("drive_motor")
    assert g.nodes[b["id"]]["excluded"] and "excluded" in g.nodes[b["id"]]["locked_fields"]   # 노드는 남음
    assert "drive_motor" not in _roles(g)
    assert not [l for l in g.by_type("BlockLink") if b["id"] in (l["src"], l["dst"])]
    o.enqueue_all("전부 다시")                                       # E2 가 블록을 다시 계획해도
    o.run()
    assert g.nodes[b["id"]]["excluded"] and "drive_motor" not in _roles(g)
    assert len([x for x in g.by_type("FunctionBlock") if x["role"] == "drive_motor"]) == 1   # 새 ID 로 되살아나지 않음


def test_remove_block_completeness_does_not_cascade():
    """동작 고정: 모터를 빼도 드라이버는 남는다 (완전성 규칙은 '필요한 블록 추가' 만 하고 빼지 않는다).
    드라이버를 빼면 뺀 블록도 '있는 블록' 으로 쳐서 완전성 규칙이 다시 넣지 않고, 모터는 남아 E5 가 검토 필요로 알린다."""
    g, _, _, _ = _removed("drive_motor")
    assert "motor_driver" in _roles(g)
    g2, o2, b2, _ = _removed("motor_driver")
    assert "motor_driver" not in _roles(g2) and "drive_motor" in _roles(g2)
    assert len([x for x in g2.by_type("FunctionBlock") if x["role"] == "motor_driver"]) == 1


def test_remove_block_keeps_unrelated_ids():
    g, _, b, before = _removed("sensor_distance")
    for nid, n in before.items():
        if n["type"] in ("PartInstance",) and n["block"] != b["id"] and nid in g.nodes:
            assert g.nodes[nid] == n
    assert {n["id"] for n in g.by_type("PartInstance")} == \
        {nid for nid, n in before.items() if n["type"] == "PartInstance" and n["block"] != b["id"]}
    with pytest.raises(OpError):
        check_op(g, {"op": "remove_block", "block_id": b["id"]})             # 이미 뺀 블록


def test_remove_motor_hints_driver(car):
    g, _ = car
    motor_blk = next(b for b in g.by_type("FunctionBlock") if b["role"] == "drive_motor")
    r = preview(g, [{"op": "remove_block", "block_id": motor_blk["id"]}])
    assert r["ok"] and "motor_driver" in {x["role"] for x in r["related_blocks"]}
    assert all("뺄까요" in x["question"] for x in r["related_blocks"])
    assert not any(c["role"] == "motor_driver" and c["after"] is None for c in r["parts_changed"])   # 자동으로 빼지 않음
    sensor_blk = next(b for b in g.by_type("FunctionBlock") if b["role"] == "sensor_distance")
    assert preview(g, [{"op": "remove_block", "block_id": sensor_blk["id"]}])["related_blocks"] == []
    out = turn(g, "모터 빼 줘", llm=FakeLLM([{"kind": "proposal", "text": "", "options": [], "recommend": "",
                                               "ops": [{"op": "remove_block", "block_id": motor_blk["id"]}]}]))
    assert out["kind"] == "proposal" and any("같이 빼기" in o for o in out["options"]) and "뺄까요" in out["text"]
