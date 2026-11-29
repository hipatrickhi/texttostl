"""E4 카탈로그·구매 테스트: 근거 파이프라인, MPN 동일성, 판매처 조건, 프로젝트 점검."""
import pytest

from hwcopilot.engines.e0_orchestrator import Orchestrator
from hwcopilot.graph import ProjectGraph
from hwcopilot.services import catalog, datasheet


def make_pdf(pages: list[str]) -> bytes:
    """텍스트만 있는 최소 PDF (pypdf 로 다시 읽을 수 있음)."""
    objs = ["<< /Type /Catalog /Pages 2 0 R >>", None, "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    kids = []
    for text in pages:
        stream = f"BT /F1 10 Tf 20 700 Td ({text}) Tj ET"
        objs.append(f"<< /Length {len(stream)} >>\nstream\n{stream}\nendstream")
        content_no = len(objs)
        objs.append(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents {content_no} 0 R "
                    f"/Resources << /Font << /F1 3 0 R >> >> >>")
        kids.append(len(objs))
    objs[1] = f"<< /Type /Pages /Kids [{' '.join(f'{k} 0 R' for k in kids)}] /Count {len(kids)} >>"
    out = b"%PDF-1.4\n"
    offsets = []
    for i, o in enumerate(objs, 1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n{o}\nendobj\n".encode("latin-1")
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
    for off in offsets:
        out += f"{off:010d} 00000 n \n".encode()
    out += f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return out


PDF = make_pdf(["TB6612FNG Driver IC", "Motor supply voltage VM 4.5 to 13.5 V", "Output current Iout 1.2 A average"])


@pytest.fixture(autouse=True)
def temp_evidence(tmp_path, monkeypatch):
    monkeypatch.setattr(catalog, "EVIDENCE_FILE", tmp_path / "evidence.json")


class FakeLLM:
    def __init__(self, cite, norm):
        self._cite, self._norm = cite, norm

    def available(self):
        return True

    def cite(self, **kw):
        return self._cite

    def json(self, **kw):
        return self._norm


# ---------------------------------------------------------------- 근거 파이프라인
def test_pdf_pages_and_quote_check():
    pages = datasheet.page_texts(PDF)
    assert len(pages) == 3
    assert datasheet.quote_on_page(pages, 2, "VM 4.5 to 13.5 V")
    assert not datasheet.quote_on_page(pages, 3, "VM 4.5 to 13.5 V")   # 다른 쪽
    assert not datasheet.quote_on_page(pages, 9, "anything")


def test_manual_evidence_status():
    ev = datasheet.add_manual("cat:driver/tb6612fng_module", "vm_min", 4.5, "V", PDF, 2, "VM 4.5 to 13.5 V")
    assert ev["status"] == "verified" and ev["source"]["doc_hash"].startswith("sha256:")
    safety = datasheet.add_manual("cat:driver/tb6612fng_module", "vm_max", 13.5, "V", PDF, 2, "VM 4.5 to 13.5 V")
    assert safety["status"] == "pending_review"          # 안전 정격은 사람 검수
    wrong = datasheet.add_manual("cat:driver/tb6612fng_module", "i_cont_a", 1.5, "A", PDF, 3, "Iout 1.2 A")
    assert wrong["status"] == "rejected"                 # 인용에 1.5 가 없음
    assert [e["id"] for e in catalog.review_queue()] == [safety["id"]]
    catalog.set_evidence_status(safety["id"], "verified", "지도교사")
    assert {e["spec"] for e in catalog.evidence_for("cat:driver/tb6612fng_module")} == {"vm_min", "vm_max"}


def test_ai_extraction_two_steps_rejects_invented_quotes():
    cite = {"text": "VM is 4.5 to 13.5 V", "citations": [{"cited_text": "Motor supply voltage VM 4.5 to 13.5 V", "page": 2}]}
    norm = {"specs": [
        {"spec": "vm_min", "value": 4.5, "unit": "V", "kind": "min", "conditions": "", "page": 2,
         "quote": "VM 4.5 to 13.5 V", "from_figure": False},
        {"spec": "i_cont_a", "value": 1.2, "unit": "A", "kind": "typ", "conditions": "", "page": 3,
         "quote": "Iout 1.2 A", "from_figure": False},   # 쪽에는 있지만 1단계 인용에 없음 → 거절
        {"spec": "drop_v", "value": 0.5, "unit": "V", "kind": "typ", "conditions": "", "page": 2,
         "quote": "drop 0.5 V", "from_figure": False},   # 원문에 없음 → 거절
    ]}
    out = datasheet.extract_with_ai("cat:driver/tb6612fng_module", PDF, FakeLLM(cite, norm))
    assert [e["status"] for e in out] == ["verified", "rejected", "rejected"]
    assert "1단계" in out[1]["why"]


def test_part_grade_becomes_datasheet_only_when_all_numbers_verified():
    part = catalog.get("cat:driver/tb6612fng_module")
    assert catalog.part_grade(part) == "estimate"
    for k in catalog.numeric_spec_keys(part):
        catalog.add_evidence({"part_id": part["id"], "spec": k, "value": part["specs"][k], "unit": "-",
                              "source": {"doc_hash": "sha256:" + "a" * 64, "pages": 3}, "page": 1, "quote": "x",
                              "status": "verified"})
    assert catalog.part_grade(part) == "datasheet"


def test_evidence_entry_validation():
    with pytest.raises(ValueError):
        catalog.add_evidence({"part_id": "cat:mcu/rpi_pico", "spec": "i_typ_a", "value": 1, "unit": "A",
                              "source": {"doc_hash": "md5:xx", "pages": 1}, "page": 1, "quote": "q", "status": "verified"})
    with pytest.raises(ValueError):
        catalog.add_evidence({"part_id": "cat:nope", "spec": "x", "value": 1, "unit": "A",
                              "source": {"doc_hash": "sha256:" + "0" * 64, "pages": 1}, "page": 1, "quote": "q",
                              "status": "verified"})


# ---------------------------------------------------------------- 동일성·판매처 조건
def test_mpn_exact_vs_possible():
    assert catalog.match_mpn("tb6612fng")["exact"] == ["cat:driver/tb6612fng_module"]
    m = catalog.match_mpn("MS5837 30BA")       # 구두점만 다름 → 후보일 뿐
    assert m["exact"] == [] and m["possible"] == ["cat:sensor/ms5837_30ba"]
    assert catalog.match_mpn("NOPE-123") == {"exact": [], "possible": []}


def test_source_policies_from_report():
    assert catalog.source_policy("mouser")["storable"] is False
    assert catalog.source_policy("nexar")["cache_hours"] == 24
    assert catalog.source_policy("pololu")["storable"] is True
    with pytest.raises(KeyError):
        catalog.source_policy("scraped_mall")
    part = {"offers": [{"source": "manual", "price_krw": [1, 2]}, {"source": "digikey", "price_krw": [1, 2]}]}
    panels = catalog.offer_panels(part)
    assert panels[0]["mixed"] is True and panels[1] == {"source": "digikey", "attribution": "DigiKey",
                                                         "offers": [part["offers"][1]], "mixed": False}


def test_offer_freshness():
    o = {"url": None, "checked_on": None}
    assert len(catalog.offer_freshness(o, "2026-11-29")) == 2
    o = {"url": "https://example.com", "checked_on": "2026-09-01"}
    assert "30일" in catalog.offer_freshness(o, "2026-11-29")[0]
    assert catalog.offer_freshness({"url": "https://e.com", "checked_on": "2026-11-20"}, "2026-11-29") == []


# ---------------------------------------------------------------- 프로젝트 점검 (엔진)
def run(brief):
    g = ProjectGraph()
    o = Orchestrator(g)
    res = {r.engine: r for r in o.start(brief, {"today": "2026-11-29"})}
    return g, o, res


def issues(g, rule):
    return [i for i in g.by_type("Issue") if i["rule_id"] == rule and i["state"] == "open"]


def test_e4_flags_links_and_evidence_gaps():
    g, _o, res = run("로봇카")
    assert res["E4"].status == "ok"
    n_parts = len(g.by_type("PartInstance"))
    assert len(issues(g, "E4-LINK")) == n_parts       # 견본 카탈로그는 확인된 링크가 하나도 없음
    assert len(issues(g, "E4-EVIDENCE")) == n_parts    # 모든 사양이 추정


def test_e4_attaches_verified_evidence_with_cites_edge():
    datasheet.add_manual("cat:driver/tb6612fng_module", "vm_min", 4.5, "V", PDF, 2, "VM 4.5 to 13.5 V")
    # TB6612 가 고정되도록 사용자가 드라이버를 지정
    g, o, _ = run("로봇카")
    drv = next(p for p in g.by_type("PartInstance") if p["role"] == "motor_driver")
    o.change(drv["id"], catalog_id="cat:driver/tb6612fng_module")
    o.enqueue_all("again")
    o.run()
    evs = [e for e in g.by_type("Evidence") if e["part_id"] == "cat:driver/tb6612fng_module"]
    assert len(evs) == 1 and evs[0]["page"] == 2 and evs[0]["source"]["doc_hash"].startswith("sha256:")
    assert (drv["id"], "cites", evs[0]["id"]) in g.edges


def test_e4_overseas_and_not_in_catalog():
    g, _o, _ = run("수심 3 m 수중 드론, 2027-06-01까지")   # 여유 → 해외 T200 허용
    assert issues(g, "E4-OVERSEAS")
    g2, _o, _ = run("릴레이로 펌프를 켜는 장치")
    assert issues(g2, "E4-NOT-IN-CATALOG")


def test_e4_snapshot_drift_is_reported_not_fixed(monkeypatch):
    g, o, _ = run("로봇카")
    m = next(p for p in g.by_type("PartInstance") if p["role"] == "drive_motor")
    original = catalog.get(m["catalog_id"])
    changed = dict(original, name=original["name"] + " (개정)")
    monkeypatch.setattr(catalog, "get", lambda pid: changed if pid == m["catalog_id"] else original if False else
                        next((p for p in catalog.all_parts() if p["id"] == pid), None))
    from hwcopilot.engines.e4_catalog import CatalogEngine
    from hwcopilot.engines.base import Task
    CatalogEngine(g).run(Task("recheck"))
    drift = issues(g, "E4-SNAPSHOT-DRIFT")
    assert drift and "name" in drift[0]["changed"]
    assert g.nodes[m["id"]]["snapshot"]["name"] == original["name"]   # 사본은 그대로


def test_e4_rerun_idempotent():
    g, o, _ = run("로봇카")
    rev = g.rev
    o.enqueue_all("again")
    o.run()
    assert g.rev == rev
