# 하드웨어 과제연구 AI 코파일럿 — 엔진 코어 (Python)

만들고 싶은 기계를 말로 설명하면 요구사항 → 시스템 구성 → 부품 → 배선 → 3D 파일 → 제작 경로 → 조립·시험까지
만들어 주는 사이트의 엔진 코어입니다. 설계는 `하드웨어 과제연구 AI 코파일럿 — 제품·엔진 상세 설계서.pdf`를 따릅니다.

- 작업 분담: [TASKS.md](TASKS.md)
- 지금 동작하는 것: 공유 프로젝트 그래프, 검증 관문(E13 최소 버전), E0 오케스트레이터, E1 요구사항, E2 시스템 구성

## 제작 작업대 미리보기

Python 3.10 이상이 있는 환경에서 `npm ci` 후 `npm run dev`로 실행합니다. 미리보기는 하나의 주소에서 화면과 설계 분석을 모두 제공합니다.

- 직접 입력하거나 계획서(PDF·TXT·MD)를 첨부하여 규칙 기반 설계 초안을 확인합니다. PDF는 텍스트가 포함되어 있어야 합니다.
- 계획서를 분석하면 부품 표, 모델명, 기능 키워드에서 부품 목록 초안을 생성합니다. `＋ 부품 추가`로 IMU 등 등록 부품을 찾거나 직접 입력할 수 있으며 모델과 수량을 검토한 뒤 부품 목록 및 구매처 비교를 각각 CSV로 저장할 수 있습니다. CSV 업로드는 필요하지 않습니다. 등록된 상품의 가격·재고·배송은 확인일 기준이며 자동 갱신하지 않습니다.
- 미리보기에서는 프로젝트를 저장하지 않고, 가격·재고·배송이나 구매 링크 유효성을 확인하지 않습니다. STL 생성 및 실제 배선은 아직 구현하지 않았습니다.

## 구조

```
hwcopilot/
  graph/        공유 메모리 (schema.py 노드 종류·소유, store.py 그래프·패치, views.py 뷰 조립기)
  engines/      E0~E14 (엔진 하나 = 파일 하나, 파일 끝에 ENGINE = 클래스)
    base.py         에이전트 공통 틀 (도구 12회, 재시도 3회, 변경 요청)
    e13_verify.py   검증 관문 — 모든 패치는 여기를 통과해야 반영됨
  services/     계산기·도메인 팩 등 서비스 (같은 입력 → 같은 출력)
  data/         도메인 팩 등 데이터 (분야 지식은 코드가 아니라 데이터)
  llm.py        Claude 호출 (선택)
tests/
```

## 실행

```bash
python -m hwcopilot new "장애물을 피하는 로봇카, 예산 15만원, 2026-12-20까지" --out project.json
python -m hwcopilot status --out project.json
python -m pytest -q
```

Windows 콘솔에서 한글이 깨지면 `set PYTHONIOENCODING=utf-8` (PowerShell: `$env:PYTHONIOENCODING="utf-8"`).

## AI 켜기 (선택)

기본은 규칙 기반으로만 동작합니다. Claude(`claude-opus-5-5`)를 쓰려면:

```bash
pip install anthropic
set ANTHROPIC_API_KEY=...        # 또는 ant auth login
set HWCOPILOT_USE_AI=1
```

AI 출력은 JSON 스키마로 고정되고, 검증 관문을 통과해야만 반영됩니다. 모든 AI 호출은 `graph.ai_log`에 남습니다 (AI 사용 내역서용).
안전 분류기에 막힌 요청은 서버 측 대체 모델(`fallbacks: "default"`)로 다시 시도합니다. AI를 켜면 API 사용료가 듭니다.
