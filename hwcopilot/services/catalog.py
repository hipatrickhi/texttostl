"""E4 카탈로그·구매 서비스 — 닫힌 부품 DB, 근거(Evidence) 저장소, 판매처 조건, 부품 동일성.

E3 가 쓰는 계약 (바꾸면 E3 테스트가 깨짐): search / get / offers / best_offer / snapshot / custom_roles
E4 가 더한 것: part_grade, evidence_for, add_evidence, review_queue, set_evidence_status,
              match_mpn, source_policy, offer_panels, offer_freshness

조사 보고서 원칙:
  - 닫힌 세계: 카탈로그에 없는 부품은 지어내지 않는다.
  - 정규 부품(제조사+MPN[+GTIN]) + 별칭 표 + 판매처별 Offer 행. MPN 없는 모듈은 범용 부품 클래스.
  - 정확 일치만 같은 부품으로 본다. 구두점만 다른 MPN 은 "후보"일 뿐 사람이 확인한다
    (Octopart 검색은 퍼지 매칭이라 ASV-18432MHZ-EJ-T 에 ASV-18.432MHZ-EJ-T 가 나올 수 있음).
  - 유통사 API 데이터는 저장·혼합 금지 조항이 있어 출처별 패널로 따로 보여 준다 (sources.json).
  - 사양 숫자는 데이터시트 쪽 번호·인용과 함께만 '확인됨'이 된다. 안전 관련 정격은 사람 검수.
"""
from __future__ import annotations

import json
import re
from datetime import date
from functools import lru_cache
from pathlib import Path
from typing import Any

DATA_DIR = Path(__file__).resolve().parent.parent / "data" / "catalog"
CATALOG_FILE = DATA_DIR / "parts.json"
SOURCES_FILE = DATA_DIR / "sources.json"
EVIDENCE_FILE = DATA_DIR / "evidence.json"   # 테스트에서 바꿔 끼울 수 있음

LINK_MAX_AGE_DAYS = 30
EVIDENCE_STATUSES = ("verified", "pending_review", "rejected")


# ------------------------------------------------------------------ 부품
@lru_cache(maxsize=1)
def _load() -> dict[str, Any]:
    return json.loads(CATALOG_FILE.read_text(encoding="utf-8"))


def all_parts() -> list[dict[str, Any]]:
    return _load()["parts"]


def version() -> str | None:
    return _load().get("version")


def custom_roles() -> set[str]:
    return {k for k in _load().get("custom_roles", {}) if not k.startswith("_")}


def get(part_id: str) -> dict[str, Any] | None:
    return next((p for p in all_parts() if p["id"] == part_id), None)


def offers(part: dict[str, Any], domestic_only: bool = False) -> list[dict[str, Any]]:
    """구매 가능한 Offer. domestic_only 이면 국내 재고 Offer 만."""
    return [o for o in part.get("offers", []) if o.get("domestic") or not domestic_only]


def best_offer(part: dict[str, Any], domestic_only: bool = False) -> dict[str, Any] | None:
    """국내 우선, 그다음 가격 하한이 낮은 Offer."""
    cands = offers(part, domestic_only)
    if not cands:
        return None
    return sorted(cands, key=lambda o: (not o.get("domestic"), o["price_krw"][0], o.get("lead_days", 99)))[0]


def search(role: str, tags: dict[str, Any] | None = None, domestic_only: bool = False) -> list[dict[str, Any]]:
    """역할이 맞고, 태그 조건을 만족하고, 살 수 있는 Offer 가 있는 부품. 순서는 id 순 (결정론적)."""
    out = []
    for p in all_parts():
        if role not in p["roles"]:
            continue
        if tags and any(p.get("tags", {}).get(k) != v for k, v in tags.items()):
            continue
        if not offers(p, domestic_only):
            continue
        out.append(p)
    return sorted(out, key=lambda p: p["id"])


def snapshot(part: dict[str, Any]) -> dict[str, Any]:
    """프로젝트에 복사해 둘 사본 (카탈로그가 나중에 바뀌어도 진행 중인 프로젝트가 조용히 바뀌지 않게)."""
    return {k: v for k, v in part.items() if k != "offers"} | {"catalog_version": version()}


# ------------------------------------------------------------------ 동일성 (MPN)
def _norm_mpn(s: str) -> str:
    return re.sub(r"\s+", "", s).upper()


def _loose_mpn(s: str) -> str:
    return re.sub(r"[\s\-._/]", "", s).upper()


