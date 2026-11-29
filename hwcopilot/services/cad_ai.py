"""AI 자유 형식 CAD — Claude 가 쓴 build123d 코드를 검사·실행해 전용 부품을 만든다 (E6 이 씀).

켜는 법: HWCOPILOT_USE_AI=1 (AI 사용) + HWCOPILOT_AI_CAD=1 (이 기능) + build123d 설치.

안전장치 (진짜 샌드박스는 아님 — 자기 컴퓨터에서 쓰는 것을 전제로 한다)
  1. 실행 전 구문 검사: import 는 build123d·math 만, open/exec/eval/getattr 같은 이름과 '_' 로 시작하는
     속성 금지, 파일을 읽고 쓰는 build123d 함수(import_*/export_*) 금지, 길이 제한, result 대입 필수.
  2. 별도 프로세스, 빈 임시 폴더, 최소 환경변수(API 키 등은 넘기지 않음), 시간 제한.
여러 사람이 쓰는 서버에 켜려면 컨테이너·네트워크 차단 같은 진짜 격리가 먼저 필요하다.
"""
from __future__ import annotations

import ast
import hashlib
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

from . import artifacts, cad

TEMPLATE = "ai_freeform"
KERNEL = "build123d_ai"
MAX_CODE_CHARS = 12000
ALLOWED_IMPORTS = {"build123d", "math"}
BANNED_NAMES = {"open", "exec", "eval", "compile", "__import__", "globals", "locals", "vars", "getattr", "setattr",
                "delattr", "input", "breakpoint", "exit", "quit", "help", "memoryview", "Mesher", "dir", "type",
                "object", "super", "classmethod", "staticmethod", "property"}
BANNED_PREFIXES = ("import_", "export_", "_")


def enabled() -> bool:
    return os.environ.get("HWCOPILOT_AI_CAD") == "1"


def check_code(code: str) -> list[str]:
    """실행 전에 막을 것을 찾는다. 빈 목록이면 통과."""
    if len(code) > MAX_CODE_CHARS:
        return [f"코드가 너무 깁니다 ({len(code)}자 > {MAX_CODE_CHARS}자)"]
    try:
        tree = ast.parse(code)
    except SyntaxError as e:
        return [f"문법 오류: {e.msg} (줄 {e.lineno})"]
    problems: list[str] = []
    assigns_result = False
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                if a.name.split(".")[0] not in ALLOWED_IMPORTS:
                    problems.append(f"허용되지 않은 import: {a.name}")
        elif isinstance(node, ast.ImportFrom):
            if (node.module or "").split(".")[0] not in ALLOWED_IMPORTS or node.level:
                problems.append(f"허용되지 않은 import: {node.module}")
        elif isinstance(node, ast.Name):
            if node.id in BANNED_NAMES or node.id.startswith(BANNED_PREFIXES):
                problems.append(f"쓸 수 없는 이름: {node.id} (줄 {node.lineno})")
            if node.id == "result" and isinstance(node.ctx, ast.Store):
                assigns_result = True
        elif isinstance(node, ast.Attribute):
            if node.attr.startswith(BANNED_PREFIXES):
                problems.append(f"쓸 수 없는 속성: .{node.attr} (줄 {node.lineno})")
        elif isinstance(node, (ast.Global, ast.Nonlocal, ast.AsyncFunctionDef, ast.Await)):
            problems.append(f"쓸 수 없는 구문: {type(node).__name__} (줄 {node.lineno})")
    if not assigns_result:
        problems.append("마지막에 완성된 부품을 result 변수에 넣어야 합니다 (예: result = bp.part)")
    return sorted(set(problems))


def source(code: str, key: str) -> str:
    head = (f'# AI(Claude)가 쓴 자유 형식 CAD 코드: 부품 "{key}". 단위 mm. 실행 전 구문 검사를 통과한 코드.\n'
            "from build123d import *\nimport math\n\n")
    return head + code.strip() + "\n" + cad._SRC_EXPORT


