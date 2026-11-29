"""E12 연구 문서화 테스트: 연구일지, AI 사용 내역서, 보고서 골격·체크리스트, 재현 패키지."""
import csv
import io
import json

import pytest

from hwcopilot.engines import e13_verify
from hwcopilot.engines.base import Task
from hwcopilot.engines.e12_docs import DocsEngine
from hwcopilot.engines.e13_verify import Gate
from hwcopilot.engines.e14_safety import SafetyEngine
from hwcopilot.graph import Patch, ProjectGraph
from hwcopilot.services import artifacts, docs, safety


@pytest.fixture(autouse=True)
def _only_safety_rules():
    saved = dict(e13_verify._RULES)
    e13_verify._RULES.clear()
    e13_verify._RULES.update({k: v for k, v in saved.items() if k.startswith("safety.")})
    yield
    e13_verify._RULES.clear()
    e13_verify._RULES.update(saved)


def project():
    g = ProjectGraph("시험 프로젝트")
    Gate(g).submit(Patch("E0", g.rev, rationale="사용자 설명 입력").add_node({"type": "Brief", "text": "로봇카"}))
    p = Patch("E1", g.rev, rationale="요구사항 초안")
    p.add_node({"type": "Requirement", "text": "속도", "metric": "speed", "target": 1.0, "unit": "m/s",
                "priority": "must", "tolerance": 0.1, "verify_by": "test", "verified": "rule"})
    p.calcs.append({"fn": "calc.budget_slack", "inputs": {"budget_krw": 100, "min_cost_krw": 30},
                    "output": {"value": 70, "formula": "budget - min_cost"}})
    import hwcopilot.services.calc  # noqa: F401
    assert Gate(g).submit(p).ok
    Gate(g).submit(Patch("user", g.rev, rationale="사용자 변경").update("REQ-001", target=0.8))
    return g


def test_research_log_marks_student_and_resolves_ids():
    g = project()
    log = docs.research_log(g)
    assert "Requirement REQ-001 추가" in log
    assert "✍ **학생(사용자)**" in log and "REQ-001.target = 0.8" in log
    assert "계산: calc.budget_slack → 70" in log
    assert "## 학생 메모" in log
    assert any(e["student"] for e in docs.log_entries(g))


def test_ai_usage_lists_calls_entities_and_redacts():
    g = project()
    g.ai_log.append({"engine": "E1", "model": "claude-opus-5-5", "time": "2026-11-29T10:00:00",
                     "system": "s", "prompt": "제 이메일은 kim@example.com, 전화 010-1234-5678 입니다",
                     "response": "{}", "request_id": "req_1"})
    p = Patch("E2", g.rev, rationale="AI 블록 제안", ai_generated=True)
    p.add_node({"type": "FunctionBlock", "role": "sensor", "spec": {}})
    Gate(g).submit(p)
    Gate(g).submit(Patch("E2", g.rev, ai_generated=True).add_node({"type": "Requirement", "text": "x"}))  # 반려
    u = docs.ai_usage(g)
    a = u["activities"][0]
    assert "[이메일]" in a["prompt"] and "[전화번호]" in a["prompt"] and "kim@" not in a["prompt"]
    assert a["element"] == "질문 생성·요구사항 초안"
    assert u["entities"][0]["id"] == "BLK-001"
    assert u["ai_proposals_rejected"]["count"] == 1
    md = docs.ai_usage_md(g)
    assert "claude-opus-5-5" in md and "BLK-001" in md and "societyforscience.org" in md
    json.loads(docs.build_all(g)["ai_usage.json"])


def test_no_ai_usage_is_stated():
    md = docs.ai_usage_md(project())
    assert "생성형 AI 를 사용하지 않았습니다" in md


