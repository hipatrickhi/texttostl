"""설계자 단계 (지시 2): E3 순수 함수, 설계 도구, DesignDraft, run_tools, E15, E2·E3 의 초안 사용.

실제 API 는 부르지 않는다. 가짜 모델·가짜 client 로만 시험한다.
"""
from hwcopilot.engines.e0_orchestrator import Orchestrator
from hwcopilot.engines.e3_parts import build_selection, sizing_context
from hwcopilot.graph import ProjectGraph
from hwcopilot.services import catalog

TODAY = {"today": "2026-11-29"}
ROVER = "바퀴 4개 달린 탐사 로버, 경사 10도를 오르고 30분 주행"


def run(brief, llm=None, profile=None):
    g = ProjectGraph()
    o = Orchestrator(g, llm) if llm else Orchestrator(g)
    o.start(brief, {**TODAY, **(profile or {})})
    return g


# ---------------------------------------------------------------- 2-A E3 순수 함수
def test_build_selection_matches_engine():
    g = run(ROVER)
    req = {r["metric"]: r for r in g.by_type("Requirement")}
    blocks = {b["role"]: b for b in g.by_type("FunctionBlock")}
    insts = {p["role"]: p for p in g.by_type("PartInstance") if p.get("catalog_id")}
    assert {"drive_motor", "motor_driver", "power_source"} <= set(insts)
    ctx = sizing_context(req, blocks)
    assert "drive" in ctx and ctx["calcs"]
    combo = {r: catalog.get(p["catalog_id"]) for r, p in insts.items()}
    sel = build_selection(combo, blocks, ctx)
    assert {r: x["qty"] for r, x in sel.items()} == {r: p["qty"] for r, p in insts.items()}


# ---------------------------------------------------------------- 2-B 설계 도구
import json  # noqa: E402

from hwcopilot.services import design_tools as dt  # noqa: E402

ROVER_PARTS = [{"role": "controller", "catalog_id": "cat:mcu/arduino_uno_r3"},
               {"role": "drive_motor", "catalog_id": "cat:motor/jga25_370_12v_170", "qty": 4},
               {"role": "power_source", "catalog_id": "cat:batt/lipo_3s_2200"}]


def test_tools_json_serializable():
    assert set(dt.HANDLERS) == {t["name"] for t in dt.TOOLS}
    calls = {
        "catalog_search": {"role": "motor_driver"},
        "catalog_get": {"id": "cat:driver/l298n_module"},
        "size": {"name": "drive_requirements", "inputs": {"mass_kg": 1.5, "speed_mps": 0.3, "incline_deg": 10,
                                                          "n_motors": 4}},
        "check_power": {"parts": ROVER_PARTS + [{"role": "motor_driver", "catalog_id": "cat:driver/l298n_module"}],
                        "requirements": {"mass": 1.5, "runtime": 30}},
        "check_compat": {"parts": ROVER_PARTS + [{"role": "motor_driver", "catalog_id": "cat:driver/l298n_module"}]},
        "completeness": {"roles": ["controller", "drive_motor"]},
        "compute_tier": {"fps": 5},
    }
    for name, fn in dt.HANDLERS.items():
        out = fn(calls[name])
        assert "error" not in out, (name, out)
        json.dumps(out, ensure_ascii=False)
    assert dt.catalog_search({"role": "motor_driver"})["parts"][0].keys() >= {"id", "specs", "price_krw"}
    assert "offers" not in dt.catalog_get({"id": "cat:driver/l298n_module"})
    assert {m["role"] for m in dt.completeness({"roles": ["controller", "drive_motor"]})["missing"]} >= {"motor_driver"}


