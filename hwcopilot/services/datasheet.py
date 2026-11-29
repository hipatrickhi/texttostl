"""데이터시트 → 사양 근거 파이프라인 (E4).

조사 보고서의 순서 그대로:
  1) 로컬 파싱 (pypdf, BSD-3) — 쪽별 텍스트
  2) 인용을 켠 추출 (Claude citations: 쪽 번호와 인용 원문) — 구조화 출력과 같은 요청에 쓸 수 없음
  3) 별도 호출에서 단위·min/typ/max 정규화 (구조화 출력, 유니온 타입 없음)
  4) 인용문이 그 쪽에 실제로 있는지 기계 검사 + 정규화 단계의 인용이 2단계 인용 안에 있는지 검사
  5) 안전 관련 정격은 사람 검수 대기열로 (그림에서 읽은 값도 사람 검수)
"모델의 주장만으로는 한 줄도 받아들이지 않는다." AI 가 꺼져 있으면 사람이 쪽·인용을 직접 넣는 경로만 쓴다.
"""
from __future__ import annotations

import hashlib
import io
import re
from typing import Any

from . import catalog

# 틀리면 사람이 다치거나 부품이 타는 정격 → 인용이 맞아도 사람 검수
SAFETY_KEYS = {"v_max", "vm_max", "vin_max", "supply_max", "i_max_a", "i_cont_a", "i_peak_a", "stall_a",
               "max_a", "capacity_mah", "cells_max", "logic_max"}
VALUE_KINDS = ("min", "typ", "max")


def doc_hash(data: bytes) -> str:
    """E13 관문과 같은 형식 (e13_verify.doc_hash 가 있으면 그것을 쓴다)."""
    try:
        from ..engines import e13_verify
        if hasattr(e13_verify, "doc_hash"):
            return e13_verify.doc_hash(data)
    except ImportError:  # pragma: no cover
        pass
    return "sha256:" + hashlib.sha256(data).hexdigest()


def page_texts(pdf_bytes: bytes) -> list[str]:
    """쪽별 텍스트 (1쪽 = 목록의 0번)."""
    from pypdf import PdfReader
    return [p.extract_text() or "" for p in PdfReader(io.BytesIO(pdf_bytes)).pages]


def _norm(s: str) -> str:
    return re.sub(r"\s+", "", s).lower()


def quote_on_page(pages: list[str], page: int, quote: str) -> bool:
    return 1 <= page <= len(pages) and bool(quote.strip()) and _norm(quote) in _norm(pages[page - 1])


def _num_readings(tok: str) -> list[float]:
    """숫자 토큰의 가능한 해석. "1,500" 은 천 단위(1500)도 소수 쉼표(1.5)도 될 수 있어 둘 다 낸다."""
    if "," not in tok:
        return [float(tok)] if tok.count(".") <= 1 else []   # "1.2.3" 같은 판 번호는 숫자가 아님
    out = []
    if re.fullmatch(r"-?\d{1,3}(?:,\d{3})+(?:\.\d+)?", tok):
        out.append(float(tok.replace(",", "")))
    if tok.count(",") == 1 and "." not in tok:
        out.append(float(tok.replace(",", ".")))
    return out


def number_in_quote(value: float, quote: str) -> bool:
    # 앞이 숫자인 '-' 는 범위 표시("2.7-5.5 V")이지 음수 부호가 아니다
    toks = re.findall(r"(?:(?<![\d.,])-)?\d+(?:[.,]\d+)*", quote)
    nums = [n for t in toks for n in _num_readings(t)]
    return any(abs(n - value) <= 1e-9 * max(1.0, abs(value)) for n in nums)


def judge(spec: str, value: float, page: int, quote: str, pages: list[str], from_figure: bool = False) -> tuple[str, str]:
    """(status, 사유). 인용 검사 실패 → rejected, 안전 정격·그림 값 → pending_review, 나머지 → verified."""
    if not quote_on_page(pages, page, quote):
        return "rejected", f"{page}쪽에 인용문이 없습니다"
    if not number_in_quote(value, quote):
        return "rejected", "인용문 안에 같은 숫자가 없습니다"
    if spec in SAFETY_KEYS:
        return "pending_review", "안전 관련 정격이라 사람이 확인해야 합니다"
    if from_figure:
        return "pending_review", "그림에서 읽은 값이라 사람이 확인해야 합니다"
    return "verified", "인용 검사 통과"


