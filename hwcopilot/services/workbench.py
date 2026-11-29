"""Read-only display data from a fresh, rule-based project run."""
import json
import sys
from datetime import date

from ..engines.e0_orchestrator import Orchestrator
from ..graph.store import ProjectGraph
from ..llm import LLM


def analyze(brief: str) -> dict:
    graph = ProjectGraph("workbench")
    engine = Orchestrator(graph, LLM(enabled=False))
    outcomes = engine.start(brief, {"today": date.today().isoformat()})
    by_id = {node["id"]: node["name"] for node in graph.by_type("FunctionBlock")}
    return {
        "outcomes": [{"engine": result.engine, "status": result.status} for result in outcomes if result.engine in {"E1", "E2"}],
        "requirements": [{key: item.get(key) for key in ("text", "target", "unit", "verified", "feasible")}
                         for item in graph.by_type("Requirement")],
        "blocks": list(by_id.values()),
        "links": [{"from": by_id.get(item["src"], item["src"]), "to": by_id.get(item["dst"], item["dst"]), "kind": item["kind"]}
                  for item in graph.by_type("BlockLink")],
        "questions": [q["text"] for q in engine.status()["open_questions"]],
    }


def analyze_request(raw: str | bytes) -> tuple[int, dict]:
    try:
        body = json.loads(raw)
    except (ValueError, TypeError):
        return 400, {"error": "설계 내용을 읽을 수 없어요."}
    brief = body.get("brief") if isinstance(body, dict) else None
    if not isinstance(brief, str) or not 3 <= len(brief.strip()) <= 12000:
        return 400, {"error": "설계 내용을 3~12,000자로 입력해 주세요."}
    return 200, analyze(brief.strip())


if __name__ == "__main__":
    raw = sys.stdin.buffer.read(80001)
    status, data = analyze_request(raw) if len(raw) <= 80000 else (413, {"error": "설계 내용을 줄여 주세요."})
    print(json.dumps({"status": status, "data": data}, ensure_ascii=True))
