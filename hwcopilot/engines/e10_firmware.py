"""E10 펌웨어·AI 모델 — 단계별 시험 코드, 앱 뼈대, 측정 시험 기록.

AI가 맡는 부분 : 앱 loop() 초안 (선택, HWCOPILOT_USE_AI=1). 시험 코드는 AI 가 쓰지 않는다.
                AI 초안에는 모델·날짜·프롬프트 기록 위치 주석을 자동으로 붙인다 (ISEF 생성형 AI 표시).
일반 코드     : 핀맵 주입(E5 Net.mcu_pin → #define), 버스별 시험 템플릿 조립, 빌드 프로필(sketch.yaml·
               platformio.ini) 버전 고정, 정적 검사, 컴파일 검사(arduino-cli·PlatformIO 가 있을 때만),
               직렬 로그 판독 (services/firmware.py), 추가 정적 검사 (services/fw_check.py),
               단계별 Wokwi 시뮬레이션 회로 (services/wokwi.py, 지원 부품만),
               카메라 인식 프로젝트의 모델 학습·배포 안내와 추론 시간·정확도 측정 시험 (services/ml_guide.py)

쓰는 노드: Test, CodeArtifact          연결: Test -verifies-> 대상(부품 PartInstance 또는 요구사항 Requirement)
읽는 계약 필드: Net.members·mcu_pin·mcu_fn·protocol (E5), Binding (E5, 어댑터), PartInstance.catalog_id·qty·snapshot (E3),
               Step.key·kind·test{name,expect}·verify (E9)
쓰는 계약 필드: Test.result (E11 이 읽음 — 비워 두고 보드 로그·사용자가 채운다), Test.expected (E9 기대 줄과 같음)

Test 필드: key(Step.key), name, step(Step ID), target, method("serial"|"measure"), procedure, expected,
           code(CodeArtifact ID 또는 None), template, baud, quantity·unit·repeat(측정 시험), note, simulation,
           result: None 또는 측정 항목 목록 [{"quantity","unit","condition","values","n_samples"?,"calibrated"?}]
                   — 기록할 때마다 (quantity, unit, condition) 이 같으면 values 를 이어 붙인다 (E11 반복·조건 비교),
           passed(마지막 직렬 판정 True|False|None), judgement{found,missing,fails,diagnosis}, last_log, records(기록 횟수)
CodeArtifact 필드: key("code:<Step.key>" 또는 "app"), board(catalog_id), files([{path, format, sha256, bytes}] —
           내용은 산출물 저장소), libs([{name, version, header}]), platform, fqbn, template, lint{ok, problems},
           compile_ok(True|False|None), compile_tool, compile_note, ai(bool)

작업 종류
  draft / recheck / inputs_changed / change_request : 전부 다시 만든다 (recomputes_all). 내용이 같으면 그래프도 그대로.
  record : Task("record", constraints={"test": ID|key|Step ID, "log": 직렬 출력, "condition"?, "n_samples"?}
           또는 {"test", "result": 측정 항목 dict|목록}) → passed·judgement 를 갱신하고 측정값은 Test.result 에 모은다.

결정 사항 (근거: 조사 보고서 '컴파일 관문은 두 개의 빌드 엔진으로 덮고, 시험 코드는 템플릿에서 조립한다' 절)
  1. 시험 코드는 템플릿 + 핀맵. 단계마다 스케치 폴더 하나 (arduino-cli 는 폴더 이름 = .ino 이름).
  2. 결과 줄은 몇 초마다 다시 찍는다 (직렬 창을 늦게 열거나 Pico 처럼 창을 열어도 리셋되지 않는 보드).
  3. 컴파일 통과 ≠ 동작. compile_ok 는 참고일 뿐이고 통과 판정은 직렬 로그(record)로 한다.
  4. 사용자가 적은 Test.result 는 다시 계산해도 지우지 않는다. 단계가 없어져도 결과가 있는 Test 는 retired 로 남긴다.
"""
from __future__ import annotations

import re
from typing import Any

from ..ai_discard import record_discard
from ..services import artifacts
from ..services import firmware as fw
from .base import Engine, RunResult, Task

