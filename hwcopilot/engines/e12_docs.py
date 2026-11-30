"""E12 연구 문서화 — 연구일지, AI 사용 내역서, 보고서 골격·체크리스트, 재현 패키지.

설계서: E12 는 대화형 에이전트가 아니라 서비스다. "이벤트 기록에서 자동 생성".
  - 연구일지     : graph.events (언제·누가·무엇을·왜·어떤 계산으로). 학생 결정(✍)과 AI 제안(🤖)을 구분 표시.
  - AI 사용 내역서: graph.ai_log + AI 제안 패치 + 관문 반려 기록 (W3C PROV 모양 JSON 과 Markdown). 개인정보 모양은 가림.
  - 보고서 골격  : 제목·도움 질문·사실 표(요구사항·부품·시험 결과·불확도)와 제출 체크리스트, 이해 확인 질문.
                   초록·결론·논문 본문·참고문헌은 쓰지 않는다 (ISEF 생성형 AI 규정, 설계서 원칙 7).
  - 재현 패키지  : 부품표·배선표 CSV, 산출물(STL·SVG·코드) 해시 목록, 설계 상태 해시.
AI 는 쓰지 않는다 (요약도 규칙으로). 문서 내용은 services/docs.py 가 만든다.

그래프에는 쓰지 않는다: 문서는 그래프에서 언제든 다시 만들 수 있고(같은 그래프 -> 같은 문서),
그래프에 저장하면 그 저장이 다시 일지에 들어가 매 실행마다 새 버전이 생기기 때문이다.
내보내기: services.docs.export(graph, 폴더) 또는 build_all(graph) -> {파일 이름: 내용}.
실행하면 체크리스트 상태를 요약해 돌려준다 (E0 상태표의 '10. 연구' 단계).
"""
from __future__ import annotations

from ..ai_discard import calls as ai_calls
from ..services import docs
from .base import Engine, RunResult, Task


class DocsEngine(Engine):
    code = "E12"
    name = "연구 문서화"
    view = "research"

    def execute(self, task: Task) -> RunResult:
        g = self.graph
        files = self.tool("docs.build_all", docs.build_all, g)
        items = self.tool("docs.checklist", docs.checklist, g)
        auto = [c for c in items if c["done"] is not None]
        done = sum(1 for c in auto if c["done"])
        todo = [c["text"] for c in auto if not c["done"]]
        msg = (f"문서 {len(files)}개 준비 (연구일지 {len(docs.log_entries(g))}항목, AI 호출 {len(ai_calls(g.ai_log))}회) — "
               f"체크리스트 자동 판정 {done}/{len(auto)}")
        if todo:
            msg += " · 남은 것: " + "; ".join(todo[:3])
        return RunResult(self.code, "ok", msg)


ENGINE = DocsEngine
