"""단위 정규화 (pint, BSD-3).

조사 보고서: "LLM은 요구 사항을 단위가 붙은 수치로 바꾸고 … 계산 코어는 pint(BSD-3)" .
그래프에 저장하는 요구사항 값은 항상 아래 METRIC_UNITS 의 기준 단위로 바꿔 둔다.
"""
from __future__ import annotations

from functools import lru_cache

import pint

# 요구사항 지표별 기준 단위 (도메인 팩의 unit 과 같아야 한다)
METRIC_UNITS: dict[str, str] = {
    "speed": "m/s",
    "runtime": "min",
    "flight_time": "min",
    "depth": "m",
    "reach": "mm",
    "mass": "kg",
    "payload": "kg",
    "incline": "deg",
    "sample_rate": "Hz",
}

# 한국어·약식 단위 표기 -> pint 표기
_ALIASES = {
    "분": "min", "시간": "hour", "초": "s", "도": "deg", "°": "deg",
    "㎞/h": "km/h", "kph": "km/h", "킬로그램": "kg", "그램": "g",
    "센티미터": "cm", "밀리미터": "mm", "미터": "m",
}


@lru_cache(maxsize=1)
def ureg() -> pint.UnitRegistry:
    return pint.UnitRegistry()


def to_base(metric: str, value: float, unit: str) -> float:
    """value[unit] 를 metric 의 기준 단위 값으로 바꾼다. 바꿀 수 없으면 ValueError."""
    if metric not in METRIC_UNITS:
        raise ValueError(f"기준 단위가 없는 지표: {metric}")
    u = _ALIASES.get(str(unit).strip(), str(unit).strip())
    try:
        q = ureg().Quantity(value, u)
        return float(q.to(METRIC_UNITS[metric]).magnitude)
    except pint.DimensionalityError as e:
        raise ValueError(f"{metric} 에 맞지 않는 단위: {unit}") from e
    except (pint.errors.PintError, AttributeError, TypeError) as e:
        # 모르는 단위(UndefinedUnitError 는 ValueError 가 아니라 AttributeError 계열)도 ValueError 로 알린다
        raise ValueError(f"알 수 없는 단위: {unit}") from e
