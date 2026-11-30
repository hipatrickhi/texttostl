"""E1 요구사항 — 아이디어를 수치가 있는 요구사항으로 바꾼다.

AI가 맡는 부분 : 문장에서 수치 추출 초안  [HWCOPILOT_USE_AI=1 일 때]
일반 코드     : 분야 판정, 수치 파싱, 단위 정규화(pint), AI 추출값의 인용 검사, 실현성 계산과 축소안,
                국내/해외 조달 일정 판정

조사 보고서(하드웨어 설계 사이트 엔진 도구 조사.md) 반영:
  - "모델의 주장만으로는 한 줄도 받아들이지 않는다": AI 가 낸 값마다 원문 인용(quote)을 받고,
    인용이 실제 문장에 있고 그 안에 같은 숫자가 있을 때만 쓴다. 나머지는 버리고 기록한다.
  - 구조화 출력은 유니온 타입 매개변수에 한도가 있으므로 nullable 필드 대신 목록으로 받는다.
  - 국내 재고 품목은 당일~2일, 해외 조달은 영업일 5~10일 이상 + 결제 후 취소 불가.
    마감이 빠듯하면 "국내 재고만" 조달 정책을 요구사항으로 남겨 E3 가 따르게 한다.

쓰는 노드: Requirement, Assumption, OpenQuestion
"""
from __future__ import annotations

import re
from datetime import date
from typing import Any

from ..ai_discard import record_discard
from ..services import calc, domain, units
from .base import Engine, RunResult, Task

MAX_QUESTIONS = 7
_NUM = r"(\d+(?:[.,]\d+)?)"


def _f(s: str) -> float:
    return float(s.replace(",", ""))


# ---------------------------------------------------------------- 규칙 파서 (일반 코드)
def parse_brief(text: str) -> dict[str, Any]:
    """설명 문장에서 숫자가 붙은 조건을 뽑아 기준 단위로 바꾼다. 못 뽑은 것은 질문으로 넘긴다."""
    t = text.lower()
    out: dict[str, Any] = {}

    m = re.search(r"(\d+(?:\.\d+)?)\s*만\s*원?", t)
    if m:
        out["budget_krw"] = int(_f(m.group(1)) * 10000)
    else:
        m = re.search(r"(\d[\d,]*)\s*(원|krw|won)", t)
        if m:
            out["budget_krw"] = int(_f(m.group(1)))

    m = re.search(r"(20\d\d)[-./](\d{1,2})[-./](\d{1,2})", t)
    if m:
        try:
            out["deadline"] = date(int(m.group(1)), int(m.group(2)), int(m.group(3))).isoformat()
        except ValueError:   # 없는 날짜(2026-02-30 등)는 버리고 마감일을 질문으로 묻는다
            pass

    m = re.search(_NUM + r"\s*(m/s|km/h|㎞/h|kph)", t)
    if m:
        out["speed"] = round(units.to_base("speed", _f(m.group(1)), m.group(2)), 4)

    m = re.search(_NUM + r"\s*(분|min)\b", t) or re.search(_NUM + r"\s*(분)", t)
    if m:
        out["runtime"] = units.to_base("runtime", _f(m.group(1)), "min")
    else:
        m = re.search(_NUM + r"\s*(시간|hours?|h)\s*(동안|이상|연속|작동|동작|비행|주행)", t)
        if m:
            out["runtime"] = units.to_base("runtime", _f(m.group(1)), "hour")

    m = (re.search(r"(깊이|수심|depth)\s*" + _NUM + r"\s*m\b", t)
         or re.search(_NUM + r"\s*m\s*(깊이|수심|까지 잠수|잠수)", t))
    if m:
        num = next(g for g in m.groups() if g and re.fullmatch(r"\d+(?:[.,]\d+)?", g))
        out["depth"] = units.to_base("depth", _f(num), "m")

    m = (re.search(r"(반경|reach)\s*" + _NUM + r"\s*(mm|cm)", t)
         or re.search(_NUM + r"\s*(mm|cm)\s*(반경|거리까지)", t))
    if m:
        num = next(g for g in m.groups() if g and re.fullmatch(r"\d+(?:[.,]\d+)?", g))
        out["reach"] = units.to_base("reach", _f(num), "cm" if "cm" in m.group(0) else "mm")

    handling = r"(들어\s*올|들어올|들고|들기|집기|집어|집는|옮기|옮길|운반|물체|물건|짐(?!벌)|탑재|payload)"
    for m in re.finditer(_NUM + r"\s*(kg|g)\b", t):
        if m.group(2) == "g" and re.match(r"\s*(통신|모듈|모뎀|네트워크|망|lte|network|module|modem)", t[m.end():]):
            continue   # "5G 통신" 은 무게가 아니다
        # "들" 하나만 보면 "만들다" 에도 걸린다. 그 숫자 바로 앞뒤(다음 숫자 전까지)에 물건을 다루는 말이 있을 때만
        # 탑재물로 본다. 문장 전체를 보면 "1.5kg 로봇카가 200g 물체를 옮기기" 의 1.5kg 까지 탑재물이 된다.
        before = t[max(0, m.start() - 8):m.start()]
        nxt = re.search(r"\d", t[m.end():])
        after = t[m.end():m.end() + min(15, nxt.start() if nxt else 15)]
        is_payload = (not re.search(r"(무게|질량|weight|mass)", before)
                      and bool(re.search(handling, after) or re.search(handling, before)))
        key = "payload" if is_payload else "mass"
        if key not in out:
            out[key] = units.to_base(key, _f(m.group(1)), m.group(2))

    m = re.search(_NUM + r"\s*(도|°)\s*(경사|언덕|오르)", t)
    if m:
        out["incline"] = units.to_base("incline", _f(m.group(1)), "deg")

    m = re.search(_NUM + r"\s*(축|자유도|dof)", t)
    if m:
        out["dof"] = int(_f(m.group(1)))

    m = re.search(_NUM + r"\s*(fps|프레임)", t)
    if m:
        out["inference_fps"] = _f(m.group(1))

    # 보드를 정해 말한 경우 ("아두이노 우노로", "ESP32로"): E3 가 이 보드로 고르도록 넘긴다.
    for pat, part in CONTROLLER_WORDS:
        if re.search(pat, t):
            out["controller"] = part
            break
    return out