def test_check_compat_flags_bad_driver():
    # 3S 리포(최대 12.6 V)는 DRV8833 (모터 전원 최대 10.8 V) 범위를 넘는다
    bad = dt.check_compat({"parts": ROVER_PARTS + [{"role": "motor_driver",
                                                     "catalog_id": "cat:driver/drv8833_module"}]})
    assert bad["ok"] is False
    assert any(i["rule"] == "CMP-DRV-VM" and i["severity"] == "error" for i in bad["issues"])
    power = dt.check_power({"parts": ROVER_PARTS + [{"role": "motor_driver",
                                                      "catalog_id": "cat:driver/drv8833_module"}]})
    assert any(i["rule"] == "CMP-DRV-VM" for i in power["issues"]) and "i_peak_a" in power["derived"]
    good = dt.check_compat({"parts": ROVER_PARTS + [{"role": "motor_driver",
                                                      "catalog_id": "cat:driver/l298n_module"}]})
    assert not any(i["rule"] == "CMP-DRV-VM" for i in good["issues"])
    assert good["qty"]["motor_driver"] == 2   # 모터 4개 / 2채널


def test_unknown_part_error():
    assert "error" in dt.catalog_get({"id": "cat:nope"})
    assert "error" in dt.check_compat({"parts": [{"role": "controller", "catalog_id": "cat:nope"}]})
    assert "error" in dt.size({"name": "rm_rf", "inputs": {}})
    assert "error" in dt.size({"name": "drive_requirements", "inputs": {"bogus": 1}})
    assert "error" in dt.catalog_search({})
    assert "error" in dt.compute_tier({"fps": 0})


def test_handlers_never_raise_on_bad_types():
    bad_inputs = [{}, {"role": 3}, {"id": None}, {"name": 5, "inputs": "x"}, {"parts": "abc"},
                  {"parts": [{"role": "controller", "catalog_id": "cat:mcu/arduino_uno_r3", "qty": "many"}]},
                  {"parts": {"a": 1}, "requirements": [1, 2]}, {"parts": [5, "x"]}, {"roles": "controller"},
                  {"roles": {"a": 1}, "pack_id": 7}, {"fps": "fast"}, {"fps": [1]}, {"tags": "x", "role": "servo"}]
    for name, fn in dt.HANDLERS.items():
        for args in bad_inputs + ["not a dict", None]:
            out = fn(args)
            assert isinstance(out, dict), (name, args)
            json.dumps(out, ensure_ascii=False)


# ---------------------------------------------------------------- 2-D DesignDraft 노드
from hwcopilot.engines.e13_verify import Gate  # noqa: E402
from hwcopilot.graph import Patch, build_view  # noqa: E402

DRAFT = {"type": "DesignDraft", "functions": [], "parts": [], "key_connections": [], "open_risks": [],
         "blocks": [{"role": "drive_motor", "name": "구동 모터", "why": "바퀴 구동"}], "input_hash": "x"}


def test_gate_accepts_draft_from_e15_rejects_e2():
    g = ProjectGraph()
    ok = Gate(g).submit(Patch("E15", g.rev).add_node(dict(DRAFT)))
    assert ok.ok, ok.errors_text()
    assert g.by_type("DesignDraft")[0]["id"] == "DRF-001"
    bad = Gate(g).submit(Patch("E2", g.rev).add_node(dict(DRAFT)))
    assert not bad.ok and any(i["rule_id"] == "G-003" for i in bad.issues)
    nodes = build_view(g, "design")["nodes"]
    assert any(n["type"] == "DesignDraft" for n in (nodes.values() if isinstance(nodes, dict) else nodes))


# ---------------------------------------------------------------- 2-C run_tools (가짜 client)
from types import SimpleNamespace as NS  # noqa: E402

import pytest  # noqa: E402

from hwcopilot.llm import LLM  # noqa: E402

FINAL_SCHEMA = {"type": "object", "properties": {"blocks": {"type": "array"}}, "required": ["blocks"],
                "additionalProperties": False}


def tool_use(i, name, args):
    return NS(type="tool_use", id=f"tu_{i}", name=name, input=args)


def reply(stop, *blocks, text=None):
    content = list(blocks) + ([NS(type="text", text=text)] if text is not None else [])
    return NS(stop_reason=stop, content=content, usage=NS(input_tokens=100, output_tokens=20), _request_id="req_x")


