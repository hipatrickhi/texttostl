"""AI 자유 형식 CAD (services/cad_ai.py + E6) 테스트. 가짜 AI 만 쓴다 (API 호출 없음).
build123d 를 실제로 돌리는 테스트는 HWCOPILOT_TEST_CAD=1 일 때만."""
import importlib.util
import os

import pytest
from e6e9_helpers import design_graph

from hwcopilot.engines.base import Task
from hwcopilot.engines.e6_cad import CadEngine
from hwcopilot.services import cad, cad_ai

GOOD = """with BuildPart() as bp:
    Box(40, 20, 3, align=(Align.CENTER, Align.CENTER, Align.MIN))
    with Locations((0, 0, 1.5)):
        Cylinder(1.7, 3.2, mode=Mode.SUBTRACT)
result = bp.part
"""
MEASURED = {"volume": 2372.76, "valid": True, "bbox_min": [-20.0, -10.0, 0.0], "bbox_max": [20.0, 10.0, 3.0]}


class FakeLLM:
    def __init__(self, replies):
        self.replies = list(replies)
        self.prompts = []

    def available(self):
        return True

    def json(self, *, log=None, **kw):
        self.prompts.append(kw.get("prompt"))
        return self.replies.pop(0) if self.replies else None


def part(code=GOOD, key="cable_clip"):
    return {"key": key, "purpose": "케이블 고정 클립", "qty": 2, "material": "pla", "min_wall_mm": 2.0, "code": code}


@pytest.mark.parametrize("code, why", [
    ("import os\nresult = 1", "import"),
    ("result = open('x').read()", "open"),
    ("result = Box(1, 1, 1).__class__", "__class__"),
    ("b = Box(1, 1, 1)\nexport_stl(b, 'C:/x.stl')\nresult = b", "export_stl"),
    ("result = getattr(Box(1, 1, 1), 'part')", "getattr"),
    ("b = Box(1, 1, 1)", "result"),
    ("result = (", "문법"),
])
def test_check_code_blocks_unsafe_or_broken_code(code, why):
    problems = cad_ai.check_code(code)
    assert problems and any(why in p for p in problems)


def test_check_code_passes_plain_build123d():
    assert cad_ai.check_code(GOOD) == []


def _fake_run(calls):
    def run(code, key, timeout_s=120):
        calls.append(code)
        if "BROKEN" in code:
            return {"ok": False, "error": "NameError: BROKEN", "measured": None, "files": []}
        return {"ok": True, "error": None, "measured": MEASURED,
                "files": [{"name": f"{key}.py", "format": "py", "sha256": "x"}]}
    return run


def test_e6_adds_ai_part_and_reuses_code_without_calling_ai_again(monkeypatch):
    monkeypatch.setenv("HWCOPILOT_AI_CAD", "1")
    calls = []
    monkeypatch.setattr(cad_ai, "run_code", _fake_run(calls))
    g = design_graph()
    llm = FakeLLM([{"parts": [part()]}])
    res = CadEngine(g, llm).run(Task("draft"))
    assert res.status in ("ok", "needs_review"), res.message
    ai = [c for c in g.by_type("CustomPart") if c["template"] == cad_ai.TEMPLATE]
    assert len(ai) == 1
    c = ai[0]
    assert c["key"] == "ai:cable_clip" and c["qty"] == 2 and c["verified"] == "ai_estimate"
    assert c["geometry"]["bbox_mm"] == [40.0, 20.0, 3.0]
    assert next(k for k in c["checks"] if k["id"] == "C-05")["result"] == "warn"  # 신고값
    assert len(llm.prompts) == 1 and "장애물" in llm.prompts[0]
    # 규칙 부품도 그대로 있다
    assert any(c["template"] in cad.templates() for c in g.by_type("CustomPart"))

    CadEngine(g, llm).run(Task("draft"))  # 다시 실행: 저장된 코드를 다시 쓰고 AI 는 안 부른다
    assert len(llm.prompts) == 1
    assert [c["key"] for c in g.by_type("CustomPart") if c["template"] == cad_ai.TEMPLATE] == ["ai:cable_clip"]


def test_e6_feeds_error_back_and_drops_part_that_never_runs(monkeypatch):
    monkeypatch.setenv("HWCOPILOT_AI_CAD", "1")
    calls = []
    monkeypatch.setattr(cad_ai, "run_code", _fake_run(calls))
    g = design_graph()
    llm = FakeLLM([{"parts": [part("BROKEN", "a"), part("BROKEN", "b")]},
                   {"min_wall_mm": 2.0, "code": GOOD},  # a: 한 번 고쳐서 성공
                   {"min_wall_mm": 2.0, "code": "BROKEN"}, {"min_wall_mm": 2.0, "code": "BROKEN"}])  # b: 포기
    res = CadEngine(g, llm).run(Task("draft"))
    keys = [c["key"] for c in g.by_type("CustomPart") if c["template"] == cad_ai.TEMPLATE]
    assert keys == ["ai:a"]
    assert "NameError" in llm.prompts[1] and "ai:b" in res.message


def test_ai_cad_is_off_without_flag(monkeypatch):
    monkeypatch.delenv("HWCOPILOT_AI_CAD", raising=False)
    g = design_graph()
    llm = FakeLLM([{"parts": [part()]}])
    CadEngine(g, llm).run(Task("draft"))
    assert not [c for c in g.by_type("CustomPart") if c["template"] == cad_ai.TEMPLATE]
    assert llm.prompts == []


@pytest.mark.skipif(os.environ.get("HWCOPILOT_TEST_CAD") != "1" or importlib.util.find_spec("build123d") is None,
                    reason="느린 build123d 테스트 (HWCOPILOT_TEST_CAD=1)")
def test_run_code_really_builds_stl(monkeypatch):
    monkeypatch.setenv("HWCOPILOT_CAD_KERNEL", "build123d")
    cad.kernel_available.cache_clear()
    try:
        _really_build()
    finally:
        cad.kernel_available.cache_clear()


def _really_build():
    out = cad_ai.run_code(GOOD, "ai:test_plate")
    assert out["ok"], out["error"]
    assert out["measured"]["valid"] and abs(out["measured"]["volume"] - (40 * 20 * 3 - 3.14159 * 1.7 ** 2 * 3)) < 5
    assert {f["format"] for f in out["files"]} >= {"py", "step", "stl"}
    bad = cad_ai.run_code("result = Box(1, 1, 1).undefined_thing", "ai:bad")
    assert not bad["ok"] and "undefined_thing" in bad["error"]