def _env() -> dict[str, str]:
    """자식 프로세스 환경: build123d 를 찾고 돌아가는 데 필요한 것만 (키·토큰은 넘기지 않는다)."""
    keep = ("PATH", "SYSTEMROOT", "WINDIR", "TEMP", "TMP", "APPDATA", "LOCALAPPDATA", "USERPROFILE", "HOME",
            "PYTHONPATH", "VIRTUAL_ENV")
    env = {k: os.environ[k] for k in keep if k in os.environ}
    env["PYTHONIOENCODING"] = "utf-8"
    return env


def run_code(code: str, key: str, timeout_s: int = 120) -> dict[str, Any]:
    """검사 → 실행 → 측정. {ok, error, measured, files}."""
    out: dict[str, Any] = {"ok": False, "error": None, "measured": None, "files": []}
    problems = check_code(code)
    if problems:
        out["error"] = "실행 전 검사에서 막힘: " + "; ".join(problems)
        return out
    if not cad.kernel_available():
        out["error"] = "build123d 가 설치돼 있지 않아 AI CAD 코드를 실행할 수 없습니다 (pip install build123d)"
        return out
    name = key.replace(":", "_")
    src = source(code, key)
    st = artifacts.store()
    cache = "cadai-" + hashlib.sha256(src.encode("utf-8")).hexdigest()
    hit = st.recall(cache)
    if hit and all(st.get(f) is not None for f in hit["files"]):
        code_file = st.put(src, f"{name}.py", "py")
        return {"ok": True, "error": None, "measured": hit["measured"],
                "files": [code_file] + [{**f, "name": f"{name}.{f['format']}"} for f in hit["files"]]}
    with tempfile.TemporaryDirectory() as d:
        script = Path(d) / "part.py"
        script.write_text(src, encoding="utf-8")
        try:
            pr = subprocess.run([sys.executable, "-E", "-P", str(script)], cwd=d, capture_output=True, text=True,
                                timeout=timeout_s, encoding="utf-8", env=_env())
        except subprocess.TimeoutExpired:
            out["error"] = f"실행 시간 초과 ({timeout_s}s)"
            return out
        line = next((ln for ln in pr.stdout.splitlines() if ln.startswith("HWCOPILOT_MEASURE ")), None)
        if pr.returncode != 0 or line is None:
            out["error"] = (pr.stderr or pr.stdout or "출력 없음").strip()[-1500:]
            return out
        measured = json.loads(line.split(" ", 1)[1])
        if not measured.get("valid") or measured.get("volume", 0) <= 0:
            out["error"] = f"유효한 솔리드가 아닙니다 (valid={measured.get('valid')}, 부피={measured.get('volume')})"
            return out
        made = [st.put(cad._deterministic(p.read_bytes(), ext), f"{name}.{ext}", ext)
                for ext in ("step", "stl", "3mf") if (p := Path(d) / f"part.{ext}").exists()]
    st.remember(cache, {"files": made, "measured": measured})
    code_file = st.put(src, f"{name}.py", "py")
    return {"ok": True, "error": None, "measured": measured, "files": [code_file] + made}


def geometry(measured: dict[str, Any], min_wall_mm: float) -> dict[str, Any]:
    """실행 측정값으로 만든 형상 요약. 구멍·벽 두께는 코드에서 알 수 없어 경계 상자 하나로 근사한다.
    min_wall_mm 은 Claude 가 신고한 값이다 (검사 결과에 '신고값'으로 표시)."""
    lo, hi = measured["bbox_min"], measured["bbox_max"]
    return cad._geom(KERNEL, lo, hi, measured["volume"], [], [cad._box(lo, hi)], [], flat=False, thickness=None,
                     min_wall=float(min_wall_mm), ligaments=[], bridge=0.0, approx="bbox", declared=["min_wall_mm"])


def mark_checks(checks: list[dict[str, Any]], measured: dict[str, Any]) -> list[dict[str, Any]]:
    """AI 부품 검사표 보정: C-02 는 실제 실행 측정, C-05 는 신고값이라 통과여도 '주의'."""
    out = []
    for c in checks:
        c = dict(c)
        if c["id"] == "C-02":
            c.update(value={"volume": round(measured["volume"], 2), "valid": measured.get("valid")}, limit="valid",
                     result="pass" if measured.get("valid") else "fail",
                     note="AI 코드를 build123d 로 실행해 잰 값")
        elif c["id"] == "C-05" and c["result"] == "pass":
            c.update(result="warn", note="AI 가 신고한 최소 두께 — 출력 전에 슬라이서에서 확인하세요")
        out.append(c)
    return out


