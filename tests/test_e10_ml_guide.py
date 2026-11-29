"""E10 'AI 모델 학습·배포 안내' (services/ml_guide.py) 테스트."""
import pytest

from hwcopilot.engines import e13_verify
from hwcopilot.engines.e13_verify import Gate
from hwcopilot.graph import Patch, ProjectGraph
from hwcopilot.services import ml_guide


@pytest.fixture(autouse=True)
def _no_foreign_rules():
    saved = dict(e13_verify._RULES)
    e13_verify._RULES.clear()
    yield
    e13_verify._RULES.update(saved)


def graph(brief, tier=None, required_fps=None, sample_rate=None):
    g = ProjectGraph()
    Gate(g).submit(Patch("E0", g.rev).add_node({"type": "Brief", "text": brief}))
    spec = {"tier": tier, "recommend": "초당 수 프레임 검출"}          # E2 가 넣는 설명: 과제 판단에 쓰면 안 됨
    if required_fps:
        spec["required_fps"] = required_fps
    p = Patch("E2", g.rev)
    p.add_node({"type": "FunctionBlock", "role": "vision", "name": "카메라 인식", "spec": {}})
    p.add_node({"type": "FunctionBlock", "role": "vision_compute", "name": "인식용 연산 보드", "spec": spec})
    Gate(g).submit(p)
    if sample_rate:
        Gate(g).submit(Patch("E1", g.rev).add_node({"type": "Requirement", "text": "인식 속도", "metric": "sample_rate",
                                                    "target": sample_rate, "unit": "Hz", "priority": "must"}))
    if tier:
        Gate(g).submit(Patch("E3", g.rev).add_node({"type": "PartInstance", "block": "BLK-002", "qty": 1,
                                                    "role": "vision_compute", "name": f"{tier} 보드",
                                                    "snapshot": {"tags": {"tier": tier}}}))
    return g


def test_no_camera_no_guide():
    g = ProjectGraph()
    Gate(g).submit(Patch("E0", g.rev).add_node({"type": "Brief", "text": "라인 로봇카"}))
    assert ml_guide.plan(g)["applies"] is False


def test_esp32_s3_detection_falls_back_to_fomo():
    p = ml_guide.plan(graph("카메라로 물체를 검출하는 장치", tier="esp32_s3"))
    assert p["applies"] and p["tier"] == "esp32_s3" and p["task"] == "fomo"
    assert any("7.7~26 초" in w for w in p["warnings"])
    assert {s["name"] for s in p["stack"]} >= {"ESP-DL"}
    assert all(s["license"] in ("MIT", "Apache-2.0", "BSD-3-Clause") for s in p["stack"])


def test_classification_from_brief_not_from_block_spec():
    p = ml_guide.plan(graph("쓰레기 종류를 분류하는 분리수거함", tier="raspberry_pi_5"))
    assert p["task"] == "classification"
    assert not any("AGPL" in w for w in p["warnings"])     # 검출이 아니면 YOLO 경고를 억지로 넣지 않음


def test_yolo_mention_gets_license_warning():
    p = ml_guide.plan(graph("YOLO 로 종류를 분류하고 싶어요", tier="raspberry_pi_5"))
    assert any("AGPL-3.0" in w and "RF-DETR" in w for w in p["warnings"])


def test_frame_rate_vs_board():
    p = ml_guide.plan(graph("카메라로 공을 검출해 추적", tier="esp32_p4", sample_rate=30))
    assert p["task"] == "detection"
    assert any("30 Hz" in w and "맞출 수 없습니다" in w for w in p["warnings"])
    t = next(t for t in p["tests"] if t["key"] == "ml:inference_time")
    assert t["expected"].startswith("한 번 추론 33 ms 이하") and t["unit"] == "ms" and t["repeat"] == 20


def test_required_fps_from_e2_spec():
    p = ml_guide.plan(graph("카메라로 물체를 검출", tier="raspberry_pi_5", required_fps=2))
    assert "500 ms 이하" in p["tests"][0]["expected"] and "시스템 구성" in p["tests"][0]["expected"]


def test_tests_and_markdown_contract():
    g = graph("카메라로 분류", tier="raspberry_pi_5")
    p = ml_guide.plan(g)
    keys = {t["key"]: t for t in p["tests"]}
    assert set(keys) == {"ml:inference_time", "ml:accuracy"}
    for t in keys.values():
        assert t["target"] == "PRT-001" and t["method"] == "measure" and t["quantity"] in ("inference_time", "accuracy")
        assert {"name", "procedure", "expected", "unit", "repeat"} <= set(t)
    md = p["markdown"]
    assert md.startswith("# AI 모델 학습·배포 안내") and "## 단계" in md and "시험 세트는 처음에 떼어" in md


def test_board_not_chosen_yet():
    p = ml_guide.plan(graph("카메라로 분류"))
    assert p["board"] is None and p["tests"][0]["target"] == "BLK-002"
    assert any("아직 정해지지 않았습니다" in w for w in p["warnings"])
