"""E4 카탈로그·구매 — 프로젝트의 부품에 근거(Evidence)를 붙이고, 구매 정보를 점검한다.

설계서: E4 는 대화형 에이전트가 아니라 서비스. AI 는 데이터시트 사양 추출(배치 작업)에만 쓴다
(services/datasheet.py, CLI `catalog ingest`). 이 엔진은 프로젝트 그래프 쪽 일만 한다.

일반 코드가 하는 일:
  - 부품 동일성: PartInstance 의 catalog_id 가 카탈로그에 있는지, 사본(snapshot)이 지금 카탈로그와 같은지
    (다르면 조용히 고치지 않고 알린다)
  - 확인된 데이터시트 근거 → Evidence 노드 + PartInstance -cites-> Evidence
    (문서는 E13 관문에 register_document 로 등록: 해시·쪽수가 맞아야 '데이터시트 확인'으로 인정)
  - 구매 링크 점검: 링크 없음·확인 날짜 없음·30일 지남, 해외 조달(소요일, 결제 후 취소 불가)
  - 제휴 링크 고지, 혼합 금지 출처(유통사 API) 분리 표시
  - 카탈로그에 없는 블록: 데이터시트를 넣어 근거를 만드는 방법 안내 (닫힌 카탈로그)

쓰는 노드: Evidence, Issue      연결: PartInstance -cites-> Evidence
"""
from __future__ import annotations

from datetime import date
from typing import Any

from ..services import catalog
from . import e13_verify
from .base import Engine, RunResult, Task


def _register(src: dict[str, Any]) -> None:
    """E13 관문에 문서 등록 (관문에 그 함수가 있을 때)."""
    fn = getattr(e13_verify, "register_document", None)
    if fn:
        fn(src["doc_hash"], pages=src["pages"], url=src.get("url"))


