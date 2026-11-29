"""ml_guide — E10 'AI 모델 학습·배포 안내' (설계서 E10: 시험 코드, 모델 학습·배포 안내). 같은 그래프 -> 같은 안내, AI 없음.

  plan(graph) -> {"applies", "reason", "board", "tier", "task", "task_name", "stack", "warnings", "steps",
                  "markdown", "tests"}

판정 순서
  1. 카메라 인식 블록·부품(role vision / vision_compute)이 없으면 applies=False.
  2. 인식용 보드(PartInstance role vision_compute)의 등급 = snapshot.tags.tier (data/compute_tiers.json 의 id).
  3. 과제 종류: 설명·블록·요구사항 문장의 낱말로 검출/분류를 고르고 (data/firmware/ml.json task_keywords),
     보드 등급이 못 하는 과제면 가능한 것으로 낮추고 이유를 경고로 (예: ESP32-S3 에서 YOLO급 검출은 프레임당 7.7~26 초).
  4. 요구 프레임률(요구사항 sample_rate Hz, 없으면 E2 가 인식 보드 블록 spec 에 넣은 required_fps)을
     검출 추론 시간(제조사 측정, 캡처·전후처리 제외)과 비교해 경고하고, 추론 시간 시험의 기대값으로 쓴다.
  5. 라이선스 안전 스택(Apache·MIT·BSD)과 라이선스 경고(Ultralytics AGPL, 학습 플랫폼 요금제 조건).
  6. 시험 2개 (E10 이 Test 노드로 만든다, E11 이 불확도·조건 비교):
       ml:inference_time (ms, 20회), ml:accuracy (percent, 조건별)
"""
from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Any

from ..graph.store import ProjectGraph

DATA = Path(__file__).resolve().parent.parent / "data"
VISION_ROLES = ("vision", "vision_compute")


@lru_cache(maxsize=None)
def table() -> dict[str, Any]:
    return json.loads((DATA / "firmware" / "ml.json").read_text(encoding="utf-8"))


@lru_cache(maxsize=None)
def tiers() -> dict[str, dict[str, Any]]:
    d = json.loads((DATA / "compute_tiers.json").read_text(encoding="utf-8"))
    return {t["id"]: t for t in d["tiers"]}


def _texts(graph: ProjectGraph) -> list[str]:
    """과제 판단에 쓸 문장: 설명(Brief)이 먼저, 그다음 인식 블록 이름·요구사항. 블록 spec 은 E2 가 보드 등급 설명
    ("초당 수 프레임 검출" 등)을 넣어 두므로 읽지 않는다."""
    brief = " ".join(b.get("text", "") for b in graph.by_type("Brief")).lower()
    rest = " ".join([b.get("name", "") for b in graph.by_type("FunctionBlock") if b.get("role") in VISION_ROLES]
                    + [r.get("text", "") for r in graph.by_type("Requirement")]).lower()
    return [brief, rest]


def _wanted_task(texts: list[str]) -> tuple[str, str]:
    kw = table()["task_keywords"]
    for text in texts:
        det = next((k for k in kw["detection"] if k in text), None)
        cls = next((k for k in kw["classification"] if k in text), None)
        if cls and not det:
            return "classification", f"'{cls}'"
        if det:
            return "detection", f"'{det}'"
    return "classification", "검출을 뜻하는 말이 없어 가장 가벼운 분류로 시작"


def _fmt_s(rng: list[float]) -> str:
    a, b = rng
    return f"{a:g} 초" if a == b else f"{a:g}~{b:g} 초"