# 설명에 나온 제어 보드 이름 → 카탈로그 부품 (먼저 맞는 것).
# 라즈베리파이(4·5)는 인식 연산 보드라 제어 보드로 보지 않는다 — "피코"만 Pico 로 본다.
CONTROLLER_WORDS = [
    (r"esp[\s-]?32|이에스피\s*32", "cat:mcu/esp32_devkitc"),
    (r"피코|\bpico\b", "cat:mcu/rpi_pico"),
    (r"우노|\buno\b|아두이노(?!\s*(나노|nano|메가|mega|미니|mini|레오나르도|leonardo))", "cat:mcu/arduino_uno_r3"),
]


# 도메인 팩에 없어도 문장에 있으면 만드는 요구사항
GENERIC_REQS = {
    "inference_fps": {"text": "인식 처리 속도", "unit": "fps", "tolerance": None, "priority": "must",
                      "verify_by": "test"},
    # 목표값이 카탈로그 부품 ID (예: cat:mcu/arduino_uno_r3). E3 가 제어 보드 후보를 이 부품으로 묶는다.
    "controller": {"text": "제어 보드 (설명에서 지정)", "unit": "part", "tolerance": None, "priority": "must",
                   "verify_by": "inspect"},
}


# ---------------------------------------------------------------- 질문 답 해석 (E0.answer 와 E1 이 같이 쓴다)
_YES = ("true", "yes", "y", "네", "예", "응", "1", "좋아요", "좋아", "그래요", "그래", "ok", "o")
_NO = ("false", "no", "n", "아니", "아니요", "아니오", "아뇨", "싫어요", "싫어", "0", "x")


def _known_metrics() -> set[str]:
    out = set(GENERIC_REQS)
    for pid in domain.list_packs():
        out |= {r["metric"] for r in domain.load_pack(pid).get("requirements", [])}
    return out