def _source(pdf_bytes: bytes, n_pages: int, url: str | None, title: str | None) -> dict[str, Any]:
    return {"doc_hash": doc_hash(pdf_bytes), "pages": n_pages, "url": url, "title": title}


def add_manual(part_id: str, spec: str, value: float, unit: str, pdf_bytes: bytes, page: int, quote: str,
               kind: str = "typ", conditions: str = "", url: str | None = None, title: str | None = None,
               from_figure: bool = False) -> dict[str, Any]:
    """사람이 쪽·인용을 직접 넣는 경로 (AI 없음). 인용은 기계로 검사한다. 실패해도 감사용으로 기록한다."""
    pages = page_texts(pdf_bytes)
    status, why = judge(spec, value, page, quote, pages, from_figure)
    return catalog.add_evidence({
        "part_id": part_id, "spec": spec, "value": value, "unit": unit, "kind": kind,
        "conditions": conditions, "page": page, "quote": quote, "status": status, "why": why,
        "source": _source(pdf_bytes, len(pages), url, title), "by": "human",
    })


# ------------------------------------------------------------------ AI 경로 (2단계)
NORMALIZE_SCHEMA = {
    "type": "object",
    "properties": {"specs": {"type": "array", "items": {
        "type": "object",
        "properties": {
            "spec": {"type": "string"}, "value": {"type": "number"}, "unit": {"type": "string"},
            "kind": {"type": "string", "enum": list(VALUE_KINDS)}, "conditions": {"type": "string"},
            "page": {"type": "integer"}, "quote": {"type": "string"}, "from_figure": {"type": "boolean"},
        },
        "required": ["spec", "value", "unit", "kind", "conditions", "page", "quote", "from_figure"],
        "additionalProperties": False}}},
    "required": ["specs"], "additionalProperties": False,
}


def extract_with_ai(part_id: str, pdf_bytes: bytes, llm: Any, url: str | None = None,
                    title: str | None = None, log: list | None = None) -> list[dict[str, Any]]:
    """AI 2단계 추출. 결과는 모두 근거 저장소에 기록되고(거절 포함), 확인 전 값은 쓰이지 않는다."""
    part = catalog.get(part_id)
    if part is None:
        raise ValueError(f"카탈로그에 없는 부품: {part_id}")
    keys = catalog.numeric_spec_keys(part)
    pages = page_texts(pdf_bytes)
    # 1단계: 인용 켠 추출 (구조화 출력 없이)
    cited = llm.cite(pdf_bytes=pdf_bytes, engine="E4", log=log,
                     prompt=f"이 데이터시트에서 다음 사양의 값을 조건과 함께 찾아 원문을 인용하세요: {', '.join(keys)}. "
                            "표에 min/typ/max 가 있으면 모두 적으세요.")
    if not cited:
        return []
    cited_quotes = [c["cited_text"] for c in cited["citations"]]
    # 2단계: 별도 호출에서 정규화 (구조화 출력)
    norm = llm.json(system="데이터시트 인용을 사양 표로 정규화한다. 인용에 없는 값은 만들지 않는다. quote 에는 인용문 일부를 글자 그대로 복사한다.",
                    prompt=f"사양 이름 후보: {keys}\n인용 추출 결과:\n{cited['text']}\n인용 목록: {cited['citations']}",
                    schema=NORMALIZE_SCHEMA, engine="E4", log=log)
    out = []
    for s in (norm or {}).get("specs", []):
        status, why = judge(s["spec"], s["value"], s["page"], s["quote"], pages, s["from_figure"])
        if status != "rejected" and not any(_norm(s["quote"]) in _norm(q) for q in cited_quotes):
            status, why = "rejected", "정규화 단계의 인용이 1단계 인용에 없습니다"
        out.append(catalog.add_evidence({
            "part_id": part_id, "spec": s["spec"], "value": s["value"], "unit": s["unit"], "kind": s["kind"],
            "conditions": s["conditions"], "page": s["page"], "quote": s["quote"], "status": status, "why": why,
            "source": _source(pdf_bytes, len(pages), url, title), "by": "ai",
        }))
    return out
