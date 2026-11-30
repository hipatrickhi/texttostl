"""프로젝트 그래프 스키마 (설계서 '아키텍처·에이전트' 탭).

노드 종류마다 ID 접두어, 소유 엔진, 필수 필드를 정의한다.
검증 관문(E13)은 이 표만 보고 스키마·소유권 검사를 한다.
"""
from __future__ import annotations

STATUSES = ("draft", "valid", "stale", "locked")

# 출처 수준. 뒤로 갈수록 약하다.
VERIFIED_LEVELS = ("datasheet", "rule", "calculated", "ai_estimate", "unverified")

# 연결 종류 9가지. 방향은 항상 "src 가 dst 에 의존한다".
# dst 가 바뀌면 src 는 stale 이 된다 (cites 제외).
EDGE_KINDS = (
    "satisfies",   # FunctionBlock -> Requirement
    "implements",  # PartInstance -> FunctionBlock
    "connects",    # Net/Binding -> PartInstance
    "powers",      # PartInstance(부하) -> Rail
    "mates",       # CustomPart/Placement -> PartInstance
    "made_by",     # ProcessPlan -> PartInstance/CustomPart
    "after",       # Step -> Step (선행 단계)
    "verifies",    # Test/Step -> 대상 노드
    "cites",       # 아무 노드 -> Evidence (출처 표시, stale 전파 없음)
)
NON_PROPAGATING_EDGES = {"cites"}

COMMON_FIELDS = ("id", "type", "owner", "status", "verified", "rev_created", "rev_updated", "decision")

# type: (접두어, 소유 엔진들, 필수 필드)
NODE_TYPES: dict[str, tuple[str, tuple[str, ...], tuple[str, ...]]] = {
    "Brief": ("BRF", ("E0",), ("text",)),
    "Requirement": ("REQ", ("E1",), ("text", "metric", "target", "unit", "priority")),
    "Assumption": ("ASM", ("E1",), ("text",)),
    "OpenQuestion": ("OQ", ("E1", "E0"), ("text",)),
    "DesignDraft": ("DRF", ("E15",), ("blocks",)),
    "FunctionBlock": ("BLK", ("E2",), ("role", "spec")),
    "BlockLink": ("BLL", ("E2",), ("src", "dst", "kind")),
    "PartSpec": ("SPC", ("E3",), ("block", "options")),
    "PartInstance": ("PRT", ("E3",), ("block", "qty")),
    "Binding": ("BND", ("E5",), ("a", "b")),
    "Rail": ("RAIL", ("E5",), ("nominal_v", "source", "i_max", "loads")),
    "Net": ("NET", ("E5",), ("cls", "members")),
    "CustomPart": ("CUS", ("E6",), ("purpose", "params", "material")),
    "CadSource": ("CAD", ("E6",), ("template", "params")),
    "Placement": ("PLC", ("E7",), ("part", "pos", "rot")),
    "Mate": ("MAT", ("E7",), ("a", "b", "kind")),
    "ProcessPlan": ("PRC", ("E8",), ("part", "process")),
    "VendorGuide": ("VND", ("E8",), ("process", "text")),
    "Step": ("STP", ("E9",), ("kind", "action", "expected")),
    "Test": ("TST", ("E10",), ("target", "procedure", "expected")),
    "CodeArtifact": ("COD", ("E10",), ("board", "files")),
    "UncertaintyBudget": ("UNC", ("E11",), ("quantity", "components")),
    "Limitation": ("LIM", ("E11",), ("text",)),
    "MitigationPlan": ("MIT", ("E11",), ("text",)),
    "Decision": ("DEC", ("*",), ("what", "why")),
    "Evidence": ("EVD", ("E4", "E13"), ("source", "value")),
    "ChangeRequest": ("CR", ("*",), ("frm", "to", "targets", "reason", "state")),
    "Issue": ("ISS", ("E13", "E14", "E4", "E5", "E7", "E8"), ("rule_id", "severity", "targets", "message")),
}

SEVERITIES = ("error", "warning", "info", "confirm")

# 사양 숫자 필드: 출처(Evidence)가 없으면 verified 를 ai_estimate 로 낮춘다 (원칙 3).
SOURCED_NUMERIC_KEYS = ("v_min", "v_max", "i_max", "i_peak_a", "torque_kgcm", "mass_g", "capacity_mah")


def prefix_of(node_type: str) -> str:
    return NODE_TYPES[node_type][0]


def owners_of(node_type: str) -> tuple[str, ...]:
    return NODE_TYPES[node_type][1]


def required_of(node_type: str) -> tuple[str, ...]:
    return NODE_TYPES[node_type][2]


def can_write(actor: str, node_type: str) -> bool:
    """사용자는 모든 노드를 고칠 수 있고, 엔진은 자기 소유 노드만 고칠 수 있다."""
    if actor == "user":
        return True
    owners = owners_of(node_type)
    return "*" in owners or actor in owners
