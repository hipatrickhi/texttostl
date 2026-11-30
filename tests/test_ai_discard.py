"""AI 결과를 버린 기록(ai_discard): 기록 형식, 호출 수 셈에서 빠지는지."""
from hwcopilot.ai_discard import calls, is_call, record_discard
from hwcopilot.graph import ProjectGraph
from hwcopilot.services import docs


def test_record_discard_shape():
    log: list = []
    e = record_discard(log, "E1", {"quote": "x" * 500}, "인용이 원문에 없음")
    assert log == [e]
    assert e["engine"] == "E1" and e["kind"] == "discarded" and e["reason"] == "인용이 원문에 없음"
    assert len(e["item"]) <= 200 and e["time"]
    assert record_discard(None, "E1", "a", "b")["kind"] == "discarded"   # log 없으면 남기지 않음


def test_discard_not_counted_as_call():
    g = ProjectGraph("t")
    g.ai_log.append({"engine": "E1", "model": "m", "time": "t", "prompt": "p", "response": {}})
    record_discard(g.ai_log, "E1", {"metric": "speed"}, "인용이 원문에 없음")
    record_discard(g.ai_log, "E1", {"metric": "weight"}, "규칙 파서 값 우선", kind="overridden")
    assert len(calls(g.ai_log)) == 1 and is_call(g.ai_log[0]) and not is_call(g.ai_log[1])
    u = docs.ai_usage(g)
    assert len(u["activities"]) == 1
    assert [d["kind"] for d in u["ai_discarded"]] == ["discarded", "overridden"]
    assert "AI 호출 1회" in docs._auto(g, "ai_disclosure")[1]
