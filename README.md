# 하드웨어 과제연구 AI 코파일럿 — 엔진 코어 (Python)

만들고 싶은 기계를 말로 설명하면 요구사항 → 시스템 구성 → 부품 → 배선 → 3D 파일 → 제작 경로 → 조립·시험까지
만들어 주는 사이트의 엔진 코어입니다. 설계는 `하드웨어 과제연구 AI 코파일럿 — 제품·엔진 상세 설계서.pdf`를 따릅니다.

- 작업 분담: [TASKS.md](TASKS.md)
- 지금 동작하는 것: 엔진 E0~E14, STL·STEP·3MF 생성(build123d), 배선, AI(Claude) 연결, 웹사이트

## 웹사이트 실행

```powershell
pip install -r requirements-web.txt -r requirements-cad.txt
cd frontend; npm install; npm run build; cd ..
python -m hwcopilot.site          # http://localhost:8000
```

- 첫 화면은 formlab(`frontend/`)이고, 설계를 요청하면 엔진이 부품·배선·3D 모델·STL 을 만듭니다.
- 프로젝트 상세 화면(배선도·조립 단계·문서)은 `/p/<ID>` 입니다 (`hwcopilot/web`).
- AI: `.env` 에 키와 `HWCOPILOT_USE_AI=1` 이 있으면 켜집니다 (설계 한 번에 수 분, 사용료 발생). 3D 모양만 AI 로 그리려면 `HWCOPILOT_AI_3D=1`.
- AI CAD: `HWCOPILOT_AI_CAD=1` 이면 템플릿에 없는 전용 부품을 Claude 가 build123d 코드로 설계해 STL·STEP 을 만듭니다
  (`hwcopilot/services/cad_ai.py`). AI 가 쓴 코드를 구문 검사 뒤 별도 프로세스로 실행하지만 진짜 샌드박스는 아니므로
  자기 컴퓨터에서만 켜고, 여러 사람이 쓰는 서버(Vercel 등)에는 켜지 마세요.
- 화면 개발은 [frontend/README.md](frontend/README.md), 배포는 [DEPLOY.md](DEPLOY.md).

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

### 전용 부품·제작·조립 (E6~E9)

- CAD 파일(STEP·STL·3MF)은 `pip install -e .[cad]`(build123d)가 있을 때 만들어집니다. 없으면 같은 매개변수의 해석 모델로
  치수·부피·구멍 검사, 미리보기 SVG, 레이저용 DXF, CNC 도면(SVG)까지만 만듭니다. 파일은 `<프로젝트>_files/` 에 내용 해시로 저장됩니다.
- 조립 단계 판정: `python -m hwcopilot step STP-008 --log 직렬출력.txt` (시험 줄 `TEST <이름> ...` 대조),
  `step STP-007 --value 5.02` (잰 값), `step STP-001 --ok`. 위험 단계는 E14 보호자·지도교사 확인이 먼저입니다.
- 느린 build123d 테스트: `$env:HWCOPILOT_TEST_CAD="1"; python -m pytest tests/test_cad_kernel.py -q`

Windows 콘솔에서 한글이 깨지면 `set PYTHONIOENCODING=utf-8` (PowerShell: `$env:PYTHONIOENCODING="utf-8"`).

## AI 켜기 (선택)

기본은 규칙 기반으로만 동작합니다. Claude(`claude-opus-5-5`)를 쓰려면:

```bash
pip install anthropic
copy .env.example .env           # .env 에 ANTHROPIC_API_KEY=... 를 채운다 (.env 는 git 에 올라가지 않음)
python -m hwcopilot.llm          # 설정 확인 (키 앞 7자와 길이만 보여 줌)
python -m hwcopilot.llm --ping   # 실제로 아주 짧은 요청을 한 번 보내 키가 맞는지 확인 (과금됨)
```

`.env` 대신 환경변수(`ANTHROPIC_API_KEY`, `HWCOPILOT_USE_AI=1`)나 `ant auth login` 도 됩니다. 이미 설정된 환경변수가 `.env` 보다 우선합니다.
BAZE 같은 게이트웨이를 거칠 때는 `ANTHROPIC_BASE_URL=https://api.baze.co/v1/gateway/claude` 와 `ANTHROPIC_AUTH_TOKEN=<게이트웨이 키>` 를 씁니다 (`.env.example` 참고).
Anthropic 키(`sk-ant-`)가 아닌데 `ANTHROPIC_BASE_URL` 이 없으면, 키를 엉뚱한 서버로 보내지 않도록 AI 를 켜지 않습니다.
테스트(`python -m pytest`)는 `.env` 가 있어도 실제 API 를 부르지 않습니다 (`tests/conftest.py`).

AI 출력은 JSON 스키마로 고정되고, 검증 관문을 통과해야만 반영됩니다. 모든 AI 호출은 `graph.ai_log`에 남습니다 (AI 사용 내역서용).
안전 분류기에 막힌 요청은 서버 측 대체 모델(`fallbacks: "default"`)로 다시 시도합니다. AI를 켜면 API 사용료가 듭니다.
