"""E13 검증·출처 계층 — 검증 관문.

모든 패치는 Gate.submit() 을 통과해야 그래프에 반영된다 (원칙 2: AI는 제안하고 코드가 승인한다).
관문은 엔진별 규칙을 모른다. 엔진은 register_rule / register_calc / register_document 로 꽂는다.
AI 를 쓰지 않는다 (설계서: E13 의 AI 부분 "없음").

검사 (error 는 거부, warning·info 는 반영하되 결과에 남김)
  G-001 기준 버전 충돌     기준 rev 이후 같은 노드가 바뀌었으면 거부
  G-002 종류·필수 필드·ID  없는 노드 종류, 필수 필드 누락·삭제(unset), 중복 ID, 없는 노드, 알 수 없는 연산
  G-003 소유권             소유 엔진만 쓴다 (사용자는 모두)
  G-004 잠긴 값 보호       사용자가 정한 값(locked_fields, status=locked)은 엔진이 바꾸거나 지울 수 없다
  G-005 연결               연결 종류, 끝점 존재, cites 의 끝은 Evidence
  G-006 출처 없는 숫자     사양 숫자(SOURCED_NUMERIC_KEYS)가 있는데 확인된 Evidence 가 없으면 verified -> ai_estimate
  G-007 규칙 검사기        등록된 규칙의 error 가 새로 생기면 거부 (이미 있던 error 는 막지 않음)
  G-008 계산 재검증        등록된 계산기로 다시 계산해 값이 다르면 거부
  G-009 Evidence 검사      출처 문서 해시 형식, 쪽 번호, 등록 문서의 쪽 범위, 가리키는 Evidence 의 존재
  G-010 추정 전파          calcs[].from 에 추정 노드가 있으면 그 계산은 "추정", calcs[].to 노드도 ai_estimate

출처(Evidence) 형식 — 설계서 스키마 "source(문서 해시와 URL), page, value, conditions"
  {"type": "Evidence", "source": {"doc_hash": "sha256:<64자리 16진수>", "url": "...", "title": "..."},
   "page": 12, "value": {"v_max": 7.2}, "conditions": "Ta=25°C"}
  확인된 출처 = 해시 형식이 맞고 + register_document() 로 등록된 문서이고 + 쪽 번호가 1 이상 그 문서 쪽 수 이하.
  관문이 Evidence.verified 를 정한다: 확인됨 -> "datasheet", 아니면 "unverified" (+ warning).
  노드가 Evidence 를 가리키는 길: cites 연결, 노드 안 "evidence" 필드(문자열/목록, interfaces·mech 안 포함),
  patch.sources. "snapshot"(카탈로그 사본) 안은 보지 않는다.

계산 기록 (patch.calcs) 형식
  {"fn": "calc.xxx", "inputs": {...}, "output": {...},
   "from": ["REQ-003"],   # (선택) 입력값을 가져온 노드
   "to": ["$spec"]}       # (선택) 결과를 받는 노드 (같은 패치의 임시 ID 가능)
  from 중 하나라도 ai_estimate/unverified 면 관문이 calc 에 estimate=True, estimate_from 을 적고 to 노드를 ai_estimate 로.

반려 사유 (AI 재시도 3회용, 조사 보고서: 오류 위치를 짚는 피드백이 범주·합격 여부보다 낫다)
  issue 는 op(패치 연산 번호)·calc(계산 번호)·node·field·fix(고치는 법)·expected(기대값)·retryable 를 가질 수 있다.
  GateResult.feedback()      -> [{"rule_id", "severity", "where", "problem", "fix", "retryable", "expected"?}]
  GateResult.feedback_text() -> AI 에게 그대로 넘기는 번호 목록
  GateResult.retryable       -> 패치만 고쳐 다시 내면 풀리는가 (G-003 은 ChangeRequest, G-004 는 OpenQuestion 으로)
  반려된 패치는 graph.rejections 에 요약을 남긴다 (연구일지·AI 사용 내역서용).

기타
  - 같은 값으로만 바뀌는 verified 갱신은 뺀다 (엔진이 매번 다시 계산해도 추정 표시 때문에 갱신이 반복되지 않게).
    그래서 연산이 모두 빠진 패치는 반영 없이 ok (GateResult.rev=None, graph_rev=현재 rev).
  - 반영된 이벤트마다 설계 상태 해시(graph.state_hash())를 남긴다.
  - 되돌리기 패치(patch.revert_of)는 이전 상태를 그대로 복원하므로 출처 표시를 다시 매기지 않는다.
    되돌리기 자체는 graph.store.revert_patch 참고 (고친 값·지운 노드까지 복원, 충돌 시 RevertConflict).
"""
from __future__ import annotations

import hashlib
import math
import re
from dataclasses import dataclass, field
from typing import Any, Callable, Iterator