# ---------------------------------------------------------------- Claude 에게 보낼 내용
SYSTEM = """너는 학생 하드웨어 과제를 돕는 기계 설계자다. build123d 0.13 (Python) 코드로 3D 프린터(FDM)로 만들 전용 부품을 설계한다.

규칙
- 단위 mm. 부품은 출력 자세로, 바닥이 z=0 위에 놓이게 만든다.
- 코드 맨 앞에 `from build123d import *` 와 `import math` 가 이미 있다. 다른 import 는 금지 (build123d, math 만).
- 파일 읽기·쓰기, export_*/import_*, open, eval, exec, getattr, '_' 로 시작하는 속성은 쓰지 않는다 (검사에서 막힘).
- 완성된 솔리드(Part)를 마지막에 `result` 변수에 넣는다. 예: `result = bp.part`
- BuildPart / BuildSketch / extrude / fillet / Box / Cylinder / Hole / Locations / Mode.SUBTRACT 같은 공개 API 만 쓴다.
- 최소 벽 두께 1.6 mm 이상, 나사 구멍은 M3 여유 구멍 3.4 mm 기본. 크기는 220×220×250 mm 안.
- 산 부품(모터, 보드, 센서, 배터리)은 다시 만들지 않는다. 그것들을 붙잡거나 감싸거나 연결하는 부품만 만든다.
- 이미 규칙으로 만든 전용 부품과 겹치는 것은 만들지 않는다.
- 꼭 필요한 부품만 0~4개. 필요 없으면 빈 목록.
- purpose 는 한국어 한 줄 (무엇을 어디에 붙이는 부품인지)."""


def schema() -> dict[str, Any]:
    mats = sorted(cad.library()["materials"])
    part = {"type": "object", "additionalProperties": False,
            "required": ["key", "purpose", "qty", "material", "min_wall_mm", "code"],
            "properties": {"key": {"type": "string", "description": "영문 소문자_밑줄"},
                           "purpose": {"type": "string"}, "qty": {"type": "integer"},
                           "material": {"type": "string", "enum": mats}, "min_wall_mm": {"type": "number"},
                           "code": {"type": "string"}}}
    return {"type": "object", "additionalProperties": False, "required": ["parts"],
            "properties": {"parts": {"type": "array", "items": part}}}


FIX_SCHEMA = {"type": "object", "additionalProperties": False, "required": ["min_wall_mm", "code"],
              "properties": {"min_wall_mm": {"type": "number"}, "code": {"type": "string"}}}


def design_prompt(brief: str, parts: list[dict[str, Any]], rule_parts: list[dict[str, Any]],
                  previous: list[dict[str, Any]], feedback: list[str]) -> str:
    lines = [f"요청: {brief}", "", "산 부품 (외형 상자 mm):"]
    for p in parts:
        lines.append(f"- {p['id']} {p.get('name', '')} ×{p.get('qty', 1)} 역할={p.get('role') or '-'}"
                     + (f" 외형={p['envelope']}" if p.get("envelope") else ""))
    lines += ["", "규칙으로 이미 만든 전용 부품:"]
    lines += [f"- {r['key']}: {r['purpose']} (크기 {r['bbox_mm']})" for r in rule_parts] or ["- 없음"]
    if previous:
        lines += ["", "지난번에 네가 만든 AI 부품 (고칠 때 출발점):"]
        lines += [f"- {p['key']}: {p['purpose']}\n```python\n{p['code']}\n```" for p in previous]
    if feedback:
        lines += ["", "사용자 변경 요청:"] + [f"- {f}" for f in feedback]
    lines += ["", "이 과제에 필요한 전용 부품을 설계해 parts 로 내라."]
    return "\n".join(lines)


def fix_prompt(part: dict[str, Any], error: str) -> str:
    return (f"부품 {part['key']} ({part['purpose']}) 코드가 실패했다. 고친 전체 코드를 내라.\n\n"
            f"오류:\n{error}\n\n코드:\n```python\n{part['code']}\n```")