def question_kind(key: str) -> str:
    """질문 key 의 답 형식: money, date, number, yesno, text(그대로 받음)."""
    if key.startswith("accept_shrink:"):
        return "yesno"
    for q in domain.common()["questions"]:
        if q["key"] == key:
            return q.get("parse") if q.get("parse") in ("money", "date", "number") else "text"
    return "number" if key in _known_metrics() else "text"   # E1 이 목표값을 묻는 질문은 key = 지표 이름


def _parse_money(v: Any, strict: bool) -> int:
    if isinstance(v, (int, float)) and not isinstance(v, bool) and v >= 0:
        return int(v)
    s = str(v).lower().replace(",", "").replace(" ", "")
    m = re.search(r"(\d+(?:\.\d+)?)만(?:(\d+)천)?", s)
    if m:
        return int(float(m.group(1)) * 10000 + (int(m.group(2)) * 1000 if m.group(2) else 0))
    m = re.search(r"(\d+(?:\.\d+)?)천", s) or re.search(r"(\d+)(원|krw|won)", s)
    if m:
        return int(float(m.group(1)) * (1000 if "천" in m.group(0) else 1))
    nums = re.findall(r"\d+", s)
    if not strict and len(nums) == 1:
        return int(nums[0])
    raise ValueError(f"금액으로 읽을 수 없음: {v!r} (예: 150000 또는 15만원)")


def _parse_date(v: Any, today: str) -> str:
    if not isinstance(v, str):
        raise ValueError(f"날짜로 읽을 수 없음: {v!r} (예: 2026-12-20)")
    s = v.strip()
    m = re.search(r"(20\d\d)\s*[-./년]\s*(\d{1,2})\s*[-./월]\s*(\d{1,2})", s)
    if m:
        return date(int(m.group(1)), int(m.group(2)), int(m.group(3))).isoformat()  # 없는 날짜면 ValueError
    m = (re.search(r"(\d{1,2})\s*월\s*(\d{1,2})", s) or re.search(r"(?<![\d.])(\d{1,2})/(\d{1,2})(?![\d/])", s)
         or re.fullmatch(r"(\d{1,2})[-.](\d{1,2})", s))
    if m:   # 연도가 없으면 오늘 이후 가장 가까운 그 날짜
        t0 = date.fromisoformat(today)
        d = date(t0.year, int(m.group(1)), int(m.group(2)))
        return (d if d >= t0 else date(t0.year + 1, d.month, d.day)).isoformat()
    raise ValueError(f"날짜로 읽을 수 없음: {v!r} (예: 2026-12-20 또는 12월 20일)")


def _parse_number(key: str, v: Any, strict: bool) -> float | int:
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return v
    s = str(v).lower().replace(",", "")
    nums = re.findall(r"\d+(?:\.\d+)?", s)
    if len(nums) != 1 or (strict and re.search(r"(원|만|천|월|일|krw|won)", s)):
        raise ValueError(f"숫자로 읽을 수 없음: {v!r}")
    x = float(nums[0])
    if key == "runtime_min" and re.search(r"(시간|hour|hr)", s):
        x *= 60
    return int(x) if x.is_integer() else x


def parse_answer(key: str, value: Any, today: str | None = None, strict: bool = False) -> Any:
    """사용자 답을 질문 형식에 맞는 값으로 바꾼다. 읽을 수 없으면 ValueError.

    strict=True 는 E0 가 자유 문장을 어느 질문의 답인지 고를 때 쓴다 (단위·표지가 있어야 그 형식으로 인정).
    """
    kind = question_kind(key)
    today = today or date.today().isoformat()
    if kind == "money":
        return _parse_money(value, strict)
    if kind == "date":
        return _parse_date(value, today)
    if kind == "number":
        return _parse_number(key, value, strict)
    if kind == "yesno":
        if isinstance(value, bool):
            return value
        s = re.sub(r"[\s.!~]+$", "", str(value).strip().lower())
        if s in _YES:
            return True
        if s in _NO:
            return False
        raise ValueError(f"예/아니요로 읽을 수 없음: {value!r}")
    return value.strip() if isinstance(value, str) else value


# ---------------------------------------------------------------- AI 추출 (선택) + 인용 검사
AI_METRICS = ["budget_krw", "speed", "runtime", "flight_time", "depth", "reach", "mass", "payload",
              "incline", "dof", "sample_rate", "inference_fps"]