try:  # 보조 서비스 (Wokwi 시뮬레이션 회로, AI 모델 학습·배포 안내). 없으면 그 기능만 건너뛴다.
    from ..services import wokwi
except ImportError:  # pragma: no cover
    wokwi = None  # type: ignore[assignment]
try:
    from ..services import ml_guide
except ImportError:  # pragma: no cover
    ml_guide = None  # type: ignore[assignment]

_AI_SCHEMA = {
    "type": "object",
    "properties": {
        "helpers": {"type": "string"},
        "loop": {"type": "string"},
        "notes": {"type": "string"},
    },
    "required": ["helpers", "loop", "notes"],
    "additionalProperties": False,
}
_AI_SYSTEM = ("너는 고등학생 하드웨어 프로젝트의 아두이노 코드 초안을 돕는다. 핀 번호를 숫자로 쓰지 말고 pins.h 의 이름만 쓴다. "
              "setup() 은 이미 있으니 쓰지 않는다. helpers 에는 loop 가 부를 함수들을, loop 에는 loop() 본문만 쓴다. "
              "모터·프로펠러는 처음 3초 동안 돌리지 않는다. 학생이 읽고 고칠 수 있게 짧고 주석을 단다.")


class FirmwareEngine(Engine):
    code = "E10"
    name = "펌웨어·시험 코드"
    view = "build"
    recomputes_all = True
    inputs = ("Step", "Net", "Binding", "PartInstance")

    def run(self, task: Task) -> RunResult:
        if task.kind == "record":
            self._tool_calls, self._max_tool_calls = 0, task.max_tool_calls
            return self._record(task)
        return super().run(task)

    # ================================================================ 만들기
    def execute(self, task: Task) -> RunResult:
        g = self.graph
        if not g.by_type("Step"):
            return RunResult(self.code, "skipped", "조립 단계(Step)가 없습니다. E9 조립 지침이 먼저 필요합니다.")
        self.read_view()
        plan = self.tool("firmware.plan", fw.plan_tests, g)
        bp = plan["profile"]
        ctrl = g.nodes.get(plan["controller"] or "")
        board_name = (ctrl or {}).get("name") or plan["board"] or "?"
        sketches: dict[str, dict[str, Any]] = {}
        if bp:
            sketches = self.tool("firmware.render", self._render_tests, plan, bp, board_name)
            libs = self._union_libs(sketches)
            app_ai = self._ai_app(plan, bp, board_name, libs)
            sketches["app"] = fw.render_app(g, bp, board_name, libs, ai=app_ai)
        compiled = self.tool("firmware.compile", fw.compile_all, sketches, bp)
        ml = self.tool("ml_guide.plan", ml_guide.plan, g) if ml_guide else {"applies": False}
        return self._commit(plan, sketches, compiled, ml)

    def _render_tests(self, plan: dict[str, Any], bp: dict[str, Any], board_name: str) -> dict[str, dict[str, Any]]:
        out: dict[str, dict[str, Any]] = {}
        for t in plan["tests"]:
            if t["template"] and not t["problems"]:
                sk = fw.render_test(t, bp, board_name)
                sk["sim"] = self._wokwi(t, bp, sk)
                out[f"code:{t['key']}"] = sk
        return out

    def _wokwi(self, t: dict[str, Any], bp: dict[str, Any], sk: dict[str, Any]) -> dict[str, Any] | None:
        """services/wokwi.py (있으면): 이 단계에 연결하는 부품만 넣은 시뮬레이션 회로. 지원되면 스케치 폴더에 붙인다."""
        if wokwi is None or not t.get("target"):
            return None
        refs = [t["target"]] + ([fw.wiring.base_id(t["via"])] if t.get("via") else [])
        try:
            d = wokwi.diagram(self.graph, t["board_id"], refs)
        except Exception as e:  # noqa: BLE001 - 시뮬레이션은 보조 수단이라 실패해도 시험 코드는 만든다
            return {"supported": False, "notes": [f"Wokwi 회로 만들기 실패: {e}"], "unsupported": []}
        sim = {"supported": bool(d.get("supported")), "notes": list(d.get("notes", [])),
               "unsupported": [u.get("name") or u.get("part") if isinstance(u, dict) else u for u in d.get("unsupported", [])]}
        if sim["supported"] and d.get("files"):
            folder = sk["folder"]
            for name, text in d["files"].items():
                if name == "wokwi.toml":   # 스케치 이름·빌드 프로필을 이 폴더에 맞춘다
                    text = text.replace("build/sketch.ino", f"build/{folder}.ino").replace(
                        "--profile hwcopilot", f"--profile {bp['key']}")
                sk["files"][f"{folder}/{name}"] = text
            sim["command"] = (f"arduino-cli compile --profile {bp['key']} --output-dir {folder}/build {folder} && "
                              f"wokwi-cli {folder} --timeout 20000 --expect-text \"{t['expect'][0]}\"")
        return sim

    @staticmethod
    def _union_libs(sketches: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for sk in sketches.values():
            for lib in sk["libs"]:
                if not any(x["name"] == lib["name"] for x in out):
                    out.append(lib)
        return sorted(out, key=lambda x: x["name"])

    # ---------------------------------------------------------------- AI 앱 초안 (선택)
    def _ai_app(self, plan: dict[str, Any], bp: dict[str, Any], board_name: str,
                libs: list[dict[str, Any]]) -> dict[str, Any] | None:
        g = self.graph
        if not self.llm.available():
            return None
        ph, _rows = fw.pins_header(g, bp)
        sig = fw.render_app(g, bp, board_name, libs)["pins_sig"]
        old = next((c for c in g.by_type("CodeArtifact") if c.get("key") == "app"), None)
        if old and old.get("ai") and old.get("ai_pins_sig") == sig and old.get("ai_meta"):
            return old["ai_meta"]                 # 핀이 그대로면 예전 AI 초안을 다시 쓴다 (매번 바뀌지 않게)
        reqs = "; ".join(f"{r.get('text')} (목표 {r.get('target')} {r.get('unit')})" for r in g.by_type("Requirement"))
        brief = next((b.get("text") for b in g.by_type("Brief")), "")
        parts = "; ".join(f"{p.get('role')}: {p.get('name')}" for p in g.by_type("PartInstance"))
        prompt = (f"프로젝트: {brief}\n요구사항: {reqs}\n부품: {parts}\n보드: {board_name}\n"
                  f"pins.h:\n{ph}\n시험 코드에서 확인된 부품 사용법은 라이브러리 {', '.join(l['name'] for l in libs) or '없음'}.")
        out = self.llm.json(system=_AI_SYSTEM, prompt=prompt, schema=_AI_SCHEMA, engine=self.code, log=g.ai_log)
        if not out:
            return None
        entry = g.ai_log[-1] if g.ai_log else {}
        meta = {"helpers": out.get("helpers", ""), "loop": out.get("loop", ""), "notes": out.get("notes", ""),
                "model": entry.get("served_by") or entry.get("model", "?"), "date": (entry.get("time") or "")[:10],
                "log_index": len(g.ai_log) - 1}
        trial = fw.render_app(g, bp, board_name, libs, ai=meta)
        numeric_pin = re.search(r"#define\s+\w+\s+\d+", meta["helpers"] + meta["loop"])
        if not trial["lint"]["ok"] or numeric_pin:
            # 호출 기록(log_index) 뒤에 남기므로 log_index 는 그대로 호출 항목을 가리킨다
            record_discard(g.ai_log, self.code, {"helpers": meta["helpers"][:80], "loop": meta["loop"][:80]},
                           "핀 번호를 숫자로 #define 함" if numeric_pin
                           else f"lint 실패: {'; '.join(trial['lint'].get('problems', []))[:150]}")
            return None                           # 관문 전에 버린다: 괄호가 깨졌거나 핀 번호를 숫자로 썼다
        return meta

    # ---------------------------------------------------------------- 패치
    def _commit(self, plan: dict[str, Any], sketches: dict[str, dict[str, Any]],
                compiled: dict[str, dict[str, Any]], ml: dict[str, Any]) -> RunResult:
        g = self.graph
        bp = plan["profile"]
        store = artifacts.store()
        old_code = {c.get("key"): c for c in g.by_type("CodeArtifact")}
        old_test = {t.get("key"): t for t in g.by_type("Test")}
        p = self.new_patch("시험 코드·시험 절차 (E5 핀 배정 → 템플릿)")
        code_ref: dict[str, str] = {}
        ai_app = None

        # 1) CodeArtifact
        for i, (key, sk) in enumerate(sorted(sketches.items())):
            files = []
            for path, text in sorted(sk["files"].items()):
                fmt = path.rsplit(".", 1)[-1]
                ref = store.put(text, path.rsplit("/", 1)[-1], fmt)
                files.append({"path": path, **ref})
            c = compiled.get(key, {})
            is_ai = key == "app" and "AI 초안" in sk["files"].get("app/app.ino", "")
            node: dict[str, Any] = {
                "type": "CodeArtifact", "key": key, "board": plan["board"], "files": files,
                "libs": [{"name": x["name"], "version": x["version"], "header": x["header"]} for x in sk["libs"]],
                "platform": dict(bp["platform"]), "fqbn": bp["fqbn"], "folder": sk["folder"],
                "template": next((t["template"] for t in plan["tests"] if f"code:{t['key']}" == key), "app"),
                "lint": sk["lint"], "compile_ok": c.get("ok"), "compile_tool": c.get("tool"), "compile_note": c.get("note"),
                "ai": is_ai, "verified": "ai_estimate" if is_ai else "rule", "sim": sk.get("sim"),
            }
            if key == "app":
                node["pins"] = [{"name": r["name"], "pin": r["pin"], "src": r["src"]} for r in sk["pins"]]
                node["ai_pins_sig"] = sk["pins_sig"] if is_ai else None
                node["ai_meta"] = sk.get("ai_meta") if is_ai else None
                if is_ai:
                    ai_app = key
            code_ref[key] = self._upsert(p, old_code.get(key), node, f"$cod{i}")
        if ml.get("applies"):                       # AI 모델 학습·배포 안내 (services/ml_guide.py)
            vb = g.nodes.get(ml.get("board") or "") or {}
            ref = store.put(ml.get("markdown", ""), "ml_guide.md", "md")
            node = {"type": "CodeArtifact", "key": "ml_guide", "kind": "ml_guide",
                    "board": vb.get("catalog_id") or plan["board"], "files": [{"path": "ml/ml_guide.md", **ref}],
                    "task": ml.get("task"), "tier": ml.get("tier"), "stack": ml.get("stack", []),
                    "warnings": ml.get("warnings", []), "libs": [], "compile_ok": None,
                    "compile_note": "안내 문서 (컴파일 대상 아님)", "ai": False, "verified": "rule"}
            code_ref["ml_guide"] = self._upsert(p, old_code.get("ml_guide"), node, "$codml")
        for key, ex in old_code.items():
            if key not in code_ref and ex.get("status") != "locked":
                p.remove_node(ex["id"])

        # 2) Test
        hints = fw.part_tests()["procedure"]
        seen: set[str] = set()
        for i, t in enumerate(plan["tests"]):
            ck = f"code:{t['key']}"
            has_code = ck in code_ref
            proc = hints["serial"].format(
                profile=bp["key"] if bp else "?", board=(g.nodes.get(plan["controller"] or "") or {}).get("name", "보드"),
                baud=bp["baud"] if bp else 115200, hint=hints["hints"].get(t["template"] or "", ""),
                expect=" / ".join(t["expect"]))
            if not has_code:
                proc = "시험 코드를 자동으로 만들지 못했습니다 (" + "; ".join(t.get("problems") or []) + "). " + proc
            sim = (sketches.get(ck) or {}).get("sim") or {}
            if sim.get("supported"):
                proc += (" 부품 없이 먼저 해 보려면 Wokwi 시뮬레이션: " + sim["command"] + " ("
                         + " ".join(sim.get("notes", [])) + ")")
            node = {"type": "Test", "key": t["key"], "name": t["name"], "step": t["step"], "target": t["target"],
                    "method": "serial", "procedure": proc, "expected": t["expect"],
                    "code": code_ref.get(ck), "template": t["template"], "baud": bp["baud"] if bp else None,
                    "quantity": (t.get("quantity") or {}).get("name"), "unit": (t.get("quantity") or {}).get("unit"),
                    "simulation": bool(sim.get("supported")),
                    "note": "; ".join(t.get("problems") or []) or None, "retired": False, "verified": "rule"}
            self._upsert(p, old_test.get(t["key"]), node, f"$tst{i}", target=t["target"])
            seen.add(t["key"])
        for i, m in enumerate(ml.get("tests", []) if ml.get("applies") else []):
            node = {"type": "Test", "key": m["key"], "name": m["name"], "step": None, "target": m["target"],
                    "method": m.get("method", "measure"), "procedure": m["procedure"], "expected": m["expected"],
                    "code": code_ref.get("ml_guide"), "template": None, "baud": None, "quantity": m.get("quantity"),
                    "unit": m.get("unit"), "repeat": m.get("repeat", 1), "note": None, "retired": False, "verified": "rule"}
            self._upsert(p, old_test.get(m["key"]), node, f"$ml{i}", target=m["target"])
            seen.add(m["key"])
        for i, m in enumerate(plan["measures"]):
            proc = hints["measure"].format(action=m["action"], quantity=m["quantity"], unit=m["unit"], repeat=m["repeat"])
            node = {"type": "Test", "key": m["key"], "name": m["name"], "step": m["step"], "target": m["target"],
                    "method": "measure", "procedure": proc, "expected": m["expected"], "code": None, "template": None,
                    "baud": None, "quantity": m["quantity"], "unit": m["unit"], "repeat": m["repeat"],
                    "tool": m.get("tool"), "note": None, "retired": False, "verified": "rule"}
            self._upsert(p, old_test.get(m["key"]), node, f"$msr{i}", target=m["target"])
            seen.add(m["key"])
        for key, ex in old_test.items():
            if key in seen or ex.get("status") == "locked":
                continue
            if ex.get("result") is not None or ex.get("passed") is not None:   # 연구 기록은 지우지 않는다
                if not ex.get("retired"):
                    p.update(ex["id"], retired=True, code=None)
            else:
                p.remove_node(ex["id"])

        n_code = sum(1 for t in plan["tests"] if f"code:{t['key']}" in code_ref)
        lint_bad = [k for k, sk in sketches.items() if not sk["lint"]["ok"]]
        comp = [c.get("ok") for c in compiled.values()]
        comp_txt = ("컴파일 검사 못 함 (도구 없음)" if comp and all(c is None for c in comp) else
                    f"컴파일 통과 {comp.count(True)} · 실패 {comp.count(False)}" if comp else "코드 없음")
        n_sim = sum(1 for sk in sketches.values() if (sk.get("sim") or {}).get("supported"))
        msg = (f"직렬 시험 {len(plan['tests'])}개 (코드 {n_code}, 시뮬레이션 가능 {n_sim}) · "
               f"측정 시험 {len(plan['measures'])}개 · 보드 {plan['board'] or '없음'} · {comp_txt}"
               + (" · 앱 초안 AI" if ai_app else "")
               + (f" · AI 모델 안내 ({ml.get('task')}, 시험 {len(ml.get('tests', []))}개)" if ml.get("applies") else ""))
        problems = plan["problems"] + [f"{k}: {'; '.join(sketches[k]['lint']['problems'])}" for k in lint_bad]
        warns = sorted({w for sk in sketches.values() for w in sk["lint"].get("warnings", [])})
        if warns:
            problems += [f"경고: {w}" for w in warns]
        if p.ops:
            res = self.propose(p)
            if not res.ok:
                return RunResult(self.code, "needs_review", "관문 반려:\n" + res.errors_text(), issues=res.issues)
            revs = [res.rev] if res.rev else []
        else:
            revs, msg = [], "바뀐 것 없음 · " + msg
        if lint_bad or comp.count(False):
            return RunResult(self.code, "needs_review", msg + "\n확인 필요: " + "\n".join(problems), revs=revs)
        if problems:
            msg += " · 참고: " + " / ".join(problems)
        return RunResult(self.code, "ok", msg, revs=revs)

    def _upsert(self, p, ex: dict[str, Any] | None, node: dict[str, Any], tmp: str, target: str | None = None) -> str:
        """새 노드면 추가, 있으면 바뀐 필드만. result 와 사용자가 잠근 필드는 건드리지 않는다."""
        g = self.graph
        nid = ex["id"] if ex else tmp
        if ex is None:
            p.add_node({"id": tmp, **node, **({"result": None} if node["type"] == "Test" else {})})
        elif ex.get("status") != "locked":
            locked = set(ex.get("locked_fields", [])) | {"result"}
            changed = {f: v for f, v in node.items() if f != "type" and f not in locked and ex.get(f) != v}
            if changed:
                p.update(ex["id"], **changed)
        if target and target in g.nodes:
            want = {(nid, "verifies", target)}
            have = {e for e in g.edges if e[0] == nid and e[1] == "verifies"} if ex else set()
            for e in sorted(want - have):
                p.add_edge(*e)
            for e in sorted(have - want):
                p.remove_edge(*e)
        return nid

    # ================================================================ 결과 기록
    def _record(self, task: Task) -> RunResult:
        g = self.graph
        c = task.constraints
        tid = c.get("test") or (task.targets[0] if task.targets else None)
        t = g.nodes.get(tid or "")
        if not t or t.get("type") != "Test":
            t = next((x for x in g.by_type("Test") if tid in (x.get("key"), x.get("step"))), None)
        if not t:
            return RunResult(self.code, "needs_review", f"시험을 찾지 못했습니다: {tid}")
        if "result" in t.get("locked_fields", []):
            return RunResult(self.code, "needs_review", f"{t['id']} 의 결과는 사용자가 직접 적은 값이라 바꾸지 않습니다.")
        fields: dict[str, Any] = {}
        entries: list[dict[str, Any]] = []
        extra = {k: c[k] for k in ("n_samples", "calibrated") if c.get(k) is not None}
        if "log" in c:
            q = {"name": t["quantity"], "unit": t.get("unit") or ""} if t.get("quantity") else None
            j = self.tool("firmware.judge_log", fw.judge_log, list(t["expected"]) if isinstance(t["expected"], list)
                          else [t["expected"]], c["log"], q, c.get("condition"))
            fields = {"passed": j["passed"], "last_log": j["log"],
                      "judgement": {k: j[k] for k in ("found", "missing", "fails", "diagnosis")}}
            if j.get("values"):
                entries.append({**{k: j[k] for k in ("quantity", "unit", "condition", "values")}, **extra})
        elif isinstance(c.get("result"), (dict, list)):
            raw = c["result"] if isinstance(c["result"], list) else [c["result"]]
            entries = [{**e, **{k: v for k, v in extra.items() if k not in e}} for e in raw if isinstance(e, dict)]
            judged = next((e["passed"] for e in raw if isinstance(e, dict) and isinstance(e.get("passed"), bool)), None)
            if judged is not None:
                fields["passed"] = judged
        else:
            return RunResult(self.code, "needs_review", "record 에는 log(직렬 출력) 또는 result 가 필요합니다.")
        if entries:
            merged = fw.merge_results(t.get("result"), entries)
            if not merged:
                return RunResult(self.code, "needs_review", "측정 결과에는 quantity 와 values(숫자 목록)가 필요합니다.")
            fields["result"] = merged
        fields["records"] = int(t.get("records") or 0) + 1
        p = self.new_patch(f"{t['id']} 시험 결과 기록")
        p.update(t["id"], **fields)
        res = self.propose(p)
        if not res.ok:
            return RunResult(self.code, "needs_review", "관문 반려:\n" + res.errors_text(), issues=res.issues)
        passed = fields.get("passed")
        verdict = {True: "통과", False: "실패", None: "기록"}[passed]
        diag = (fields.get("judgement") or {}).get("diagnosis") if passed is False else ""
        n = sum(len(e["values"]) for e in fields.get("result", t.get("result") or []) if isinstance(e, dict))
        return RunResult(self.code, "ok", f"{t['id']} {t['name']}: {verdict}" + (f" — {diag}" if diag else "")
                         + (f" · 측정값 누적 {n}개" if n else ""), revs=[res.rev] if res.rev else [])


ENGINE = FirmwareEngine