def test_report_skeleton_has_no_prose_for_student_sections():
    g = project()
    sk = docs.report_skeleton(g)
    assert "## 7. 결론" in sk and "이 사이트는 이 부분의 문장을 만들지 않습니다" in sk
    assert "| REQ-001 | 속도 | 0.8 m/s | 0.1 |" in sk          # 사실 표는 그래프에서
    assert "부록 B. 이해 확인 질문" in sk and "제출 체크리스트" in sk


def test_checklist_reacts_to_safety_confirmation():
    g = project()
    Gate(g).submit(Patch("E3", g.rev).add_node({"type": "PartInstance", "block": "BLK-001", "qty": 1,
                                                "role": "power_source", "name": "LiPo",
                                                "snapshot": {"tags": {"chemistry": "lipo"}}}))
    SafetyEngine(g).run(Task("check"))
    c = {x["id"]: x for x in docs.checklist(g)}
    assert c["safety"]["done"] is False and c["independence"]["done"] is True
    iss = next(n for n in g.by_type("Issue") if n.get("key") == "safety:lithium_battery")
    assert safety.confirm(g, iss["id"], by="김교사", role="지도교사").ok
    assert {x["id"]: x for x in docs.checklist(g)}["safety"]["done"] is True


def test_repro_package_and_export(tmp_path):
    g = project()
    ref = artifacts.store().put("solid bracket", "bracket.stl", "stl")
    Gate(g).submit(Patch("E3", g.rev).add_node({"type": "PartInstance", "block": "BLK-001", "qty": 2,
                                                "name": "모터", "catalog_id": "cat:motor/x", "verified": "rule",
                                                "offer": {"seller": "가게", "price_krw": [1000, 2000]}}))
    Gate(g).submit(Patch("E5", g.rev).add_node({"type": "Net", "name": "GND", "cls": "ground",
                                                "members": ["PRT-001.GND"], "wire": {"color": "black"}}))
    Gate(g).submit(Patch("E6", g.rev).add_node({"type": "CadSource", "template": "bracket", "params": {},
                                                "files": [ref]}))
    m = docs.repro_manifest(g)
    assert m["state_hash"] == g.state_hash() and m["artifacts"][0]["sha256"] == ref["sha256"]
    rows = list(csv.reader(io.StringIO(docs.bom_csv(g))))
    assert rows[0][0] == "id" and rows[1][:3] == ["PRT-001", "모터", "2"]
    assert "GND,ground" in docs.wiring_csv(g)
    written = docs.export(g, tmp_path)
    names = {p.relative_to(tmp_path).as_posix() for p in written}
    assert {"research_log.md", "ai_usage.md", "report_skeleton.md", "repro/bom.csv",
            "repro/files/CAD-001/bracket.stl"} <= names            # 노드별 폴더 (같은 이름 파일이 덮어쓰지 않게)
    assert (tmp_path / "repro" / "files" / "CAD-001" / "bracket.stl").read_text() == "solid bracket"


def test_export_keeps_same_named_files_apart(tmp_path):
    g = project()
    a = artifacts.store().put('{"a": 1}', "diagram.json", "json")
    b = artifacts.store().put('{"b": 2}', "diagram.json", "json")
    for ref in (a, b):
        Gate(g).submit(Patch("E10", g.rev).add_node({"type": "CodeArtifact", "board": "x",
                                                     "files": [{**ref, "path": "t/diagram.json"}]}))
    Gate(g).submit(Patch("E10", g.rev).add_node({"type": "CodeArtifact", "board": "x",
                                                 "files": [{**a, "name": "evil", "path": "../../escape.txt"}]}))
    written = {p.relative_to(tmp_path).as_posix() for p in docs.export(g, tmp_path)}
    assert {"repro/files/COD-001/t/diagram.json", "repro/files/COD-002/t/diagram.json"} <= written
    assert not (tmp_path.parent / "escape.txt").exists()


def test_engine_reports_without_writing():
    g = project()
    rev = g.rev
    r = DocsEngine(g).run(Task("draft"))
    assert r.status == "ok" and g.rev == rev and "체크리스트 자동 판정" in r.message
