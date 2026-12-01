"""웹사이트 변환기: 엔진 프로젝트 그래프 → formlab 화면 설계 JSON (hwcopilot/site/adapter.py).

화면(frontend/src/lib/design.ts)은 모든 도형·연결이 부품 목록의 id 를 가리킨다고 가정한다.
"""
from hwcopilot.engines.e0_orchestrator import Orchestrator
from hwcopilot.graph.store import ProjectGraph
from hwcopilot.llm import LLM
from hwcopilot.site.adapter import to_design

KEYS = {"title", "summary", "dimensions", "difficulty", "assumptions", "parts", "primitives", "connections",
        "steps", "warnings"}


def _design(brief: str) -> dict:
    g = ProjectGraph("t")
    Orchestrator(g, LLM(enabled=False)).start(
        brief, {"today": "2026-11-29", "answers": {"equipment": ["fdm", "soldering", "multimeter"]}})
    return to_design(g, "PID123", brief)


def test_instrument_design_has_formlab_shape_and_valid_references():
    d = _design("온도와 습도를 기록하는 측정 장치, 예산 5만원")
    assert KEYS <= set(d)
    ids = [p["id"] for p in d["parts"]]
    assert len(ids) == len(set(ids)) and d["primitives"] and d["connections"] and d["steps"]
    assert all(p["partId"] in ids for p in d["primitives"])
    assert all(c["from"] in ids and c["to"] in ids and c["kind"] in ("power", "ground", "signal")
               for c in d["connections"])
    for p in d["primitives"]:
        assert p["shape"] in ("box", "cylinder")
        assert all(s > 0 for s in p["size"]) and p["position"][1] >= 0   # Y 가 위, 바닥 위에 놓임
    assert any(i.startswith("CUS-") for i in ids)                         # 케이스·뚜껑 같은 출력 부품
    assert d["engine"]["detailUrl"] == "/p/PID123"


def test_line_follower_car_wiring_becomes_connections():
    d = _design("라인을 따라가는 로봇카, 예산 15만원")
    kinds = {c["kind"] for c in d["connections"]}
    assert {"power", "ground", "signal"} <= kinds
    assert all("#" not in c["from"] and "#" not in c["to"] for c in d["connections"])   # 'PRT-004#1' → 'PRT-004'


def test_connections_have_stable_ids():
    brief = "라인을 따라가는 로봇카, 예산 15만원"
    a, b = _design(brief), _design(brief)
    ids = [c["id"] for c in a["connections"]]
    assert ids and all(isinstance(i, str) and ":" in i for i in ids)
    assert len(ids) == len(set(ids))                                   # 겹치지 않음
    assert ids == [c["id"] for c in b["connections"]]                  # 실행마다 같음


def test_wire_steps_reference_connections():
    d = _design("라인을 따라가는 로봇카, 예산 15만원")
    ids = {c["id"] for c in d["connections"]}
    linked = [s for s in d["steps"] if s.get("connections")]
    assert linked                                                      # 배선 단계가 연결을 가리킴
    for s in linked:
        assert set(s["connections"]) <= ids                            # 없는 연결을 가리키지 않음
