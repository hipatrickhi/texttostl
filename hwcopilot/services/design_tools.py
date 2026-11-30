"""설계자 Claude(E15)가 쓰는 도구 — 모두 읽기 전용 순수 함수.

TOOLS    : Claude 에게 주는 도구 정의 (이름, 설명, 입력 JSON 스키마)
HANDLERS : 이름 → 함수(입력 dict) → JSON 으로 바꿀 수 있는 dict. 오류는 예외 대신 {"error": "..."}.

카탈로그·계산기·호환성 규칙은 엔진(E2·E3·E13)이 쓰는 것과 같은 함수다. 그래서 Claude 가 도구로 확인한
결과와 엔진의 최종 검사가 어긋나지 않는다. 상태를 바꾸는 도구는 없다.
"""
from __future__ import annotations

from typing import Any, Callable

from . import catalog, compat, sizing  # noqa: F401  (sizing import 가 calc.* 를 등록한다)

# compat 규칙 중 전원·전류·전압에 관한 것 (check_power 가 고르는 범위)
POWER_RULES = ("CMP-BAT-", "CMP-REG-", "CMP-FUSE", "CMP-SRV-RAIL", "CMP-VIS-PWR", "CMP-SNS-SUPPLY",
               "CMP-DRV-VM", "CMP-DRV-CONT", "CMP-DRV-PEAK", "CMP-MOT-OV", "CMP-MOT-UV", "CMP-ESC-CELLS", "CMP-ESC-I")
POWER_MARGINS = ("battery_current", "battery_capacity", "power_regulation_current", "servo_power_current")
MAX_RESULTS = 12

_PARTS_SCHEMA = {"type": "array", "items": {"type": "object", "properties": {
    "role": {"type": "string"}, "catalog_id": {"type": "string"}, "qty": {"type": "integer"}},
    "required": ["role", "catalog_id"]}}
_REQ_SCHEMA = {"type": "object", "description": "요구사항 수치 {metric: 값}. 예: mass(kg), speed(m/s), incline(도), "
               "runtime(분), payload(kg), reach(mm), thrust_to_weight", "additionalProperties": {"type": "number"}}


def _brief(p: dict[str, Any]) -> dict[str, Any]:
    """Claude 에게 보여 줄 축약 (판매처 목록 전체 대신 가격 범위)."""
    prices = [o["price_krw"] for o in p.get("offers", [])]
    return {"id": p["id"], "name": p["name"], "roles": p["roles"], "specs": p.get("specs", {}),
            "tags": p.get("tags", {}), "interfaces": [i.get("kind") for i in p.get("interfaces", [])],
            "price_krw": [min(x[0] for x in prices), max(x[1] for x in prices)] if prices else None,
            "domestic": any(o.get("domestic") for o in p.get("offers", []))}


def catalog_search(args: dict[str, Any]) -> dict[str, Any]:
    role = args.get("role")
    if not isinstance(role, str) or not role:
        return {"error": "role 이 필요합니다"}
    found = catalog.search(role, args.get("tags") or None, bool(args.get("domestic_only")))
    return {"role": role, "count": len(found), "parts": [_brief(p) for p in found[:MAX_RESULTS]]}


def catalog_get(args: dict[str, Any]) -> dict[str, Any]:
    p = catalog.get(str(args.get("id", "")))
    if not p:
        return {"error": f"카탈로그에 없는 부품: {args.get('id')}"}
    return {**_brief(p), "maker": p.get("maker"), "mpn": p.get("mpn"), "mech": p.get("mech", {}),
            "interfaces": p.get("interfaces", [])}


def _calcs() -> dict[str, Callable[..., Any]]:
    from ..engines.e13_verify import _CALCS
    return {k: v for k, v in _CALCS.items() if k.startswith("calc.")}


def size(args: dict[str, Any]) -> dict[str, Any]:
    name = str(args.get("name", ""))
    name = name if name.startswith("calc.") else "calc." + name
    fn = _calcs().get(name)
    if fn is None:
        return {"error": f"없는 계산기: {name}. 쓸 수 있는 것: {sorted(_calcs())}"}
    try:
        return {"name": name, **fn(**(args.get("inputs") or {}))}
    except (TypeError, ValueError, ZeroDivisionError) as e:
        return {"error": f"{name} 입력 오류: {e}"}


def _evaluate(args: dict[str, Any]) -> dict[str, Any]:
    from ..engines.e3_parts import build_selection, sizing_context
    combo, blocks, unknown = {}, {}, []
    for x in args.get("parts") or []:
        p = catalog.get(str(x.get("catalog_id", "")))
        role = x.get("role")
        if not p or not role:
            unknown.append(x.get("catalog_id"))
            continue
        combo[role] = p
        blocks[role] = {"role": role, "spec": {"qty": int(x.get("qty") or 1)}}
    if unknown:
        return {"error": f"카탈로그에 없는 부품: {unknown}"}
    if not combo:
        return {"error": "parts 가 비어 있습니다"}
    req = {k: {"metric": k, "target": v} for k, v in (args.get("requirements") or {}).items()
           if isinstance(v, (int, float))}
    ctx = sizing_context(req, blocks)
    sel = build_selection(combo, blocks, ctx)
    res = compat.evaluate(sel, ctx)
    return {"qty": {r: x["qty"] for r, x in sel.items()}, **res}


