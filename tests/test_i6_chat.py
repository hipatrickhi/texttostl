"""대화로 묻고 고치기 (i6): 의도 분류·대화 기록·정확 복원·미리보기·적용 시험. AI 는 끈 채로 돈다."""
import copy
import importlib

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
