"""계산기 서비스 (원칙 4: 계산은 코드로).

모든 함수는 같은 입력에 같은 출력을 내고, {"value", "unit", "formula", "inputs"} 를 돌려준다.
패치의 calcs 에 그대로 적으면 검증 관문(E13)이 다시 계산해 확인한다.

여기에는 E1 이 쓰는 실현성 계산만 있다. 사이징(E3)·불확도(E11) 계산기는 각 담당이 추가한다.
"""
from __future__ import annotations

from datetime import date
from typing import Any

from ..engines.e13_verify import register_calc


def _r(value: Any, unit: str, formula: str, **inputs: Any) -> dict[str, Any]:
    return {"value": value, "unit": unit, "formula": formula, "inputs": inputs}


def days_available(today: str, deadline: str) -> dict[str, Any]:
    d = (date.fromisoformat(deadline) - date.fromisoformat(today)).days
    return _r(d, "day", "deadline - today", today=today, deadline=deadline)


def schedule_slack(today: str, deadline: str, parts_lead_days: int, build_days: int) -> dict[str, Any]:
    """마감까지 남는 여유일 = 남은 날 - (부품 배송 + 제작·시험)."""
    avail = days_available(today, deadline)["value"]
    slack = avail - (parts_lead_days + build_days)
    return _r(slack, "day", "(deadline - today) - (parts_lead_days + build_days)",
              today=today, deadline=deadline, parts_lead_days=parts_lead_days, build_days=build_days)


def budget_slack(budget_krw: int, min_cost_krw: int) -> dict[str, Any]:
    return _r(budget_krw - min_cost_krw, "KRW", "budget - min_cost",
              budget_krw=budget_krw, min_cost_krw=min_cost_krw)


def shrink_target(target: float, limit_max: float) -> dict[str, Any]:
    """목표가 분야 한계를 넘으면 한계값으로 축소한 안."""
    return _r(min(target, limit_max), "same", "min(target, limit_max)", target=target, limit_max=limit_max)


for _name, _fn in {
    "calc.days_available": days_available,
    "calc.schedule_slack": schedule_slack,
    "calc.budget_slack": budget_slack,
    "calc.shrink_target": shrink_target,
}.items():
    register_calc(_name, _fn)