_ITEM = {
    "type": "object",
    "properties": {
        "metric": {"type": "string"},
        "value": {"type": "number"},
        "unit": {"type": "string"},
        "quote": {"type": "string"},
    },
    "required": ["metric", "value", "unit", "quote"],
    "additionalProperties": False,
}
AI_SCHEMA = {
    "type": "object",
    "properties": {
        "values": {"type": "array", "items": _ITEM},
        "extra_requirements": {"type": "array", "items": {
            **_ITEM, "properties": {**_ITEM["properties"], "text": {"type": "string"}},
            "required": _ITEM["required"] + ["text"]}},
    },
    "required": ["values", "extra_requirements", "inferred_requirements"],
    "additionalProperties": False,
}
AI_SCHEMA["properties"]["inferred_requirements"] = {"type": "array", "items": {
    "type": "object",
    "properties": {"metric": {"type": "string"}, "value": {"type": "number"}, "unit": {"type": "string"},
                   "why": {"type": "string"}},
    "required": ["metric", "value", "unit", "why"],
    "additionalProperties": False}}
# 추론 값으로 정하지 않는 지표: 예산은 사용자에게 묻는다
INFER_METRICS = [m for m in AI_METRICS if m != "budget_krw"]
_METRIC_TEXT = {"speed": "최고 속도", "runtime": "연속 동작 시간", "flight_time": "비행 시간", "depth": "작동 수심",
                "reach": "작업 반경", "mass": "전체 무게", "payload": "탑재 하중", "incline": "오를 수 있는 경사",
                "dof": "자유도", "sample_rate": "샘플링 속도"}
AI_SYSTEM = (
    "너는 학생 하드웨어 프로젝트의 요구사항 추출기다. "
    "사용자 문장에 숫자로 명시된 조건은 values 에 넣고, quote 에 그 숫자가 들어 있는 원문 구절을 글자 그대로 복사한다. "
    f"values 의 metric 은 다음 중 하나: {', '.join(AI_METRICS)}. unit 은 원문 단위(예: km/h, 분, cm, g, 원). "
    "그 밖의 원문 수치 조건은 extra_requirements 에 넣고 text 에 짧은 이름을 쓴다. "
    "문장에 숫자는 없지만 이런 물건이라면 상식으로 정할 수 있는 요구(예: USB 마우스 -> 무게 약 100 g)는 "
    f"inferred_requirements 에 넣고 why 에 근거를 한 문장으로 쓴다. metric 은 {', '.join(INFER_METRICS)} 중 하나. "
    "추론 값은 사용자가 고칠 수 있는 가정으로 표시된다. 원문에 있는 값은 inferred_requirements 에 넣지 않는다."
)


def _norm(s: str) -> str:
    return re.sub(r"\s+", "", s.lower())


def verify_ai_item(item: dict[str, Any], brief: str) -> str | None:
    """AI 추출 항목을 기계적으로 검사한다. 통과하면 None, 아니면 거절 사유."""
    quote = item.get("quote", "")
    if not quote or _norm(quote) not in _norm(brief):
        return "인용이 원문에 없음"
    nums = [_f(n) for n in re.findall(r"\d+(?:[.,]\d+)?", quote)]
    v = item["value"]
    if not any(abs(n - v) < 1e-9 for n in nums) and not any(abs(n * 10000 - v) < 1e-6 for n in nums):
        return "인용 안에 같은 숫자가 없음"
    return None


def normalize_ai_item(item: dict[str, Any]) -> tuple[str, float] | str:
    """(metric, 기준 단위 값) 또는 거절 사유."""
    metric, value, unit = item["metric"], float(item["value"]), item["unit"]
    if metric == "budget_krw":
        return metric, value
    if metric == "dof":
        return metric, int(value)
    if metric == "inference_fps":
        return metric, value
    try:
        return metric, units.to_base(metric, value, unit)
    except ValueError as e:
        return str(e)