from ..graph.schema import (EDGE_KINDS, NODE_TYPES, SOURCED_NUMERIC_KEYS, STATUSES,
                            VERIFIED_LEVELS, can_write, owners_of, required_of)
from ..graph.store import Patch, ProjectGraph

# 규칙: graph -> [Issue dict]  (Issue dict: rule_id, severity, targets, message, fixes?/fix?)
Rule = Callable[[ProjectGraph], list[dict[str, Any]]]
_RULES: dict[str, Rule] = {}
# 계산기: inputs(dict) -> 숫자 또는 {"value": 숫자, "formula": ..., ...}
_CALCS: dict[str, Callable[..., Any]] = {}
# 출처 문서 등록부: "sha256:<hex>" -> {"pages", "url", "title"}
_DOCS: dict[str, dict[str, Any]] = {}

ESTIMATE_LEVELS = ("ai_estimate", "unverified")
_SYSTEM_FIELDS = ("id", "type", "owner", "rev_created", "rev_updated", "decision")
OPAQUE_KEYS = ("snapshot",)          # 카탈로그 사본: 출처·숫자 검사에서 제외
_HASH_RE = re.compile(r"^(?:sha256:)?([0-9a-f]{64})$")
_NOT_RETRYABLE = {"G-003", "G-004"}
_DEFAULT_FIX = {
    "G-001": "뷰를 새로 읽고(read_view) 현재 rev 를 base_rev 로 해서 패치를 다시 만드세요.",
    "G-002": "노드 종류와 필수 필드를 graph/schema.py 의 NODE_TYPES 에 맞추세요. 새 노드는 '$이름' 임시 ID 를 쓰세요.",
    "G-003": "다른 엔진 소유 노드입니다. 직접 고치지 말고 change_request(소유 엔진, [노드 ID], 이유)를 남기세요.",
    "G-004": "사용자가 정한 값입니다. 바꾸지 말고 OpenQuestion 으로 사용자에게 물어보세요.",
    "G-005": f"연결 종류는 {', '.join(EDGE_KINDS)} 중 하나, 끝점은 그래프나 같은 패치에 있는 노드여야 합니다.",
    "G-006": "사양 숫자에는 확인된 Evidence(문서 해시·쪽)를 연결하세요. 없으면 추정으로 표시됩니다.",
    "G-007": "규칙이 가리킨 노드의 값을 고치세요. 다른 엔진이 고칠 문제면 change_request 를 남기세요.",
    "G-008": "숫자를 직접 계산하지 말고 계산기 결과(expected)를 그대로 쓰세요.",
    "G-009": "Evidence 는 source={doc_hash:'sha256:…', url}, page(1 이상 정수), value, conditions 를 갖추세요.",
    "G-010": "calcs 의 from/to 에는 그래프나 같은 패치에 있는 노드 ID 를 적으세요.",
}


# ---------------------------------------------------------------- 등록 (엔진·서비스가 부름)
def register_rule(name: str, fn: Rule) -> None:
    _RULES[name] = fn


def unregister_rule(name: str) -> None:
    _RULES.pop(name, None)


def register_calc(name: str, fn: Callable[..., Any]) -> None:
    _CALCS[name] = fn


def doc_hash(data: bytes | str) -> str:
    """출처 문서의 내용 해시 ("sha256:<hex>")."""
    b = data.encode("utf-8") if isinstance(data, str) else data
    return "sha256:" + hashlib.sha256(b).hexdigest()


def normalize_hash(h: Any) -> str | None:
    if not isinstance(h, str):
        return None
    m = _HASH_RE.match(h.strip().lower())
    return f"sha256:{m.group(1)}" if m else None


def register_document(hash_: str, pages: int | None = None, url: str | None = None,
                      title: str | None = None) -> str:
    """출처 문서(데이터시트 등)를 등록한다. E4 가 문서를 받아 doc_hash() 로 해시를 낸 뒤 부른다."""
    h = normalize_hash(hash_)
    if h is None:
        raise ValueError(f"문서 해시 형식이 아님: {hash_!r} (sha256:<64자리 16진수>)")
    _DOCS[h] = {"pages": pages, "url": url, "title": title}
    return h


def document(hash_: str) -> dict[str, Any] | None:
    h = normalize_hash(hash_)
    return _DOCS.get(h) if h else None


def run_rules(graph: ProjectGraph) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for name, fn in sorted(_RULES.items()):
        for issue in fn(graph):
            issue.setdefault("source_rule", name)
            issue.setdefault("targets", [])
            issue.setdefault("severity", "error")
            out.append(issue)
    return out