class FakeClient:
    """beta.messages.create 를 흉내 낸다. replies 를 순서대로 돌려주고(예외면 던짐) 받은 요청을 남긴다."""

    def __init__(self, replies, sleep=0.0):
        self.replies, self.requests, self.sleep = list(replies), [], sleep
        self.beta = NS(messages=NS(create=self.create))

    def create(self, **params):
        import copy
        self.requests.append(copy.deepcopy(params))
        if self.sleep:
            import time
            time.sleep(self.sleep)
        r = self.replies.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


def fake_llm(replies, **kw):
    pytest.importorskip("anthropic")
    m = LLM(enabled=False)
    m.enabled, m._client = True, FakeClient(replies, **kw)
    return m


def recorder(calls):
    def make(name):
        def h(args):
            calls.append(name)
            return {"tool": name, "args": args}
        return h
    return {n: make(n) for n in dt.HANDLERS}


def bad_request(msg):
    import anthropic
    import httpx2
    resp = httpx2.Response(400, request=httpx2.Request("POST", "https://gw.example/v1/messages"))
    return anthropic.BadRequestError(msg, response=resp, body=None)


def test_run_tools_two_calls_then_final():
    m = fake_llm([
        reply("tool_use", tool_use(1, "catalog_search", {"role": "motor_driver"})),
        reply("tool_use", tool_use(2, "check_power", {"parts": []})),
        reply("end_turn", text="다 봤어요"),
        reply("end_turn", text='{"blocks": [{"role": "drive_motor"}]}'),
    ])
    calls, log = [], []
    out = m.run_tools(system="s", prompt="p", tools=dt.TOOLS, handlers=recorder(calls), final_schema=FINAL_SCHEMA,
                      engine="E15", log=log)
    assert out == {"blocks": [{"role": "drive_motor"}]}
    assert calls == ["catalog_search", "check_power"]
    reqs = m._client.requests
    assert len(reqs) == 4
    calls_log = [e for e in log if "kind" not in e]
    turns_log = [e for e in log if e.get("kind") == "tool_turn"]
    assert len(calls_log) == len(reqs) and len(turns_log) == len(calls)   # 요청 수 = 기록, 핸들러 수 = tool_turn
    assert all("error" not in e for e in calls_log) and calls_log[0]["prompt"] == "p" and "prompt" not in calls_log[1]
    assert calls_log[0]["tokens"] == {"input": 100, "output": 20}
    # 도구 턴은 format 없이, 마지막 턴만 tool_choice none + format
    assert all("format" not in r["output_config"] for r in reqs[:3])
    assert reqs[3]["tool_choice"] == {"type": "none"} and reqs[3]["output_config"]["format"]["schema"] == FINAL_SCHEMA
    # 두 번째 요청에 첫 도구 결과가 tool_result 로 실려 있다
    second = reqs[1]["messages"]
    assert len(second) == 3 and second[1]["role"] == "assistant" and second[2]["content"][0]["type"] == "tool_result"
    assert second[2]["content"][0]["tool_use_id"] == "tu_1"