def check_compat(args: dict[str, Any]) -> dict[str, Any]:
    res = _evaluate(args)
    if "error" in res:
        return res
    errs = [i for i in res["issues"] if i["severity"] == "error"]
    return {"ok": not errs, "issues": res["issues"], "margins": res["margins"], "qty": res["qty"]}


def check_power(args: dict[str, Any]) -> dict[str, Any]:
    res = _evaluate(args)
    if "error" in res:
        return res
    issues = [i for i in res["issues"] if i["rule"].startswith(POWER_RULES)]
    return {"ok": not any(i["severity"] == "error" for i in issues), "issues": issues, "derived": res["derived"],
            "margins": {k: v for k, v in res["margins"].items() if k in POWER_MARGINS}}


def completeness(args: dict[str, Any]) -> dict[str, Any]:
    from ..engines.e2_architecture import completeness as rule
    roles = [r for r in args.get("roles") or [] if isinstance(r, str)]
    missing = rule([{"role": r} for r in roles], args.get("pack_id"))
    return {"missing": [{"role": m["block"]["role"], "name": m["block"].get("name"), "rule": m["rule"],
                         "why": m["why"]} for m in missing]}


def compute_tier(args: dict[str, Any]) -> dict[str, Any]:
    from ..engines.e2_architecture import pick_compute_tier
    try:
        return pick_compute_tier(float(args.get("fps", 0)))
    except (TypeError, ValueError) as e:
        return {"error": str(e)}


def _safe(fn: Callable[[dict[str, Any]], dict[str, Any]]) -> Callable[[Any], dict[str, Any]]:
    """Claude 가 엉뚱한 타입을 넣어도 예외 대신 {"error"} 를 돌려준다 (도구 반복이 끊기지 않게)."""
    def run(args: Any) -> dict[str, Any]:
        if not isinstance(args, dict):
            return {"error": "입력은 JSON 객체여야 합니다"}
        try:
            return fn(args)
        except Exception as e:  # noqa: BLE001 - 도구 오류는 Claude 에게 돌려줄 결과다
            return {"error": f"{fn.__name__} 입력을 처리하지 못함: {type(e).__name__}"}
    run.__name__ = fn.__name__
    return run


HANDLERS: dict[str, Callable[[Any], dict[str, Any]]] = {f.__name__: _safe(f) for f in (
    catalog_search, catalog_get, size, check_power, check_compat, completeness, compute_tier)}

TOOLS: list[dict[str, Any]] = [
    {"name": "catalog_search", "description": "역할(role)에 맞고 살 수 있는 카탈로그 부품 목록 (최대 12개, 축약). "
     "role 예: controller, drive_motor, motor_driver, power_source, power_regulation, servo, sensor_*",
     "input_schema": {"type": "object", "properties": {"role": {"type": "string"}, "tags": {"type": "object"},
                                                        "domestic_only": {"type": "boolean"}}, "required": ["role"]}},
    {"name": "catalog_get", "description": "카탈로그 부품 하나의 사양·인터페이스·외형",
     "input_schema": {"type": "object", "properties": {"id": {"type": "string"}}, "required": ["id"]}},
    {"name": "size", "description": "검증된 사이징 계산기 실행. name 은 drive_requirements, motor_at_voltage, "
     "servo_requirements, multirotor_requirements, hover_current, battery_requirements, servo_rail_current, fuse_rating",
     "input_schema": {"type": "object", "properties": {"name": {"type": "string"}, "inputs": {"type": "object"}},
                      "required": ["name", "inputs"]}},
    {"name": "check_power", "description": "부품 조합의 전원 예산(평균·최대 전류, 배터리 용량, 퓨즈)과 전원 규칙 위반",
     "input_schema": {"type": "object", "properties": {"parts": _PARTS_SCHEMA, "requirements": _REQ_SCHEMA},
                      "required": ["parts"]}},
    {"name": "check_compat", "description": "부품 조합의 전체 호환성 규칙 검사 (전압·전류·논리 레벨·I2C 주소·토크 여유)",
     "input_schema": {"type": "object", "properties": {"parts": _PARTS_SCHEMA, "requirements": _REQ_SCHEMA},
                      "required": ["parts"]}},
    {"name": "completeness", "description": "블록 역할 목록에서 빠진 보조 블록 (전원, 드라이버 등) 찾기",
     "input_schema": {"type": "object", "properties": {"roles": {"type": "array", "items": {"type": "string"}},
                                                        "pack_id": {"type": "string"}}, "required": ["roles"]}},
    {"name": "compute_tier", "description": "요구 프레임률(fps)을 맞추는 가장 낮은 비전 연산 등급",
     "input_schema": {"type": "object", "properties": {"fps": {"type": "number"}}, "required": ["fps"]}},
]