def match_mpn(query: str, maker: str | None = None) -> dict[str, list[str]]:
    """exact: 대소문자·공백만 다른 정확 일치 (자동으로 같은 부품). possible: 구두점까지 지우면 같은 것
    (사람 확인 필요, 자동 연결 금지)."""
    exact, possible = [], []
    q, ql = _norm_mpn(query), _loose_mpn(query)
    for p in all_parts():
        if maker and p.get("maker") and p["maker"].lower() != maker.lower():
            continue
        names = [p["mpn"]] if p.get("mpn") else []
        names += p.get("aliases", [])
        if any(_norm_mpn(n) == q for n in names):
            exact.append(p["id"])
        elif any(_loose_mpn(n) == ql for n in names):
            possible.append(p["id"])
    return {"exact": exact, "possible": possible}


# ------------------------------------------------------------------ 판매처 조건
@lru_cache(maxsize=1)
def _sources() -> dict[str, Any]:
    return json.loads(SOURCES_FILE.read_text(encoding="utf-8"))["sources"]


def source_policy(source: str) -> dict[str, Any]:
    pol = _sources().get(source)
    if pol is None:
        raise KeyError(f"등록되지 않은 데이터 출처: {source}")
    return pol


def offer_panels(part: dict[str, Any]) -> list[dict[str, Any]]:
    """화면 표시용. 혼합 금지 출처는 출처 표기를 붙여 따로 패널로 낸다 (여러 유통사 가격을 한 표에 섞지 않음)."""
    shared, panels = [], []
    for o in part.get("offers", []):
        pol = source_policy(o.get("source", "manual"))
        if pol["mixing_allowed"]:
            shared.append(o)
        else:
            panels.append({"source": o["source"], "attribution": pol["attribution"], "offers": [o], "mixed": False})
    if shared:
        panels.insert(0, {"source": "combined", "attribution": None, "offers": shared, "mixed": True})
    return panels


def offer_freshness(offer: dict[str, Any], today: str) -> list[str]:
    """구매 링크 상태 문제 목록 (빈 목록이면 문제 없음)."""
    problems = []
    if not offer.get("url"):
        problems.append("구매 링크가 없습니다 (사람이 확인해 넣어야 함)")
    if not offer.get("checked_on"):
        problems.append("가격·재고를 확인한 날짜가 없습니다")
    elif (date.fromisoformat(today) - date.fromisoformat(offer["checked_on"])).days > LINK_MAX_AGE_DAYS:
        problems.append(f"확인한 지 {LINK_MAX_AGE_DAYS}일이 넘었습니다 ({offer['checked_on']})")
    pol = _sources().get(offer.get("source", "manual"), {})
    if pol.get("cache_hours") == 0 and offer.get("cached"):
        problems.append(f"{pol['name']} 데이터는 저장·캐시할 수 없습니다 (실시간 조회 전용)")
    elif pol.get("cache_hours") and offer.get("checked_on"):
        # 출처 이용 조건의 캐시 허용 시간이 지났으면 다시 조회해야 한다 (30일 규칙보다 짧을 수 있음)
        age_h = (date.fromisoformat(today) - date.fromisoformat(offer["checked_on"])).days * 24
        if age_h > pol["cache_hours"]:
            problems.append(f"{pol['name']} 데이터는 {pol['cache_hours']}시간까지만 보관할 수 있습니다 "
                            f"({offer['checked_on']} 조회). 다시 조회하세요")
    return problems


# ------------------------------------------------------------------ 근거(Evidence) 저장소
def _ev_load() -> dict[str, Any]:
    if EVIDENCE_FILE.exists():
        return json.loads(EVIDENCE_FILE.read_text(encoding="utf-8"))
    return {"evidence": []}


def _ev_save(d: dict[str, Any]) -> None:
    EVIDENCE_FILE.parent.mkdir(parents=True, exist_ok=True)
    EVIDENCE_FILE.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")


def evidence_for(part_id: str, status: str | None = "verified") -> list[dict[str, Any]]:
    return [e for e in _ev_load()["evidence"] if e["part_id"] == part_id and (status is None or e["status"] == status)]


