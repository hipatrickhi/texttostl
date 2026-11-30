"""대화로 묻고 고치기 (i6): 의도 분류·대화 기록·정확 복원·미리보기·적용 시험. AI 는 끈 채로 돈다."""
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