class CatalogEngine(Engine):
    code = "E4"
    name = "카탈로그·구매"
    view = "electrical"
    recomputes_all = True

    def execute(self, task: Task) -> RunResult:
        g = self.graph
        insts = sorted(g.by_type("PartInstance"), key=lambda x: x["id"])
        specs = g.by_type("PartSpec")
        if not insts and not specs:
            return RunResult(self.code, "skipped", "부품이 아직 없습니다. E3 를 먼저 실행하세요.")
        self.read_view()
        today = g.profile.get("today") or date.today().isoformat()

        p = self.new_patch("부품 근거 연결과 구매 정보 점검")
        have_ev = {e.get("catalog_ev_id"): e for e in g.by_type("Evidence") if e.get("catalog_ev_id")}
        issues: dict[tuple[str, tuple[str, ...]], dict[str, Any]] = {}

        def issue(rule: str, sev: str, targets: list[str], msg: str, **extra: Any) -> None:
            issues[(rule, tuple(sorted(targets)))] = {"type": "Issue", "rule_id": rule, "severity": sev,
                                                      "targets": sorted(targets), "message": msg, "state": "open",
                                                      "verified": "rule", **extra}

        n_ev = 0
        affiliate = False
        # 카탈로그 조회는 묶어서 도구 호출 한 번 (부품이 많아도 12회 상한을 넘지 않게 — 예전에는 6개 넘으면 세지 않았다)
        found = self.tool("catalog.get", lambda: {i["id"]: catalog.get(i["catalog_id"]) for i in insts
                                                   if i.get("catalog_id")}) if insts else {}
        for inst in insts:
            pid = inst["id"]
            if inst.get("origin") == "ai_proposed" or not inst.get("catalog_id"):
                # 카탈로그 밖 AI 제안 부품 (E3 1-D): 대조할 카탈로그 항목이 없다 — 막지 않고 확인 요청만
                issue("E4-AI-PROPOSED", "warning", [pid],
                      f"{inst['name']}: AI 제안 · 미검증 부품입니다. 데이터시트로 수치를 확인한 뒤 카탈로그에 추가하세요.")
                continue
            part = found[pid]
            if part is None:
                issue("E4-ID-MISSING", "error", [pid], f"{inst['name']}: 카탈로그에 없는 부품 ID {inst['catalog_id']}")
                continue
            # 사본이 지금 카탈로그와 다른가 (카탈로그 갱신) — 자동으로 바꾸지 않고 알림
            snap = {k: v for k, v in (inst.get("snapshot") or {}).items() if k != "catalog_version"}
            now = {k: v for k, v in catalog.snapshot(part).items() if k != "catalog_version"}
            if snap and snap != now:
                changed = sorted(k for k in set(snap) | set(now) if snap.get(k) != now.get(k))
                issue("E4-SNAPSHOT-DRIFT", "warning", [pid],
                      f"{inst['name']}: 고른 뒤 카탈로그가 바뀌었습니다 ({', '.join(changed)}). "
                      "부품을 다시 고르려면 E3 를 다시 실행하세요.", changed=changed)
            # 확인된 데이터시트 근거
            keys = catalog.numeric_spec_keys(part)
            verified = catalog.evidence_for(part["id"])
            for ev in verified:
                _register(ev["source"])
                if ev["id"] in have_ev:
                    ref = have_ev[ev["id"]]["id"]
                else:
                    ref = f"$ev_{pid}_{ev['id']}"
                    p.add_node({"id": ref, "type": "Evidence", "catalog_ev_id": ev["id"], "part_id": part["id"],
                                "source": {k: ev["source"].get(k) for k in ("doc_hash", "url", "title")},
                                "page": ev["page"], "quote": ev["quote"], "conditions": ev.get("conditions", ""),
                                "value": {"spec": ev["spec"], "value": ev["value"], "unit": ev["unit"],
                                          "kind": ev.get("kind", "typ")}})
                    have_ev[ev["id"]] = {"id": ref}
                    n_ev += 1
                if (pid, "cites", ref) not in g.edges:
                    p.add_edge(pid, "cites", ref)
            # 값이 카탈로그와 같은 근거만 '확인됨'으로 센다. 다르면 카탈로그를 고쳐야 하므로 경고
            covered = sorted({e["spec"] for e in verified if catalog.evidence_matches(part, e)} & set(keys))
            bad_ev = catalog.evidence_mismatches(part)
            if bad_ev:
                issue("E4-EVIDENCE-MISMATCH", "warning", [pid],
                      f"{inst['name']}: 데이터시트 값이 카탈로그와 다릅니다 — " +
                      ", ".join(f"{m['spec']} 카탈로그 {m['catalog']} / 데이터시트 {m['evidence']} {m['unit'] or ''}".rstrip()
                                for m in bad_ev) + ". 카탈로그를 고친 뒤 E3 를 다시 실행하세요.",
                      mismatches=bad_ev)
            pending = [e for e in catalog.evidence_for(part["id"], "pending_review")]
            if keys and len(covered) < len(keys):
                issue("E4-EVIDENCE", "info", [pid],
                      f"{inst['name']}: 사양 {len(keys)}개 중 {len(covered)}개만 데이터시트로 확인됨 "
                      f"(나머지는 '추정'). 검수 대기 {len(pending)}개.",
                      covered=covered, missing=sorted(set(keys) - set(covered)))
            # 구매 정보
            offer = inst.get("offer") or catalog.best_offer(part)
            if offer:
                probs = catalog.offer_freshness(offer, today)
                if probs:
                    issue("E4-LINK", "info", [pid], f"{inst['name']}: " + "; ".join(probs))
                if not offer.get("domestic"):
                    issue("E4-OVERSEAS", "warning", [pid],
                          f"{inst['name']}: 해외 조달 약 {offer.get('lead_days')}일, 결제 후 취소·반품 불가.")
                affiliate |= bool(offer.get("affiliate"))
            for panel in catalog.offer_panels(part):
                if not panel["mixed"]:
                    issue("E4-MIX", "info", [pid], f"{inst['name']}: {panel['attribution']} 가격은 이용 조건상 다른 "
                                                   "판매처와 한 표에 섞지 않고 출처를 밝혀 따로 보여야 합니다.")
        if affiliate:
            issue("E4-AFFILIATE", "info", [i["id"] for i in insts],
                  "구매 목록에 제휴 링크가 있습니다. 목록 맨 위에 '구매 시 수수료를 받습니다'를 분명히 표시해야 합니다.")
        for s in specs:
            if s.get("unverified"):
                issue("E4-NOT-IN-CATALOG", "warning", [s["block"]],
                      f"{s['block']}: {s.get('reason', '카탈로그에 없음')} 데이터시트 PDF 가 있으면 "
                      "`python -m hwcopilot catalog evidence ...` 로 근거를 넣고 카탈로그에 추가하세요.")

        # 이슈 반영: 새로 생긴 것은 추가, 같은 것은 그대로, 사라진 것은 resolved
        existing = {(i["rule_id"], tuple(sorted(i["targets"]))): i for i in g.by_type("Issue")
                    if i.get("owner") == self.code}
        for key, node in issues.items():
            ex = existing.get(key)
            if ex is None:
                p.add_node(node)
            else:
                changed = {k: v for k, v in node.items() if k != "type" and ex.get(k) != v}
                if changed:
                    p.update(ex["id"], **changed)
        for key, ex in existing.items():
            if key not in issues and ex.get("state") != "resolved":
                p.update(ex["id"], state="resolved")

        if not p.ops:
            return RunResult(self.code, "ok", "바뀐 것 없음")
        res = self.propose(p)
        if not res.ok:
            return RunResult(self.code, "needs_review", "관문 반려:\n" + res.errors_text(), issues=res.issues)
        open_issues = [i for i in g.by_type("Issue") if i.get("owner") == self.code and i.get("state") == "open"]
        by_sev = {s: sum(i["severity"] == s for i in open_issues) for s in ("error", "warning", "info")}
        status = "needs_review" if by_sev["error"] else "ok"
        return RunResult(self.code, status,
                         f"근거 {n_ev}개 연결, 점검 결과 오류 {by_sev['error']} · 경고 {by_sev['warning']} · 안내 {by_sev['info']}",
                         revs=[res.rev or 0], issues=open_issues)


ENGINE = CatalogEngine