# ---------------------------------------------------------------- 결과
@dataclass
class GateResult:
    ok: bool
    issues: list[dict[str, Any]] = field(default_factory=list)
    rev: int | None = None
    idmap: dict[str, str] = field(default_factory=dict)
    graph_rev: int | None = None     # 판정 시점의 그래프 rev (반려 후 다시 낼 base_rev)

    def errors_text(self) -> str:
        return "\n".join(f"[{i['rule_id']}] {i['message']}" for i in self.issues if i["severity"] == "error")

    def feedback(self, include_warnings: bool = False) -> list[dict[str, Any]]:
        """AI 가 고칠 수 있는 형식의 반려 사유: 어디(연산·노드·필드)가, 무엇이, 어떻게 고치면 되는지."""
        out = []
        for i in self.issues:
            if i["severity"] != "error" and not include_warnings:
                continue
            where = {k: i[k] for k in ("op", "calc", "node", "field") if i.get(k) is not None}
            if "node" not in where and i.get("targets"):
                where["node"] = i["targets"][0] if len(i["targets"]) == 1 else list(i["targets"])
            fixes = i.get("fixes")
            fix = i.get("fix")
            if not fix and isinstance(fixes, list) and fixes and all(isinstance(x, str) for x in fixes):
                fix = " / ".join(fixes)
            item: dict[str, Any] = {
                "rule_id": i["rule_id"], "severity": i["severity"], "where": where, "problem": i["message"],
                "fix": fix or _DEFAULT_FIX.get(i["rule_id"], _DEFAULT_FIX["G-007"]),
                "retryable": i.get("retryable", i["rule_id"] not in _NOT_RETRYABLE),
            }
            if "expected" in i:
                item["expected"] = i["expected"]
            if isinstance(fixes, list) and fixes and not all(isinstance(x, str) for x in fixes):
                item["fixes"] = fixes
            out.append(item)
        return out

    def feedback_text(self) -> str:
        items = self.feedback()
        if not items:
            return ""
        head = "검증 관문이 패치를 반려했습니다."
        if self.graph_rev is not None:
            head += f" 현재 그래프 rev {self.graph_rev} (다시 낼 때 base_rev)."
        lines = [head, "아래 항목을 고친 패치 전체를 다시 내세요. '재시도 불가' 항목은 패치를 고치지 말고 안내대로 하세요."]
        for n, it in enumerate(items, 1):
            w = it["where"]
            loc = " ".join(x for x in (
                f"ops[{w['op']}]" if "op" in w else "", f"calcs[{w['calc']}]" if "calc" in w else "",
                str(w["node"]) if "node" in w else "", f".{w['field']}" if "field" in w else "") if x)
            line = f"{n}. [{it['rule_id']}] {loc} — 문제: {it['problem']} — 고치는 법: {it['fix']}"
            if "expected" in it:
                line += f" (기대값: {it['expected']})"
            if not it["retryable"]:
                line += " [재시도 불가]"
            lines.append(line)
        return "\n".join(lines)

    @property
    def retryable(self) -> bool:
        errs = self.feedback()
        return bool(errs) and all(e["retryable"] for e in errs)


def _issue(rule_id: str, message: str, targets: list[str] | None = None, severity: str = "error",
           **extra: Any) -> dict[str, Any]:
    d = {"rule_id": rule_id, "severity": severity, "targets": targets or [], "message": message}
    d.update({k: v for k, v in extra.items() if v is not None})
    return d


def _value_of(x: Any) -> Any:
    """계산기 결과({"value": ...})면 value 를, 아니면 그대로 (값 자체가 dict 일 수도 있음)."""
    return x["value"] if isinstance(x, dict) and "value" in x and "formula" in x else x


# ---------------------------------------------------------------- 출처 도우미
def _numeric_paths(obj: Any, path: str = "") -> list[str]:
    """사양 숫자 필드(SOURCED_NUMERIC_KEYS)의 위치. snapshot 안은 보지 않는다."""
    out: list[str] = []
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k in OPAQUE_KEYS:
                continue
            p = f"{path}.{k}" if path else k
            if k in SOURCED_NUMERIC_KEYS and isinstance(v, (int, float)) and not isinstance(v, bool):
                out.append(p)
            else:
                out.extend(_numeric_paths(v, p))
    elif isinstance(obj, list):
        for n, x in enumerate(obj):
            out.extend(_numeric_paths(x, f"{path}[{n}]"))
    return out


def _evidence_refs(obj: Any, path: str = "") -> Iterator[tuple[str, str]]:
    """노드 안 "evidence" 필드가 가리키는 ID 와 그 위치."""
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k in OPAQUE_KEYS:
                continue
            p = f"{path}.{k}" if path else k
            if k == "evidence":
                for x in ([v] if isinstance(v, str) else v if isinstance(v, list) else []):
                    if isinstance(x, str):
                        yield x, p
            else:
                yield from _evidence_refs(v, p)
    elif isinstance(obj, list):
        for n, x in enumerate(obj):
            yield from _evidence_refs(x, f"{path}[{n}]")


