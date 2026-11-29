"""조립 단계 서비스 — steps.build_dag / steps.figure / steps.check_log (E9 가 씀).

  build_dag : 선후 관계(after)를 위상 정렬한다. 같은 깊이에서는 단계 종류 순서 → 키 순서 (결정론적).
  figure    : 배치(Placement)의 윗면 그림에서 이번 단계 부품만 강조하고 들어갈 방향을 화살표로 (SVG, GPL 도구 없음).
              조사: 단계마다 강조된 부품 그림·이동 표시·한 줄 설명이 모두 있어야 한다 (AssembleX 제거 실험).
  check_log : 직렬 로그에서 기대한 'TEST ...' 줄을 찾는다. 사진 판독은 근거가 없어 판정에 쓰지 않는다.
관문 규칙(등록): steps.acyclic (단계 선후에 순환 금지). 위험 단계 맨 앞 경고·잠금은 E14(safety.step_gate) 몫이라
여기서 막지 않는다 — E9 는 hazards 이름과 짧은 warning 문장만 채운다.
"""
from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path
from typing import Any

from ..engines.e13_verify import register_rule

DATA = Path(__file__).resolve().parent.parent / "data" / "assembly" / "steps.json"


@lru_cache(maxsize=1)
def templates() -> dict[str, Any]:
    return json.loads(DATA.read_text(encoding="utf-8"))


class CycleError(ValueError):
    pass


def build_dag(nodes: dict[str, dict[str, Any]]) -> list[str]:
    """nodes: {key: {"after": [key...], "phase": str}} → 위상 정렬된 키 목록. 순환이면 CycleError."""
    phases = {p: i for i, p in enumerate(templates()["phases"])}
    indeg = {k: 0 for k in nodes}
    succ: dict[str, list[str]] = {k: [] for k in nodes}
    for k, n in nodes.items():
        for a in n.get("after", []):
            if a in nodes:
                indeg[k] += 1
                succ[a].append(k)

    def rank(k: str) -> tuple[int, int, str]:
        return (phases.get(nodes[k].get("phase", ""), 99), nodes[k].get("seq", 0), k)

    ready = sorted((k for k, d in indeg.items() if d == 0), key=rank)
    out: list[str] = []
    while ready:
        k = ready.pop(0)
        out.append(k)
        for s in succ[k]:
            indeg[s] -= 1
            if indeg[s] == 0:
                ready.append(s)
        ready.sort(key=rank)
    if len(out) != len(nodes):
        raise CycleError("단계 선후에 순환이 있습니다: " + ", ".join(sorted(set(nodes) - set(out))))
    return out


# ---------------------------------------------------------------- 그림
def figure_svg(boxes: dict[str, tuple[list[float], list[float]]], highlight: list[str], title: str,
               arrow_from: str = "top") -> str:
    """boxes: {key: (lo, hi)} 세계 좌표. 윗면도(x 오른쪽, y 위). highlight 키는 색칠하고 화살표로 들어올 방향 표시."""
    if not boxes:
        return ""
    lo = [min(b[0][i] for b in boxes.values()) for i in range(2)]
    hi = [max(b[1][i] for b in boxes.values()) for i in range(2)]
    pad = 14.0
    w, h = hi[0] - lo[0] + 2 * pad, hi[1] - lo[1] + 2 * pad + 8
    els = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w:.1f} {h:.1f}" width="{w * 2.5:.0f}" height="{h * 2.5:.0f}">',
           "<style>.o{fill:#eceae5;stroke:#999;stroke-width:.4}.s{fill:#f2a93b;stroke:#7a4a00;stroke-width:.7}"
           ".a{stroke:#c0392b;stroke-width:1.2;fill:none;marker-end:url(#m)}.t{font:5px sans-serif;fill:#222}</style>",
           '<defs><marker id="m" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="5" markerHeight="5" orient="auto">'
           '<path d="M0,0 L10,5 L0,10 z" fill="#c0392b"/></marker></defs>',
           f'<rect width="{w:.1f}" height="{h:.1f}" fill="#fff"/>', f'<text class="t" x="{pad / 2}" y="7">{_esc(title)}</text>']

    def xy(x: float, y: float) -> tuple[float, float]:
        return x - lo[0] + pad, (hi[1] - y) + pad + 8

    order = sorted(boxes, key=lambda k: (k in highlight, boxes[k][1][2]))
    for k in order:
        (x0, y0, _z0), (x1, y1, _z1) = boxes[k]
        a = xy(x0, y1)
        cls = "s" if k in highlight else "o"
        els.append(f'<rect class="{cls}" x="{a[0]:.2f}" y="{a[1]:.2f}" width="{x1 - x0:.2f}" height="{y1 - y0:.2f}"/>')
    for k in highlight:
        if k not in boxes:
            continue
        (x0, y0, _), (x1, y1, _) = boxes[k]
        c = xy((x0 + x1) / 2, (y0 + y1) / 2)
        # 들어오는 방향: 'side' 면 가까운 바깥 가장자리(위·아래)에서, 아니면 위쪽에서 비스듬히 (위에서 내려 놓음)
        if arrow_from == "side":
            start = (c[0], 9.0) if (y0 + y1) / 2 >= (lo[1] + hi[1]) / 2 else (c[0], h - 1.0)
        else:
            start = (c[0] - 10, c[1] - 10)
        els.append(f'<line class="a" x1="{start[0]:.2f}" y1="{start[1]:.2f}" x2="{c[0]:.2f}" y2="{c[1]:.2f}"/>')
    els.append("</svg>")
    return "".join(els)