class RequirementsEngine(Engine):
    code = "E1"
    name = "요구사항"
    view = "requirements"
    recomputes_all = True

    def execute(self, task: Task) -> RunResult:
        g = self.graph
        briefs = g.by_type("Brief")
        if not briefs:
            return RunResult(self.code, "skipped", "Brief 가 없습니다. E0 가 먼저 Brief 를 만들어야 합니다.")
        brief_text = " ".join(b["text"] for b in briefs)
        view = self.read_view()
        profile_answers = view["profile"].get("answers", {})

        # 1) 분야 판정 (도메인 팩)
        found = self.tool("domain.lookup", domain.lookup, brief_text)
        pack = domain.load_pack(found["pack"]) if found["pack"] else None

        # 2) 수치 추출: 규칙 파서 + (선택) AI. AI 값은 인용 검사를 통과해야 쓴다. 사용자 답변이 최우선.
        parsed = self.tool("parse_brief", parse_brief, brief_text)
        origin: dict[str, str] = {k: "brief" for k in parsed}
        extra_ai: list[dict[str, Any]] = []
        rejected: list[dict[str, Any]] = []
        inferred: dict[str, dict[str, Any]] = {}   # metric -> {value, why, item}: 원문에 없고 AI 가 상식으로 정한 값
        if self.llm.available():
            ai = self.tool("llm.extract", self.llm.json, system=AI_SYSTEM, prompt=brief_text,
                           schema=AI_SCHEMA, engine=self.code, log=g.ai_log)
            for item in (ai or {}).get("values", []):
                why = verify_ai_item(item, brief_text)
                norm = normalize_ai_item(item) if why is None else why
                if isinstance(norm, str):
                    rejected.append({**item, "reason": norm})
                    record_discard(g.ai_log, self.code, item, norm)
                    continue
                metric, value = norm
                if metric not in parsed:  # 규칙 파서 값이 있으면 그것을 쓴다
                    parsed[metric] = value
                    origin[metric] = "ai_extracted"
                else:
                    record_discard(g.ai_log, self.code, item, "규칙 파서 값 우선", kind="overridden")
            for item in (ai or {}).get("extra_requirements", []):
                why = verify_ai_item(item, brief_text)
                if why:
                    rejected.append({**item, "reason": why})
                    record_discard(g.ai_log, self.code, item, why)
                else:
                    extra_ai.append(item)
            for item in (ai or {}).get("inferred_requirements", []):
                if item.get("metric") not in INFER_METRICS:
                    record_discard(g.ai_log, self.code, item, "알 수 없는 지표")
                    continue
                norm = normalize_ai_item(item)
                if isinstance(norm, str):
                    record_discard(g.ai_log, self.code, item, norm)
                    continue
                metric, value = norm
                if metric in parsed or metric in inferred:
                    record_discard(g.ai_log, self.code, item, "원문 값 우선", kind="overridden")
                    continue
                inferred[metric] = {"value": value, "why": str(item.get("why", "")), "item": item}

        today = view["profile"].get("today") or date.today().isoformat()
        answers = dict(parsed)
        accepted_shrinks: set[str] = set()
        bad_answers: dict[str, str] = {}   # 형식에 맞지 않는 답 -> 질문을 다시 연다 (E0 를 거치지 않고 들어온 값 대비)
        for k, v in profile_answers.items():
            try:
                v = parse_answer(k, v, today)
            except ValueError as e:
                bad_answers[k] = str(e)
                continue
            if k.startswith("accept_shrink:"):
                if v is True:
                    accepted_shrinks.add(k.split(":", 1)[1])
                continue
            answers[k] = v
            origin[k] = "user"
        if "runtime_min" in answers and "runtime" not in answers:
            answers["runtime"] = answers["runtime_min"]
            origin["runtime"] = origin.get("runtime_min", "user")
        # AI 추론 값: 사용자 답변 > 원문(규칙·인용 통과 AI) > 추론
        for metric, inf in list(inferred.items()):
            if metric in answers:
                record_discard(g.ai_log, self.code, inf["item"], "사용자 답변 우선", kind="overridden")
                del inferred[metric]
                continue
            answers[metric] = inf["value"]
            origin[metric] = "ai_inferred"
        # 비행 분야에서는 "N분 동작" = 비행 시간
        if pack and any(r["metric"] == "flight_time" for r in pack["requirements"]) and "runtime" in answers:
            answers.setdefault("flight_time", answers["runtime"])
            origin.setdefault("flight_time", origin["runtime"])

        p = self.new_patch("요구사항 초안 작성", ai=bool(extra_ai) or "ai_extracted" in origin.values())
        existing_req = {r["metric"]: r for r in g.by_type("Requirement")}
        existing_q = {q.get("key"): q for q in g.by_type("OpenQuestion") if q.get("state", "open") == "open"}
        existing_asm = {a.get("key"): a for a in g.by_type("Assumption")}

        dom_text = f"분야: {pack['name']}" if pack else "분야: 범위 밖 (검증된 도메인 팩 없음, 결과는 미검증)"
        self._upsert(p, existing_asm.get("domain_pack"),
                     {"type": "Assumption", "key": "domain_pack", "value": found["pack"], "text": dom_text,
                      "hits": found["hits"], "verified": "rule" if pack else "unverified"})
        if rejected or existing_asm.get("ai_rejected"):
            self._upsert(p, existing_asm.get("ai_rejected"),
                         {"type": "Assumption", "key": "ai_rejected", "value": rejected, "verified": "rule",
                          "text": f"AI 추출값 중 인용 검사에 실패해 버린 항목 {len(rejected)}개"})
        for metric, inf in inferred.items():   # AI 가 상식으로 정한 값 = 사용자가 고칠 수 있는 가정
            key = f"ai_inferred:{metric}"
            self._upsert(p, existing_asm.get(key),
                         {"type": "Assumption", "key": key, "value": inf["value"], "verified": "ai_estimate",
                          "text": f"AI 추정: {_METRIC_TEXT.get(metric, metric)} {inf['value']:g}"
                                  f"{units.METRIC_UNITS.get(metric, '')} — {inf['why']}"})
        for key, a in existing_asm.items():   # 이제는 추론 값을 쓰지 않는 지표의 가정은 지운다
            if key and key.startswith("ai_inferred:") and key.split(":", 1)[1] not in inferred:
                p.remove_node(a["id"])

        # 3) 요구사항 표
        req_specs = list(pack["requirements"]) if pack else []
        known = {r["metric"] for r in req_specs}
        for metric, spec in GENERIC_REQS.items():
            if metric in answers and metric not in known:
                req_specs.append({"metric": metric, "default": None, **spec})
                known.add(metric)
        for metric in inferred:   # 팩에 없는 지표라도 기준 단위가 있는 알려진 지표면 요구사항으로 남긴다
            if metric not in known and metric in _METRIC_TEXT:
                req_specs.append({"metric": metric, "text": _METRIC_TEXT[metric],
                                  "unit": units.METRIC_UNITS.get(metric, "count"), "default": None,
                                  "tolerance": None, "priority": "should", "verify_by": "test"})
                known.add(metric)
        for e in extra_ai:
            if e["metric"] in known:
                record_discard(g.ai_log, self.code, e, "팩에 이미 있는 지표", kind="overridden")
            if e["metric"] not in known:
                req_specs.append({"metric": e["metric"], "text": e["text"], "unit": e["unit"], "default": e["value"],
                                  "tolerance": None, "priority": "should", "verify_by": "test", "_ai": True})
                known.add(e["metric"])
        new_questions: list[dict[str, Any]] = []
        for spec in req_specs:
            metric = spec["metric"]
            target = answers.get(metric, spec.get("default"))
            src = origin.get(metric, "ai_extracted" if spec.get("_ai") else "domain_default")
            ex = existing_req.get(metric)
            if ex and "target" in ex.get("locked_fields", []):  # 사용자가 직접 정한 목표
                target, src = ex["target"], "user"
            if target is None:
                new_questions.append({"key": metric, "text": f"'{spec['text']}' 목표값은 얼마인가요? ({spec['unit']})"})
                continue
            node = {"type": "Requirement", "text": spec["text"], "metric": metric, "target": target,
                    "tolerance": spec.get("tolerance"), "unit": spec["unit"], "priority": spec["priority"],
                    "verify_by": spec["verify_by"], "origin": src,
                    "verified": {"user": "rule", "brief": "rule", "ai_extracted": "ai_estimate",
                                 "ai_inferred": "ai_estimate"}.get(src, "unverified")}
            if src == "ai_inferred":   # 추론 근거 (runtime 에서 이어받은 flight_time 은 runtime 의 근거)
                node["ai_why"] = (inferred.get(metric) or inferred.get("runtime") or {}).get("why", "")
            elif ex and ex.get("ai_why"):
                node["ai_why"] = None
            limit = spec.get("limit_max")
            if metric in accepted_shrinks and limit is not None and isinstance(target, (int, float)):
                c = self.tool("calc.shrink_target", calc.shrink_target, target, limit)
                p.calcs.append({"fn": "calc.shrink_target", "inputs": c["inputs"], "output": c["value"]})
                node.update(target=c["value"], feasible=True, shrink=None, shrunk_from=target)
            elif limit is not None and isinstance(target, (int, float)) and target > limit:
                c = self.tool("calc.shrink_target", calc.shrink_target, target, limit)
                p.calcs.append({"fn": "calc.shrink_target", "inputs": c["inputs"], "output": c["value"]})
                node["feasible"] = False
                node["shrink"] = {"target": c["value"], "reason": spec["limit_reason"], "formula": c["formula"]}
                sk = f"accept_shrink:{metric}"
                if sk not in profile_answers or sk in bad_answers:   # "아니요" 라고 답했으면 다시 묻지 않는다
                    new_questions.append({"key": sk,
                                          "text": f"'{spec['text']}' 목표 {target}{spec['unit']} 는 어렵습니다. "
                                                  f"{c['value']}{spec['unit']} 로 줄일까요? 이유: {spec['limit_reason']}"})
            else:
                node["feasible"] = True
                node["shrink"] = None
            self._upsert(p, ex, node)

        # 4) 예산 (사용자가 요구사항의 목표를 직접 바꿨으면 그 값으로 계산)
        budget, budget_src = answers.get("budget_krw"), origin.get("budget_krw", "user")
        locked_budget = self._locked_target(existing_req.get("budget"), "budget_krw", today)
        if locked_budget is not None:
            budget, budget_src = locked_budget, "user"
        if budget is not None:
            node = {"type": "Requirement", "text": "총 예산", "metric": "budget", "target": int(budget),
                    "tolerance": 0, "unit": "KRW", "priority": "must", "verify_by": "inspect",
                    "origin": budget_src, "verified": "rule", "feasible": True, "shrink": None}
            if pack:
                c = self.tool("calc.budget_slack", calc.budget_slack, int(budget),
                              pack["typical"]["min_cost_krw"])
                p.calcs.append({"fn": "calc.budget_slack", "inputs": c["inputs"], "output": c["value"]})
                node["slack_krw"] = c["value"]
                if c["value"] < 0:
                    node["feasible"] = False
                    node["shrink"] = {"target": pack["typical"]["min_cost_krw"], "formula": c["formula"],
                                      "reason": f"{pack['name']} 최소 구성 예상 비용은 약 "
                                                f"{pack['typical']['min_cost_krw']:,}원입니다 (추정)."}
            self._upsert(p, existing_req.get("budget"), node)

        # 5) 일정 + 조달 정책 (국내 재고 / 해외 조달)
        deadline, deadline_src = answers.get("deadline"), origin.get("deadline", "user")
        locked_deadline = self._locked_target(existing_req.get("deadline"), "deadline", today)
        if locked_deadline is not None:
            deadline, deadline_src = locked_deadline, "user"
        if deadline is not None:
            node = {"type": "Requirement", "text": "시제품 완성 마감일", "metric": "deadline",
                    "target": deadline, "tolerance": 0, "unit": "date", "priority": "must",
                    "verify_by": "inspect", "origin": deadline_src, "verified": "rule",
                    "feasible": True, "shrink": None}
            sourcing = None
            if pack:
                t = pack["typical"]
                dom = self.tool("calc.schedule_slack", calc.schedule_slack, today, deadline,
                                t["domestic_lead_days"], t["build_days"])
                ovs = calc.schedule_slack(today, deadline, t["overseas_lead_days"], t["build_days"])
                for c in (dom, ovs):
                    p.calcs.append({"fn": "calc.schedule_slack", "inputs": c["inputs"], "output": c["value"]})
                node["slack_days"] = dom["value"]
                node["slack_days_overseas"] = ovs["value"]
                if dom["value"] < 0:
                    node["feasible"] = False
                    node["shrink"] = {"target": None, "formula": dom["formula"],
                                      "reason": f"국내 재고 부품만 써도(배송 약 {t['domestic_lead_days']}일) 제작·시험 약 "
                                                f"{t['build_days']}일이 필요해 {-dom['value']}일 부족합니다. 기능을 줄이세요."}
                    sourcing = "domestic_only"
                elif ovs["value"] < 0:
                    sourcing = "domestic_only"
                else:
                    sourcing = "any"
            self._upsert(p, existing_req.get("deadline"), node)
            if sourcing:
                why = ("해외 조달(영업일 5~10일 이상, 결제 후 취소 불가)로는 마감을 맞출 수 없어 국내 재고 부품만 씁니다."
                       if sourcing == "domestic_only" else "마감까지 여유가 있어 해외 조달 부품도 쓸 수 있습니다.")
                self._upsert(p, existing_req.get("sourcing"),
                             {"type": "Requirement", "text": "부품 조달 정책", "metric": "sourcing", "target": sourcing,
                              "tolerance": None, "unit": "policy", "priority": "must", "verify_by": "inspect",
                              "origin": "calc", "verified": "calculated", "feasible": True, "shrink": None, "why": why})

        # 6) 질문: 공통 질문 중 답이 없는 것 + 위에서 생긴 질문. 최대 7개.
        for q in domain.common()["questions"]:
            if q["key"] in answers or (q["key"] in profile_answers and q["key"] not in bad_answers):
                continue
            if q["key"] == "runtime_min" and "runtime" in answers and origin.get("runtime") != "ai_inferred":
                continue
            if q["key"] == "budget_krw" and budget is not None or q["key"] == "deadline" and deadline is not None:
                continue
            note = f" (앞 답을 읽지 못함: {bad_answers[q['key']]})" if q["key"] in bad_answers else ""
            new_questions.append({"key": q["key"], "text": q["text"] + note})
        asked = 0
        for q in new_questions:
            if asked >= MAX_QUESTIONS:
                break
            asked += 1
            if q["key"] in existing_q:
                continue
            p.add_node({"id": f"$q{asked}", "type": "OpenQuestion", "key": q["key"], "text": q["text"],
                        "state": "open", "asked_by": self.code})

        if not p.ops:
            return RunResult(self.code, "ok", "바뀐 것 없음")
        res = self.propose(p)
        if not res.ok:
            return RunResult(self.code, "needs_review", "관문 반려:\n" + res.errors_text(), issues=res.issues)
        n_req = len(g.by_type("Requirement"))
        n_q = len([q for q in g.by_type("OpenQuestion") if q.get("state") == "open"])
        msg = f"요구사항 {n_req}개, 열린 질문 {n_q}개"
        if rejected:
            msg += f", AI 추출값 {len(rejected)}개는 인용 검사 실패로 버림"
        return RunResult(self.code, "ok", msg, revs=[res.rev or 0])

    @staticmethod
    def _locked_target(existing: dict[str, Any] | None, key: str, today: str) -> Any:
        """사용자가 요구사항의 target 을 직접 정했으면 그 값(형식 검사 후), 아니면 None."""
        if not existing or "target" not in existing.get("locked_fields", []):
            return None
        try:
            return parse_answer(key, existing["target"], today)
        except ValueError:
            return None

    # 이미 있으면 바뀐 필드만 고치고(사용자가 잠근 값은 건드리지 않음), 없으면 추가
    def _upsert(self, p, existing: dict[str, Any] | None, node: dict[str, Any]) -> None:
        if existing is None:
            p.add_node(node)
            return
        if existing.get("status") == "locked":
            return
        locked = set(existing.get("locked_fields", []))
        changed = {k: v for k, v in node.items() if k != "type" and k not in locked and existing.get(k) != v}
        if changed:
            p.update(existing["id"], **changed)


ENGINE = RequirementsEngine