def plan(graph: ProjectGraph) -> dict[str, Any]:
    t = table()
    blocks = [b for b in graph.by_type("FunctionBlock") if b.get("role") in VISION_ROLES]
    parts = [p for p in graph.by_type("PartInstance") if p.get("role") in VISION_ROLES]
    if not blocks and not parts:
        return {"applies": False, "reason": "카메라 인식 블록이 없어 AI 모델 안내가 필요 없습니다"}

    board = next((p for p in sorted(parts, key=lambda p: p["id"]) if p.get("role") == "vision_compute"), None)
    tags = ((board or {}).get("snapshot") or {}).get("tags") or (board or {}).get("tags") or {}
    tier_id = tags.get("tier")
    tier = t["tiers"].get(tier_id) if tier_id else None
    perf = tiers().get(tier_id) if tier_id else None
    target = (board or {}).get("id") or next((b["id"] for b in sorted(blocks, key=lambda b: b["id"])
                                              if b.get("role") == "vision_compute"), blocks[0]["id"] if blocks else None)

    texts = _texts(graph)
    text = " ".join(texts)
    wanted, why_task = _wanted_task(texts)
    task = wanted
    warnings: list[str] = []
    if board is None:
        warnings.append("인식용 보드가 아직 정해지지 않았습니다. 부품 선정(E3) 뒤에 보드에 맞는 안내로 바뀝니다.")
    elif tier is None:
        warnings.append(f"{board.get('name', board['id'])} 의 연산 등급을 몰라 일반 안내만 합니다 (검증 범위 밖).")
    if tier and task not in tier["tasks"]:
        fallback = tier.get("detection_fallback", "classification")
        warnings.append(f"{perf['name'] if perf else tier_id} 에서 물체 검출은 프레임당 "
                        f"{_fmt_s(perf['detect_s_per_frame']) if perf else '수 초'} 걸려(제조사 측정) 실시간으로 쓸 수 없습니다. "
                        f"{t['task_names'][fallback]} 으로 바꿨습니다. 검출이 꼭 필요하면 더 빠른 보드(ESP32-P4, Raspberry Pi 5)를 고르세요.")
        task = fallback
    if tier and task == "detection" and tier.get("detection_note"):
        warnings.append(tier["detection_note"])

    # 요구 프레임률과 검출 추론 시간 비교
    req = next((r for r in graph.by_type("Requirement") if r.get("metric") == "sample_rate"
                and isinstance(r.get("target"), (int, float)) and r["target"] > 0), None)
    vc_spec = next((b.get("spec") or {} for b in blocks if b.get("role") == "vision_compute"), {})
    hz = req["target"] if req else vc_spec.get("required_fps") if isinstance(vc_spec.get("required_fps"), (int, float))         and vc_spec["required_fps"] > 0 else None
    hz_src = "요구사항" if req else "시스템 구성(E2)의 필요 프레임률"
    budget_ms = 1000.0 / hz if hz else None
    if hz and perf and task == "detection":
        fastest = min(perf["detect_s_per_frame"])
        if hz > 1.0 / fastest:
            warnings.append(f"{hz_src} {hz:g} Hz(프레임당 {budget_ms:.0f} ms)는 {perf['name']} 의 검출 추론 "
                            f"{fastest * 1000:.0f} ms(캡처·전후처리 제외)보다 빨라 맞출 수 없습니다. 요구를 줄이거나 보드를 바꾸세요.")

    stack = list(tier["stack"]) if tier else [s for tt in t["tiers"].values() for s in tt["stack"]][:3]
    lic = [w["text"] for w in t["license_warnings"] if any(m in text for m in w["match"])]
    yolo = t["license_warnings"][0]["text"]
    if task == "detection" and yolo not in lic:
        lic.append(yolo)
    warnings += lic + list(t["always_warnings"])

    fill = {"export": (tier or {}).get("export", "보드에 맞는 형식으로 모델을 변환"),
            "input_hint": (tier or {}).get("input_hint", "입력 해상도를 줄이면 빨라짐")}
    steps = [f"{s['title']}: {s['text'].format(**fill)}" for s in t["steps"]]

    tests = []
    for key, spec in t["tests"].items():
        exp = "측정값 기록 (1단계에서 정한 목표와 비교)"
        if key == "inference_time":
            if budget_ms:
                exp = f"한 번 추론 {budget_ms:.0f} ms 이하 ({hz_src} {hz:g} Hz)"
            if perf:
                exp += f" · 참고: 제조사 검출 수치 프레임당 {_fmt_s(perf['detect_s_per_frame'])} (캡처·전후처리 제외)"
        tests.append({"key": f"ml:{key}", "name": spec["name"], "target": target, "method": "measure",
                      "procedure": spec["procedure"].format(repeat=spec["repeat"]), "expected": exp,
                      "quantity": key, "unit": spec["unit"], "repeat": spec["repeat"]})

    out = {"applies": True, "reason": f"카메라 인식 블록이 있음 (과제 판단 근거: {why_task})",
           "board": (board or {}).get("id"), "tier": tier_id, "task": task, "task_name": t["task_names"][task],
           "stack": stack, "warnings": warnings, "steps": steps, "tests": tests}
    out["markdown"] = markdown(out, board)
    return out


def markdown(p: dict[str, Any], board: dict[str, Any] | None = None) -> str:
    perf = tiers().get(p["tier"] or "")
    lines = ["# AI 모델 학습·배포 안내", "",
             "> 이 안내는 규칙으로 만든 것입니다. 모델 학습과 실험은 학생이 직접 하고, 쓴 도구와 데이터 출처를 기록하세요.", "",
             f"- 인식용 보드: {(board or {}).get('name') or p['board'] or '아직 정해지지 않음'}"
             + (f" ({perf['name']}, 권장: {perf['recommend']})" if perf else ""),
             f"- 과제: {p['task_name']}", f"- 판단 근거: {p['reason']}", "", "## 라이선스 부담이 적은 도구", ""]
    lines += [f"- {s['name']} ({s['license']}) — {s['role']}" for s in p["stack"]]
    lines += ["", "## 주의", ""] + [f"- {w}" for w in p["warnings"]]
    lines += ["", "## 단계", ""] + [f"{i}. {s}" for i, s in enumerate(p["steps"], 1)]
    lines += ["", "## 시험 (결과는 E11 불확도 분석에 들어감)", ""]
    for tst in p["tests"]:
        lines += [f"### {tst['name']} ({tst['key']}, 단위 {tst['unit']}, {tst['repeat']}회)", "",
                  f"- 방법: {tst['procedure']}", f"- 기대: {tst['expected']}", ""]
    return "\n".join(lines)