def test_run_tools_gateway_400_returns_none(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://gw.example/v1")
    m = fake_llm([bad_request("tools are not supported by this gateway")] * 2)   # 1차 + fallbacks 뺀 재시도
    log = []
    out = m.run_tools(system="s", prompt="p", tools=dt.TOOLS, handlers=dt.HANDLERS, final_schema=FINAL_SCHEMA,
                      engine="E15", log=log)
    assert out is None
    assert m._server_fallback is True              # tools 거부를 fallbacks 탓으로 오인하지 않는다
    assert [e for e in log if "kind" not in e][0]["error"].startswith("400")


def test_fallbacks_off_only_when_retry_succeeds(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://gw.example/v1")
    m = fake_llm([bad_request("unknown parameter"), reply("end_turn", text='{"ok": true}')])
    out = m.json(system="s", prompt="p", schema={"type": "object"}, engine="E1", log=[])
    assert out == {"ok": True} and m._server_fallback is False
    assert "fallbacks" in m._client.requests[0] and "fallbacks" not in m._client.requests[1]


def test_fallbacks_kept_when_retry_also_fails(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://gw.example/v1")
    m = fake_llm([bad_request("tools not supported"), bad_request("tools not supported")])
    log = []
    out = m.json(system="s", prompt="p", schema={"type": "object"}, engine="E1", log=log)
    assert out is None and m._server_fallback is True and log[-1]["error"].startswith("400")
    assert len(m._client.requests) == 2


def test_run_tools_deadline():
    m = fake_llm([reply("tool_use", tool_use(1, "catalog_search", {"role": "servo"}))] * 5, sleep=0.3)
    log = []
    out = m.run_tools(system="s", prompt="p", tools=dt.TOOLS, handlers=dt.HANDLERS, final_schema=FINAL_SCHEMA,
                      engine="E15", log=log, deadline_s=1.5)
    assert out is None
    assert len(m._client.requests) < 5
    assert any(e.get("kind") == "skipped" for e in log)
    assert all(r["timeout"] <= 1.5 for r in m._client.requests)


def test_run_tools_max_turns():
    m = fake_llm([reply("tool_use", tool_use(i, "catalog_search", {"role": "servo"})) for i in range(3)]
                 + [reply("end_turn", text='{"blocks": []}')])
    calls = []
    out = m.run_tools(system="s", prompt="p", tools=dt.TOOLS, handlers=recorder(calls), final_schema=FINAL_SCHEMA,
                      engine="E15", log=[], max_turns=3)
    assert out == {"blocks": []} and len(calls) == 3
    last = m._client.requests[-1]
    assert last["tool_choice"] == {"type": "none"} and len(m._client.requests) == 4
    assert last["messages"][-1]["content"][-1]["type"] == "text"   # 결과 뒤에 최종 요청 문장


def test_run_tools_refusal_and_bad_json():
    m = fake_llm([reply("refusal")])
    log = []
    assert m.run_tools(system="s", prompt="p", tools=dt.TOOLS, handlers=dt.HANDLERS, final_schema=FINAL_SCHEMA,
                       engine="E15", log=log) is None
    assert log[-1]["error"] == "refusal"
    m = fake_llm([reply("end_turn", text="ok"), reply("end_turn", text="not json")])
    log = []
    assert m.run_tools(system="s", prompt="p", tools=dt.TOOLS, handlers=dt.HANDLERS, final_schema=FINAL_SCHEMA,
                       engine="E15", log=log) is None
    assert log[-1]["error"] == "bad_json"


# ---------------------------------------------------------------- 2-E E15 설계자
from hwcopilot.engines import e0_orchestrator as e0  # noqa: E402
from hwcopilot.engines.base import Task  # noqa: E402
from hwcopilot.engines.e15_designer import DesignerEngine, clean_draft  # noqa: E402

ROVER_DRAFT = {
    "reasoning": "4륜 구동, 3S 리포, 2채널 드라이버 2개",
    "functions": [{"id": "F1", "name": "주행", "requirement": "speed"}],
    "blocks": [{"role": "controller", "name": "제어 보드", "why": "전체 제어"},
               {"role": "drive_motor", "name": "구동 모터", "why": "바퀴 4개"},
               {"role": "motor_driver", "name": "모터 드라이버", "why": "모터 전류"},
               {"role": "power_source", "name": "배터리", "why": "30분 주행"}],
    "parts": [{"block_role": "drive_motor", "catalog_id": "cat:motor/jga25_370_12v_170", "proposal": None,
               "why": "경사 토크 여유", "alternatives_rejected": ["TT 모터: 토크 부족"]},
              {"block_role": "motor_driver", "catalog_id": "cat:driver/l298n_module", "proposal": None,
               "why": "12 V 범위", "alternatives_rejected": []}],
    "key_connections": [{"from_role": "power_source", "to_role": "motor_driver", "kind": "power", "why": "모터 전원"}],
    "open_risks": ["바퀴 지름 미정"],
}


class DesignerFakeLLM:
    """도구 호출을 아는 가짜 모델. json 은 답하지 않고(규칙 경로), run_tools 는 도구 2번을 실제로 부른 뒤 초안을 낸다."""

    def __init__(self, draft=ROVER_DRAFT, fail=False):
        self.draft, self.fail, self.calls, self.tool_outputs = draft, fail, 0, []

    def available(self):
        return True

    def json(self, **kw):
        return None

    def run_tools(self, *, handlers, engine, log=None, **kw):
        self.calls += 1
        self.tool_outputs.append(handlers["catalog_search"]({"role": "motor_driver"}))
        self.tool_outputs.append(handlers["check_power"]({"parts": ROVER_PARTS + [
            {"role": "motor_driver", "catalog_id": "cat:driver/l298n_module"}]}))
        if log is not None:
            log.append({"engine": engine, "turn": 0, "response": "{}"})
        return None if self.fail else json.loads(json.dumps(self.draft))


class OldFakeLLM:
    """run_tools 가 없는 옛 가짜 모델 (다른 시험 파일들의 형식)."""

    def available(self):
        return True

    def json(self, **kw):
        return None


def designs(g):
    return ({b["role"] for b in g.by_type("FunctionBlock")},
            {(p["role"], p.get("catalog_id")) for p in g.by_type("PartInstance")})


def test_designer_saves_draft():
    fake = DesignerFakeLLM()
    g = ProjectGraph()
    o = Orchestrator(g, fake)
    res = {r.engine: r for r in o.start(ROVER, dict(TODAY))}
    assert res["E15"].status == "ok", res["E15"].message
    assert fake.calls == 1 and all("error" not in t for t in fake.tool_outputs)
    d = g.by_type("DesignDraft")[0]
    assert d["owner"] == "E15" and d["verified"] == "ai_estimate" and d["input_hash"]
    assert [b["role"] for b in d["blocks"]] == ["controller", "drive_motor", "motor_driver", "power_source"]
    assert d["parts"][0]["catalog_id"] == "cat:motor/jga25_370_12v_170"
    # 입력이 같으면 다시 부르지 않는다
    again = DesignerEngine(g, fake).run(Task("recheck"))
    assert again.status == "ok" and fake.calls == 1
    # 단계 상태: E15 가 돌았으면 보인다
    arch = next(s for s in o.status()["stages"] if s["stage"] == "architecture")
    assert arch["engines"] == ["E15", "E2"]


def test_designer_failure_is_rule_path():
    fake = DesignerFakeLLM(fail=True)
    g = ProjectGraph()
    res = {r.engine: r for r in Orchestrator(g, fake).start(ROVER, dict(TODAY))}
    assert res["E15"].status == "ok" and "규칙 경로" in res["E15"].message and not g.by_type("DesignDraft")


def test_old_fakellm_skips():
    g = ProjectGraph()
    o = Orchestrator(g, OldFakeLLM())
    res = {r.engine: r for r in o.start(ROVER, dict(TODAY))}
    assert res["E15"].status == "skipped" and not g.by_type("DesignDraft")
    arch = next(s for s in o.status()["stages"] if s["stage"] == "architecture")
    assert arch["engines"] == ["E2"] and arch["states"] == ["완료"]


def test_clean_draft_drops_bad_items():
    raw = dict(ROVER_DRAFT, blocks=ROVER_DRAFT["blocks"] + [{"role": "Bad Role!", "name": "x", "why": ""},
                                                            {"role": "drive-motor", "name": "중복", "why": ""}],
               parts=ROVER_DRAFT["parts"] + [{"block_role": "servo", "catalog_id": None, "proposal": None,
                                              "why": "", "alternatives_rejected": []},
                                             {"block_role": "controller", "catalog_id": "cat:nope", "proposal": None,
                                              "why": "", "alternatives_rejected": []}])
    d, dropped = clean_draft(raw)
    assert [b["role"] for b in d["blocks"]] == ["controller", "drive_motor", "motor_driver", "power_source"]
    assert len(d["parts"]) == 2 and len(dropped) == 4


BRIEFS = [ROVER, "온도와 습도를 기록하는 측정 장치, 예산 5만원", "서보 3개짜리 로봇 팔, 물건 100 g 들기", "자동 물주기 화분"]


@pytest.mark.parametrize("brief", BRIEFS)
def test_ai_off_identical(monkeypatch, brief):
    """가장 중요한 안전망: AI 가 꺼져 있으면 E15 가 있을 때와 없을 때 설계가 같다."""
    with_e15 = run(brief)
    assert not with_e15.by_type("DesignDraft")
    monkeypatch.setattr(e0, "ENGINE_MODULES", {k: v for k, v in e0.ENGINE_MODULES.items() if k != "E15"})
    monkeypatch.setattr(e0, "STAGES", [(s, label, [e for e in es if e != "E15"]) for s, label, es in e0.STAGES])
    without = run(brief)
    assert designs(with_e15) == designs(without)
    assert with_e15.rev == without.rev


def test_status_hides_skipped_designer():
    g = ProjectGraph()
    o = Orchestrator(g)   # AI 꺼짐
    res = {r.engine: r for r in o.start(ROVER, dict(TODAY))}
    assert res["E15"].status == "skipped"
    arch = next(s for s in o.status()["stages"] if s["stage"] == "architecture")
    assert arch["engines"] == ["E2"] and arch["states"] == ["완료"]
    # 저장된 그래프로 새 Orchestrator 를 만들어도 같다 (CLI)
    arch2 = next(s for s in Orchestrator(g).status()["stages"] if s["stage"] == "architecture")
    assert arch2["engines"] == ["E2"]


class RefusingClient(FakeClient):
    """모든 요청을 거절하는 client (AI 는 켜져 있지만 전부 실패)."""

    def create(self, **params):
        self.requests.append(params)
        return reply("refusal")


def test_failed_designer_listed_in_ai_failed():
    pytest.importorskip("anthropic")
    m = LLM(enabled=False)
    m.enabled, m._client = True, RefusingClient([])
    g = ProjectGraph()
    o = Orchestrator(g, m)
    res = {r.engine: r for r in o.start(ROVER, dict(TODAY))}
    assert res["E15"].status == "ok" and not g.by_type("DesignDraft")
    e15 = [e for e in g.ai_log if e.get("engine") == "E15"]
    assert e15 and all("kind" not in e and e.get("error") == "refusal" for e in e15)   # main entry_outcome: failed
    arch = next(s for s in o.status()["stages"] if s["stage"] == "architecture")
    assert arch["engines"] == ["E15", "E2"] and arch["states"] == ["완료", "완료"]
    assert designs(g) == designs(run(ROVER))   # 실패하면 규칙 경로와 같은 설계


# ---------------------------------------------------------------- 2-F E2 가 초안 사용
from hwcopilot.engines.e2_architecture import ArchitectureEngine  # noqa: E402


def inject_draft(g, draft):
    node = {"type": "DesignDraft", **clean_draft(draft)[0], "input_hash": "test", "verified": "ai_estimate"}
    res = Gate(g).submit(Patch("E15", g.rev).add_node(node))
    assert res.ok, res.errors_text()


class CountingLLM(OldFakeLLM):
    def __init__(self):
        self.json_engines = []

    def json(self, *, engine, **kw):
        self.json_engines.append(engine)
        return None


def test_e2_uses_draft():
    g = run(ROVER)
    pattern = {b["role"]: b for b in g.by_type("FunctionBlock")}
    draft = dict(ROVER_DRAFT, blocks=[b for b in ROVER_DRAFT["blocks"] if b["role"] != "motor_driver"]
                 + [{"role": "sensor_distance", "name": "거리 센서", "why": "장애물 피하기"}],
                 parts=[x for x in ROVER_DRAFT["parts"] if x["block_role"] != "motor_driver"])
    inject_draft(g, draft)
    llm = CountingLLM()
    r = ArchitectureEngine(g, llm).run(Task("recheck"))
    assert r.status == "ok", r.message
    blocks = {b["role"]: b for b in g.by_type("FunctionBlock")}
    for role in ("controller", "drive_motor", "power_source", "sensor_distance"):
        assert blocks[role]["origin"] == "designer" and blocks[role]["verified"] == "ai_estimate", role
    assert blocks["sensor_distance"]["why"] == "장애물 피하기"
    assert blocks["drive_motor"]["spec"].get("qty") == pattern["drive_motor"]["spec"].get("qty")   # 패턴 사양 상속
    assert blocks["motor_driver"]["origin"] == "completeness_rule"   # 초안에 빠진 보조 블록은 규칙이 채움
    assert "E2" not in llm.json_engines                               # 초안이 있으면 AI 블록 제안 생략


def test_e2_without_draft_unchanged():
    g = run(ROVER)
    before = {b["role"]: (b["origin"], b["spec"]) for b in g.by_type("FunctionBlock")}
    ArchitectureEngine(g).run(Task("recheck"))
    assert {b["role"]: (b["origin"], b["spec"]) for b in g.by_type("FunctionBlock")} == before


# ---------------------------------------------------------------- 2-G E3 가 초안 부품 우선
from hwcopilot.engines.e3_parts import PartsEngine  # noqa: E402


def draft_with_parts(parts):
    roles = {"controller", "drive_motor", "motor_driver", "power_source", "chassis", "power_regulation",
             "power_protection"}
    return dict(ROVER_DRAFT, blocks=[{"role": r, "name": r, "why": ""} for r in sorted(roles)],
                parts=[{"block_role": r, "catalog_id": c, "proposal": None, "why": f"{r} 이유",
                        "alternatives_rejected": []} for r, c in parts.items()])


def chosen(g):
    return {p["role"]: p.get("catalog_id") for p in g.by_type("PartInstance")}


def spec_of(g, role):
    return next(s for s in g.by_type("PartSpec") if s["role"] == role)


def test_e3_keeps_compatible_draft_part():
    g = run(ROVER)
    base = chosen(g)
    want = {"drive_motor": "cat:motor/jga25_370_12v_300", "motor_driver": "cat:driver/tb6612fng_module",
            "power_source": "cat:batt/lipo_3s_2200"}
    assert any(base[r] != c for r, c in want.items())
    inject_draft(g, draft_with_parts(want))
    r = PartsEngine(g).run(Task("recheck"))
    assert r.status == "ok", r.message
    got = chosen(g)
    assert all(got[role] == c for role, c in want.items()), got
    assert spec_of(g, "motor_driver")["designer"]["kept"] is True
    assert spec_of(g, "motor_driver")["valid_combo"] is True
    assert any("초안 선택 유지(motor_driver)" in (d.get("why") or "") for d in g.by_type("Decision"))
    # 저예산·고성능 대안은 그대로 남는다
    tiers = {o["tier"] for o in spec_of(g, "drive_motor")["options"]}
    assert tiers == {"recommended", "budget", "performance"}


def test_e3_overrides_bad_draft_with_reason():
    g = run(ROVER)
    bad = {"motor_driver": "cat:driver/drv8833_module", "power_source": "cat:batt/lipo_3s_2200"}
    assert dt.check_compat({"parts": [{"role": r, "catalog_id": c} for r, c in bad.items()]
                            + [{"role": "drive_motor", "catalog_id": "cat:motor/tt_1_48", "qty": 2}]})["ok"] is False
    inject_draft(g, draft_with_parts(bad))
    r = PartsEngine(g).run(Task("recheck"))
    assert r.status == "ok", r.message
    got = chosen(g)
    assert (got["motor_driver"], got["power_source"]) != (bad["motor_driver"], bad["power_source"])
    note = spec_of(g, "motor_driver")["designer"]
    assert note["kept"] is False and "초안과 다르게 고른 이유(motor_driver)" in note["note"]
    assert "CMP-" in note["note"]
    assert any("초안과 다르게 고른 이유" in (d.get("why") or "") for d in g.by_type("Decision"))
    assert spec_of(g, "motor_driver")["valid_combo"] is True


def test_user_lock_beats_draft():
    from hwcopilot.graph import Patch as P
    g = run(ROVER)
    drv = next(p for p in g.by_type("PartInstance") if p["role"] == "motor_driver")
    Gate(g).submit(P("user", g.rev).add_node({"type": "Decision", "what": "고정", "why": "사용자"})
                   .update(drv["id"], locked_fields=["catalog_id"]))
    inject_draft(g, draft_with_parts({"motor_driver": "cat:driver/tb6612fng_module"}))
    PartsEngine(g).run(Task("recheck"))
    assert chosen(g)["motor_driver"] == drv["catalog_id"]
    assert "designer" not in spec_of(g, "motor_driver")