def check_evidence(node: dict[str, Any]) -> tuple[list[dict[str, Any]], bool]:
    """Evidence 노드 하나를 검사한다. (문제 목록, 확인된 출처인가)."""
    nid = node.get("id", "?")
    issues: list[dict[str, Any]] = []
    src = node.get("source")
    if isinstance(src, str):
        src = {"doc_hash": src} if normalize_hash(src) else {"url": src}
    if not isinstance(src, dict):
        issues.append(_issue("G-009", f"{nid}: source 는 {{doc_hash, url}} 이어야 함", [nid], field="source"))
        return issues, False
    raw = src.get("doc_hash")
    h = normalize_hash(raw) if raw is not None else None
    if raw is not None and h is None:
        issues.append(_issue("G-009", f"{nid}: 문서 해시 형식이 아님 ({raw!r})", [nid], field="source.doc_hash",
                             fix="doc_hash(문서 바이트) 로 계산한 'sha256:<64자리 16진수>' 를 쓰세요."))
    page = node.get("page")
    bad_page = page is not None and (isinstance(page, bool) or not isinstance(page, int) or page < 1)
    if bad_page:
        issues.append(_issue("G-009", f"{nid}: 쪽 번호는 1 이상 정수여야 함 ({page!r})", [nid], field="page"))
    if h is None:
        if raw is None:
            issues.append(_issue("G-009", f"{nid}: 문서 해시가 없음 (URL 만으로는 확인된 출처가 아님)", [nid],
                                 severity="warning", field="source.doc_hash"))
        return issues, False
    meta = _DOCS.get(h)
    if meta is None:
        issues.append(_issue("G-009", f"{nid}: 등록되지 않은 문서 {h[:19]}… (쪽 범위를 확인할 수 없음)", [nid],
                             severity="warning", field="source.doc_hash",
                             fix="문서를 register_document(해시, pages=쪽수, url=...) 로 등록하세요."))
        return issues, False
    if src.get("url") and meta.get("url") and src["url"] != meta["url"]:
        issues.append(_issue("G-009", f"{nid}: URL 이 등록 문서와 다름 (해시 기준으로 판정)", [nid],
                             severity="warning", field="source.url"))
    if page is None:
        issues.append(_issue("G-009", f"{nid}: 쪽 번호가 없음", [nid], severity="warning", field="page"))
        return issues, False
    if bad_page:
        return issues, False
    if meta.get("pages") and page > meta["pages"]:
        issues.append(_issue("G-009", f"{nid}: 쪽 {page} 가 문서 쪽 수 {meta['pages']} 를 넘음", [nid], field="page",
                             expected=f"1~{meta['pages']}"))
        return issues, False
    return issues, True