def _esc(s: str) -> str:
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


# ---------------------------------------------------------------- 직렬 로그 판정
_TEST = re.compile(r"^\s*TEST\s+(\S+)\s+(.*)$")


def check_log(expect: list[str], log: str) -> dict[str, Any]:
    """기대 줄은 '접두어'로 맞춘다 (예: 'TEST distance RANGE' 는 'TEST distance RANGE 31 cm' 와 맞음).

    같은 시험 이름의 FAIL 줄이 있거나 기대 줄이 하나라도 없으면 실패. 진단 문장에 무엇이 빠졌는지 적는다.
    """
    lines = [ln.strip() for ln in log.splitlines() if ln.strip()]
    tests = [m.groups() for m in (_TEST.match(ln) for ln in lines) if m]
    found, missing = [], []
    for e in expect:
        hit = next((ln for ln in lines if ln.startswith(e)), None)
        (found if hit else missing).append(hit or e)
    names = {e.split()[1] for e in expect if len(e.split()) > 1}
    fails = [f"TEST {n} {rest}" for n, rest in tests if n in names and rest.upper().startswith("FAIL")]
    ok = not missing and not fails
    diag = ""
    if not ok:
        same = [f"TEST {n} {rest}" for n, rest in tests if n in names]
        parts = []
        if missing:
            parts.append("기대한 줄이 없습니다: " + "; ".join(missing))
        if same and missing:
            parts.append("대신 나온 줄: " + "; ".join(same[:3]))
            if any("FOUND" in s for s in same) and any("FOUND" in m for m in missing):
                parts.append("I2C 주소가 다르면 주소 선택 핀(SDO·ADDR)과 납땜을 확인하세요")
        if fails:
            parts.append("실패 줄: " + "; ".join(fails[:3]))
        if not tests:
            parts.append("TEST 로 시작하는 줄이 하나도 없습니다 — 보드 선택·포트·전송 속도(baud)를 확인하세요")
        diag = ". ".join(parts)
    return {"pass": ok, "found": found, "missing": missing, "fails": fails, "diagnosis": diag}


# ---------------------------------------------------------------- 관문 규칙
def rule_acyclic(graph) -> list[dict[str, Any]]:
    steps = {s["id"]: {"after": [a for a in s.get("after", []) if a in graph.nodes], "phase": s.get("phase", "")}
             for s in graph.by_type("Step")}
    try:
        build_dag(steps)
        return []
    except CycleError as e:
        return [{"rule_id": "STP-001", "severity": "error", "targets": sorted(steps), "message": str(e)}]


register_rule("steps.acyclic", rule_acyclic)