def add_evidence(entry: dict[str, Any]) -> dict[str, Any]:
    """근거 한 줄 추가. 필수: part_id, spec, value, unit, page, quote, status,
    source{doc_hash("sha256:<64hex>"), pages, url?, title?}  — E13 관문의 Evidence 형식과 같다."""
    for k in ("part_id", "spec", "value", "unit", "source", "page", "quote", "status"):
        if k not in entry:
            raise ValueError(f"근거에 {k} 가 없습니다")
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", entry["source"].get("doc_hash", "")):
        raise ValueError("source.doc_hash 는 'sha256:<64자리 16진수>' 형식이어야 합니다")
    if entry["status"] != "rejected" and not (1 <= int(entry["page"]) <= int(entry["source"].get("pages", 0))):
        raise ValueError("page 가 문서 쪽수 범위 밖입니다")
    if entry["status"] not in EVIDENCE_STATUSES:
        raise ValueError(f"잘못된 상태: {entry['status']}")
    if get(entry["part_id"]) is None:
        raise ValueError(f"카탈로그에 없는 부품: {entry['part_id']}")
    d = _ev_load()
    entry = dict(entry)
    entry["id"] = f"ev{len(d['evidence']) + 1:04d}"
    d["evidence"].append(entry)
    _ev_save(d)
    return entry


def review_queue() -> list[dict[str, Any]]:
    return [e for e in _ev_load()["evidence"] if e["status"] == "pending_review"]


def set_evidence_status(ev_id: str, status: str, reviewer: str) -> dict[str, Any]:
    if status not in EVIDENCE_STATUSES:
        raise ValueError(status)
    d = _ev_load()
    e = next(x for x in d["evidence"] if x["id"] == ev_id)
    e["status"] = status
    e["reviewer"] = reviewer
    _ev_save(d)
    return e


def numeric_spec_keys(part: dict[str, Any]) -> list[str]:
    return sorted(k for k, v in part.get("specs", {}).items()
                  if isinstance(v, (int, float)) and not isinstance(v, bool))


EVIDENCE_REL_TOL = 0.02   # 근거 값과 카탈로그 값이 이만큼 안에서 같아야 '확인됨'


def _spec_unit(key: str) -> str | None:
    """카탈로그 사양 키의 단위 (키 이름 규칙). 모르면 None."""
    if key.endswith("_mah"):
        return "mAh"
    if key.endswith("_kgcm"):
        return "kgf*cm"
    if key.endswith("_a"):
        return "A"
    if key.endswith("_v") or key.startswith(("v_", "vm_", "vin_", "vout_", "supply_", "logic_")):
        return "V"
    if key.endswith("_rpm"):
        return "rpm"
    return None


def evidence_matches(part: dict[str, Any], ev: dict[str, Any]) -> bool:
    """근거 값이 카탈로그 사양 숫자와 같은가 (단위가 다르면 pint 로 바꿔 비교, 못 바꾸면 그대로)."""
    cat = part.get("specs", {}).get(ev.get("spec"))
    if not isinstance(cat, (int, float)) or isinstance(cat, bool):
        return False
    v = float(ev["value"])
    want, unit = _spec_unit(ev["spec"]), str(ev.get("unit") or "").strip()
    if want and unit and unit != want and _ureg() is not None:
        try:
            v = float(_ureg().Quantity(v, unit).to(want).magnitude)
        except Exception:  # noqa: BLE001 — 모르는 단위 표기는 숫자 그대로 비교
            pass
    return abs(v - cat) <= EVIDENCE_REL_TOL * max(abs(cat), 1e-12)


@lru_cache(maxsize=1)
def _ureg():
    try:
        import pint
        return pint.UnitRegistry()
    except ImportError:  # pragma: no cover
        return None


def evidence_mismatches(part: dict[str, Any]) -> list[dict[str, Any]]:
    """확인된 근거 중 카탈로그 숫자와 다른 것 (카탈로그를 고쳐야 함 — 조용히 '확인됨'으로 두지 않는다)."""
    return [{"spec": e["spec"], "catalog": part.get("specs", {}).get(e["spec"]), "evidence": e["value"],
             "unit": e.get("unit"), "ev_id": e.get("id")}
            for e in evidence_for(part["id"]) if e["spec"] in numeric_spec_keys(part) and not evidence_matches(part, e)]


def part_grade(part: dict[str, Any]) -> str:
    """숫자 사양이 모두 확인된 근거를 가지고 그 값이 카탈로그와 같으면 datasheet, 아니면 카탈로그 표기(대개 estimate)."""
    keys = numeric_spec_keys(part)
    have = {e["spec"] for e in evidence_for(part["id"]) if evidence_matches(part, e)}
    if keys and set(keys) <= have:
        return "datasheet"
    return part.get("data_grade", "estimate")
