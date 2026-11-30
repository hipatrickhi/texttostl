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