# ---------------------------------------------------------------- 관문
class Gate:
    def __init__(self, graph: ProjectGraph) -> None:
        self.graph = graph

    # ----- 패치 안 정보 -----
    @staticmethod
    def _added(patch: Patch) -> dict[str, dict[str, Any]]:
        """패치가 넣는 노드: ID(임시 ID 포함) -> 노드. ID 가 없는 노드는 "#연산번호" 로."""
        return {op["node"].get("id") or f"#{i}": op["node"] for i, op in enumerate(patch.ops)
                if op.get("op") == "add_node" and isinstance(op.get("node"), dict)}

    def _type_of(self, nid: Any, added: dict[str, dict[str, Any]]) -> str | None:
        if nid in added:
            return added[nid].get("type")
        n = self.graph.nodes.get(nid)
        return n["type"] if n else None

    def _patch_evidence(self, patch: Patch, added: dict[str, dict[str, Any]]) -> dict[str, tuple[list, bool]]:
        """패치가 새로 넣거나 고치는 Evidence 의 검사 결과."""
        out: dict[str, tuple[list, bool]] = {}
        for nid, node in added.items():
            if node.get("type") == "Evidence":
                out[nid] = check_evidence(node)
        for op in patch.ops:
            if op.get("op") == "update_fields":
                cur = self.graph.nodes.get(op.get("id", ""))
                if cur and cur["type"] == "Evidence":
                    merged = {**cur, **op.get("fields", {})}
                    for k in op.get("unset", []):
                        merged.pop(k, None)
                    out[cur["id"]] = check_evidence(merged)
        return out

    @staticmethod
    def _verified_locked(patch: Patch, node: dict[str, Any]) -> bool:
        """엔진 패치가 이 노드의 verified 를 바꾸면 G-004 위반인가 (사용자 잠금)."""
        return patch.actor != "user" and (node.get("status") == "locked"
                                          or "verified" in node.get("locked_fields", []))

    def _confirmed(self, ref: str, evd: dict[str, tuple[list, bool]]) -> bool:
        if ref in evd:
            return evd[ref][1]
        n = self.graph.nodes.get(ref)
        return bool(n and n["type"] == "Evidence" and n.get("verified") == "datasheet")

    # ----- 검사 -----
    def check(self, patch: Patch) -> list[dict[str, Any]]:
        g = self.graph
        issues: list[dict[str, Any]] = []
        temp_types: dict[str, str] = {}
        removed: set[str] = set()   # 이 패치에서 먼저 지운 노드 (뒤 연산이 다시 쓰면 반영 중 깨진다)
        added = self._added(patch)

        for i, op in enumerate(patch.ops):
            kind = op.get("op")
            if kind == "add_node":
                node = op.get("node", {})
                t = node.get("type")
                nid = node.get("id")
                if nid and nid in temp_types:
                    issues.append(_issue("G-002", f"같은 패치 안에서 ID 가 겹침: {nid} (앞 노드를 덮어씀)", [nid], op=i,
                                         field="id", fix="노드마다 서로 다른 '$이름' 임시 ID 를 쓰세요."))
                if t not in NODE_TYPES:
                    issues.append(_issue("G-002", f"알 수 없는 노드 종류: {t}", op=i, field="type",
                                         expected=sorted(NODE_TYPES)))
                    continue
                missing = [f for f in required_of(t) if f not in node]
                if missing:
                    issues.append(_issue("G-002", f"{t} 필수 필드 누락: {missing}", [nid or "?"], op=i,
                                         field=",".join(missing)))
                if not can_write(patch.actor, t):
                    issues.append(_issue("G-003", f"{patch.actor} 는 {t} 의 소유 엔진이 아님 (소유: {owners_of(t)})",
                                         [nid or "?"], op=i))
                if node.get("status") and node["status"] not in STATUSES:
                    issues.append(_issue("G-002", f"잘못된 status: {node['status']}", [nid or "?"], op=i,
                                         field="status", expected=list(STATUSES)))
                if node.get("verified") and node["verified"] not in VERIFIED_LEVELS:
                    issues.append(_issue("G-002", f"잘못된 verified: {node['verified']}", [nid or "?"], op=i,
                                         field="verified", expected=list(VERIFIED_LEVELS)))
                if nid and not nid.startswith("$") and nid in g.nodes:
                    issues.append(_issue("G-002", f"이미 있는 ID: {nid}", [nid], op=i, field="id",
                                         fix="새 노드는 '$이름' 임시 ID 로 만들고, 있는 노드는 update_fields 로 고치세요."))
                if nid:
                    temp_types[nid] = t
            elif kind in ("update_fields", "remove_node"):
                nid = op.get("id", "")
                if nid in removed:
                    issues.append(_issue("G-002", f"같은 패치에서 이미 지운 노드: {nid}", [nid], op=i))
                    continue
                if kind == "remove_node":
                    removed.add(nid)
                node = g.nodes.get(nid)
                if node is None:
                    if nid not in temp_types:
                        issues.append(_issue("G-002", f"없는 노드: {nid}", [nid], op=i))
                    continue
                if not can_write(patch.actor, node["type"]):
                    issues.append(_issue("G-003", f"{patch.actor} 는 {node['type']} 의 소유 엔진이 아님 "
                                                  f"(소유: {owners_of(node['type'])})", [nid], op=i))
                fields = op.get("fields", {}) if kind == "update_fields" else {}
                unset = op.get("unset", []) if kind == "update_fields" else []
                if kind == "update_fields":
                    if not isinstance(unset, list) or not all(isinstance(k, str) for k in unset):
                        issues.append(_issue("G-002", f"unset 은 필드 이름 목록이어야 함: {unset!r}", [nid], op=i))
                        unset = []
                    req_hit = sorted(set(unset) & set(required_of(node["type"])))
                    if req_hit:
                        issues.append(_issue("G-002", f"필수 필드는 지울 수 없음: {nid}.{req_hit}", [nid], op=i,
                                             field=",".join(req_hit)))
                    # id·type·owner·rev·decision 은 그래프가 관리한다 (type 을 바꾸면 소유권 검사를 빠져나감)
                    # 정확 복원(patch.restore)은 그 시점의 owner·rev·decision 값을 되돌려 놓는다 (id·type 은 그대로 막음)
                    sys_keys = ("id", "type") if patch.restore else _SYSTEM_FIELDS
                    sys_hit = sorted(k for k in set(fields) | set(unset) if k in sys_keys
                                     and (k in unset or fields.get(k) != node.get(k)))
                    if sys_hit:
                        issues.append(_issue("G-002", f"관리 필드는 바꿀 수 없음: {nid}.{sys_hit}", [nid], op=i,
                                             field=",".join(sys_hit),
                                             fix="노드 종류를 바꾸려면 지우고 새로 만드세요."))
                    if fields.get("status") and fields["status"] not in STATUSES:
                        issues.append(_issue("G-002", f"잘못된 status: {fields['status']}", [nid], op=i,
                                             field="status", expected=list(STATUSES)))
                    if fields.get("verified") and fields["verified"] not in VERIFIED_LEVELS:
                        issues.append(_issue("G-002", f"잘못된 verified: {fields['verified']}", [nid], op=i,
                                             field="verified", expected=list(VERIFIED_LEVELS)))
                if patch.actor != "user":
                    if kind == "remove_node" and node.get("status") == "locked":
                        issues.append(_issue("G-004", f"사용자가 정한 노드는 지울 수 없음: {nid}", [nid], op=i))
                    if kind == "update_fields":
                        keys = set(fields) | set(unset)
                        locked = set(node.get("locked_fields", []))
                        if node.get("status") == "locked":
                            locked |= keys
                        hit = locked & keys
                        if hit:
                            issues.append(_issue("G-004", f"사용자가 정한 값은 바꿀 수 없음: {nid}.{sorted(hit)} "
                                                          f"-> OpenQuestion 으로 사용자에게 물어보세요", [nid],
                                                 op=i, field=",".join(sorted(hit))))
                # G-001: 기준 버전 이후에 다른 패치가 이 노드를 바꿨으면 충돌
                if node.get("rev_updated", 0) > patch.base_rev:
                    issues.append(_issue("G-001", f"기준 버전 {patch.base_rev} 이후 {nid} 가 바뀜 "
                                                  f"(현재 rev {node['rev_updated']}). 뷰를 새로 받아 다시 제안하세요",
                                         [nid], op=i, expected=g.rev))
            elif kind in ("add_edge", "remove_edge"):
                ek = op.get("kind")
                if ek not in EDGE_KINDS:
                    issues.append(_issue("G-005", f"알 수 없는 연결 종류: {ek}", op=i, field="kind",
                                         expected=list(EDGE_KINDS)))
                for end in (op.get("src"), op.get("dst")):
                    if end not in g.nodes and end not in temp_types:
                        issues.append(_issue("G-005", f"연결 끝점이 없음: {end}", [str(end)], op=i))
                    elif kind == "add_edge" and end in removed:
                        issues.append(_issue("G-005", f"같은 패치에서 지운 노드에 연결: {end}", [str(end)], op=i))
                if kind == "add_edge" and ek == "cites":
                    dt = self._type_of(op.get("dst"), added) or temp_types.get(op.get("dst"))
                    if dt is not None and dt != "Evidence":
                        issues.append(_issue("G-005", f"cites 의 끝은 Evidence 여야 함: {op.get('dst')} 는 {dt}",
                                             [str(op.get("dst"))], op=i, field="dst"))
            else:
                issues.append(_issue("G-002", f"알 수 없는 연산: {kind}", op=i,
                                     expected=["add_node", "update_fields", "remove_node", "add_edge", "remove_edge"]))

        # G-009: Evidence 형식 / 가리키는 Evidence 존재
        evd = self._patch_evidence(patch, added)
        for nid, (evd_issues, _ok) in evd.items():
            for x in evd_issues:
                x.setdefault("node", nid)
            issues.extend(evd_issues)
        for s in patch.sources:
            if self._type_of(s, added) != "Evidence":
                issues.append(_issue("G-009", f"patch.sources 의 {s} 는 Evidence 노드가 아님(또는 없음)", [s],
                                     field="sources"))
        for i, op in enumerate(patch.ops):
            target = op.get("node") if op.get("op") == "add_node" else op.get("fields") if op.get("op") == "update_fields" else None
            if not isinstance(target, dict):
                continue
            for ref, path in _evidence_refs(target):
                t = self._type_of(ref, added)
                if t != "Evidence":
                    nid = target.get("id") or op.get("id")
                    issues.append(_issue("G-009", f"{nid}.{path} 가 가리키는 {ref} 가 Evidence 노드가 아님"
                                                  f"{'(없음)' if t is None else f'({t})'} -> 출처 없는 값으로 봄",
                                         [str(nid)], severity="warning", op=i, field=path))

        # G-008 계산 재검증 (원칙 4: 계산은 코드로), G-010 계산 입력·결과 노드 존재
        for ci, c in enumerate(patch.calcs):
            for key in ("from", "to"):
                for ref in c.get(key) or []:
                    if self._type_of(ref, added) is None:
                        issues.append(_issue("G-010", f"calcs[{ci}].{key} 의 노드가 없음: {ref}", [str(ref)],
                                             calc=ci, field=key))
            fn = _CALCS.get(c.get("fn", ""))
            if fn is None:
                issues.append(_issue("G-008", f"등록되지 않은 계산기: {c.get('fn')}", severity="warning", calc=ci,
                                     fix="register_calc 로 등록된 계산기만 쓰세요."))
                continue
            try:
                got = _value_of(fn(**c.get("inputs", {})))
            except Exception as e:  # 잘못된 입력 이름·형식
                issues.append(_issue("G-008", f"계산기 {c['fn']} 를 다시 돌릴 수 없음: {type(e).__name__}: {e}",
                                     calc=ci, field="inputs"))
                continue
            want = _value_of(c.get("output"))
            if isinstance(got, (int, float)) and isinstance(want, (int, float)):
                if not math.isclose(got, want, rel_tol=1e-6, abs_tol=1e-9):
                    issues.append(_issue("G-008", f"계산 불일치 {c['fn']}: 제안 {want}, 재계산 {got}", calc=ci,
                                         field="output", expected=got))
            elif got != want:
                issues.append(_issue("G-008", f"계산 불일치 {c['fn']}: 제안 {want}, 재계산 {got}", calc=ci,
                                     field="output", expected=got))
        return issues

    # ----- 출처 표시 (원칙 3) -----
    def _mark_sources(self, patch: Patch) -> list[dict[str, Any]]:
        """G-006 출처 없는 숫자, G-009 Evidence 판정, G-010 추정 전파. 패치를 고치고 info 를 돌려준다."""
        g = self.graph
        notes: list[dict[str, Any]] = []
        added = self._added(patch)
        evd = self._patch_evidence(patch, added)
        cites_in_patch: dict[str, list[str]] = {}
        for op in patch.ops:
            if op.get("op") == "add_edge" and op.get("kind") == "cites":
                cites_in_patch.setdefault(op["src"], []).append(op["dst"])

        def refs_of(nid: str | None, node: dict[str, Any]) -> list[str]:
            r = [x for x, _p in _evidence_refs(node)] + list(patch.sources)
            if nid:
                r += cites_in_patch.get(nid, [])
                r += [d for _s, _k, d in g.out_edges(nid, "cites")]
            return r

        def downgrade(nid: str | None, node: dict[str, Any], current: Any) -> bool:
            # "unverified" 는 이미 가장 약한 표시라 그대로 둔다 (엔진이 일부러 "사람 검토 필요"로 둔 것).
            paths = _numeric_paths(node)
            if paths:
                if any(self._confirmed(r, evd) for r in refs_of(nid, node)):
                    return False
                if current in (None, "datasheet"):
                    notes.append(_issue("G-006", f"{nid}: 출처가 확인되지 않은 사양 숫자 {paths[:4]} -> 추정",
                                        [str(nid)], severity="info", field=paths[0]))
                    return True
                return False
            return patch.ai_generated and current in (None, "unverified")

        # Evidence 자신의 출처 수준은 관문이 정한다
        for nid, (_iss, ok) in evd.items():
            level = "datasheet" if ok else "unverified"
            if nid in added:
                added[nid]["verified"] = level
            else:
                for op in patch.ops:
                    if op.get("op") == "update_fields" and op.get("id") == nid:
                        op.setdefault("fields", {})["verified"] = level
                        break

        for op in patch.ops:
            kind = op.get("op")
            if kind == "add_node":
                node = op["node"]
                if node.get("type") == "Evidence":
                    continue
                if downgrade(node.get("id"), node, node.get("verified")):
                    node["verified"] = "ai_estimate"
            elif kind == "update_fields":
                cur = g.nodes.get(op.get("id", ""))
                if cur is None or cur["type"] == "Evidence":
                    continue
                fields = op.setdefault("fields", {})
                merged = {**cur, **fields}
                for k in op.get("unset", []):
                    merged.pop(k, None)
                if self._verified_locked(patch, cur):   # 사용자가 정한 출처 표시는 관문도 바꾸지 않는다 (G-004)
                    continue
                if downgrade(cur["id"], merged, merged.get("verified")):
                    fields["verified"] = "ai_estimate"

        # G-010 추정 전파
        def verified_of(ref: str) -> Any:
            if ref in added:
                return added[ref].get("verified")
            for op in patch.ops:
                if op.get("op") == "update_fields" and op.get("id") == ref and "verified" in op.get("fields", {}):
                    return op["fields"]["verified"]
            n = g.nodes.get(ref)
            return n.get("verified") if n else None

        for ci, c in enumerate(patch.calcs):
            est = [r for r in c.get("from") or [] if verified_of(r) in ESTIMATE_LEVELS]
            if not est:
                continue
            c["estimate"] = True
            c["estimate_from"] = est
            for t in c.get("to") or []:
                if verified_of(t) in ESTIMATE_LEVELS:   # 이미 추정 이하
                    continue
                if t in added:
                    if added[t].get("verified") != "ai_estimate":
                        added[t]["verified"] = "ai_estimate"
                        notes.append(_issue("G-010", f"{t}: 추정 입력 {est} 로 계산됨 -> 추정", [t],
                                            severity="info", calc=ci))
                    continue
                cur_t = g.nodes.get(t)
                if cur_t is not None and self._verified_locked(patch, cur_t):
                    # 검사(check) 뒤에 관문이 덧붙이는 연산이라 G-004 를 여기서 지킨다
                    notes.append(_issue("G-010", f"{t}: 추정 입력으로 계산됐지만 사용자가 정한 노드라 표시를 바꾸지 않음",
                                        [t], severity="warning", calc=ci))
                    continue
                op = next((o for o in patch.ops if o.get("op") == "update_fields" and o.get("id") == t), None)
                if (op is None and cur_t is not None and can_write(patch.actor, cur_t["type"])
                        and cur_t.get("rev_updated", 0) <= patch.base_rev):   # G-001 도 지킨다
                    op = {"op": "update_fields", "id": t, "fields": {}}
                    patch.ops.append(op)
                if op is None:
                    notes.append(_issue("G-010", f"{t}: 추정 입력으로 계산됐지만 이 패치가 쓸 수 없는 노드", [t],
                                        severity="warning", calc=ci))
                    continue
                op["fields"]["verified"] = "ai_estimate"
                notes.append(_issue("G-010", f"{t}: 추정 입력 {est} 로 계산됨 -> 추정", [t], severity="info", calc=ci))

        # 같은 값으로만 바뀌는 verified 는 빼고, 빈 연산은 지운다
        kept = []
        for op in patch.ops:
            if op.get("op") == "update_fields":
                cur = g.nodes.get(op.get("id", ""))
                f = op.get("fields", {})
                if cur is not None and "verified" in f and f["verified"] == cur.get("verified"):
                    del f["verified"]
                if not f and not op.get("unset"):
                    continue
            kept.append(op)
        patch.ops[:] = kept
        return notes

    # ----- 제출 -----
    def _reject(self, patch: Patch, issues: list[dict[str, Any]]) -> GateResult:
        errs = [i for i in issues if i["severity"] == "error"]
        log = self.graph.rejections
        log.append({"at_rev": self.graph.rev, "actor": patch.actor, "base_rev": patch.base_rev,
                    "ai_generated": patch.ai_generated, "n_ops": len(patch.ops), "rationale": patch.rationale,
                    "rules": sorted({i["rule_id"] for i in errs}),
                    "messages": [i["message"] for i in errs[:5]]})
        if len(log) > ProjectGraph.MAX_REJECTIONS:
            del log[: len(log) - ProjectGraph.MAX_REJECTIONS]
        return GateResult(False, issues, graph_rev=self.graph.rev)

    def submit(self, patch: Patch) -> GateResult:
        issues = self.check(patch)
        if any(i["severity"] == "error" for i in issues):
            return self._reject(patch, issues)

        if patch.revert_of is None and not patch.restore:
            had_ops = bool(patch.ops)
            issues += self._mark_sources(patch)
            if had_ops and not patch.ops:     # 바뀔 것이 없음: 반영하지 않음 (rev=None, graph_rev=현재)
                return GateResult(True, issues, None, {}, self.graph.rev)

        # G-007: 패치를 사본에 반영해 보고, 새로 생기는 error 가 있으면 거부
        if _RULES:
            def key(i: dict[str, Any]) -> tuple:
                return i["rule_id"], tuple(sorted(i["targets"]))
            before_all = run_rules(self.graph)
            before_err = {key(i) for i in before_all if i["severity"] == "error"}
            before_any = {key(i) for i in before_all}
            trial = self.graph.snapshot()
            trial._apply(patch)
            after = run_rules(trial)
            new_errors = [i for i in after if i["severity"] == "error" and key(i) not in before_err]
            if new_errors and patch.restore:
                # 정확 복원: 돌아가려는 상태는 이미 관문을 통과했던 상태다. 그 시점에 있던 error 는 막지 않고 경고로 알린다.
                issues += [{**i, "severity": "warning", "message": f"(복원 시점에 있던 문제) {i['message']}"}
                           for i in new_errors]
            elif new_errors:
                return self._reject(patch, issues + new_errors)
            issues += [i for i in after if i["severity"] != "error" and key(i) not in before_any]

        decision_id = None
        if patch.rationale and not patch.restore:     # 정확 복원은 Decision 을 만들지 않는다 (이유는 이벤트에만)
            decision_id = self.graph.next_id("Decision")
        idmap = self.graph._apply(patch, decision_id)
        if decision_id:
            calcs = [{**c, **{k: [idmap.get(x, x) for x in c[k]] for k in ("from", "to", "estimate_from") if c.get(k)}}
                     for c in patch.calcs]
            self.graph.nodes[decision_id] = {
                "id": decision_id, "type": "Decision", "owner": patch.actor, "status": "valid",
                "verified": "rule", "rev_created": self.graph.rev, "rev_updated": self.graph.rev,
                "decision": None, "what": [op["op"] for op in patch.ops], "why": patch.rationale,
                "by": patch.actor, "calcs": calcs, "evidence": [idmap.get(s, s) for s in patch.sources],
                "ai_generated": patch.ai_generated,
            }
        self.graph.events[-1]["hash"] = self.graph.state_hash()
        return GateResult(True, issues, self.graph.rev, idmap, self.graph.rev)
