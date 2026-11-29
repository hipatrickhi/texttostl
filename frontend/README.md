# Formlab 화면 — 웹사이트 첫 화면

`feat/formlab-import` 브랜치의 Formlab 화면(React + Vite + three.js)을 하드웨어 엔진(`hwcopilot`)에 연결한 것입니다.
원래 Formlab 은 Cloudflare Worker·D1·외부 AI 로 설계를 만들었지만, 여기서는 Python 서버(`hwcopilot/site/`)가
같은 API 를 엔진(E0~E14)으로 처리합니다. 3D 출력 부품은 build123d 로 만든 실제 STL·STEP·3MF 파일을 함께 줍니다.

```
브라우저 ──▶ python -m hwcopilot.site
              ├─ /                      formlab 화면 (frontend/dist)
              ├─ /api/designs/...       formlab API → 엔진 실행 → 화면용 설계 JSON (hwcopilot/site/adapter.py)
              └─ 그 밖의 /api/..., /p/<ID>   엔진 웹 앱 hwcopilot.web (상세 화면, STL 받기, 답변·변경)
```

## 개발 (터미널 두 개)

```powershell
# 1) 엔진 서버 — 저장소 최상위에서
pip install -r requirements-web.txt -r requirements-cad.txt
python -m hwcopilot.site --reload          # http://127.0.0.1:8000

# 2) 화면
cd frontend
npm install
npm run dev                                # http://localhost:5173 ( /api, /p/ 는 8000 으로 넘어감 )
```

저장소 최상위의 `.env` 에 `HWCOPILOT_USE_AI=1` 과 API 키가 있으면 설계할 때마다 Claude 를 부릅니다(사용료).
규칙 기반만 쓰려면 `$env:HWCOPILOT_USE_AI = "0"` 으로 실행하세요.

## 한 주소로 실행 (배포와 같은 방식)

```powershell
cd frontend; npm install; npm run build; cd ..
python -m hwcopilot.site                   # http://127.0.0.1:8000
```

배포(Docker, Render)는 저장소 최상위의 `DEPLOY.md`, `Dockerfile`, `render.yaml` 을 보세요.
Cloudflare Workers 에는 올릴 수 없습니다. STL 을 만드는 build123d(OpenCascade)가 네이티브 라이브러리라서입니다.

## 화면 ↔ 서버 API

| 요청 | 내용 |
|---|---|
| `POST /api/designs/generate` `{prompt, budget}` | 엔진 실행. 줄마다 JSON 하나: `status`(여러 번) → `done {project}` 또는 `error` |
| `GET /api/designs/projects` | 이 브라우저(쿠키 `formlab_session`)가 만든 설계 목록 |
| `GET /api/designs/projects/{id}` | 설계 하나 (다른 브라우저면 404) |
| `GET /api/p/{id}/file/{sha}` | STL·STEP·3MF 받기 (부품 목록의 링크) |
| `/p/{id}` | 엔진 상세 화면: 배선도, 조립 단계, 연구 문서 |

설계 JSON 모양은 `src/lib/design.ts` 의 `Design` 과 같고, `engine` 필드에 상세 화면 주소와 파일 링크가 더 들어 있습니다.
예산 선택(`20만~40만원`)은 엔진이 읽는 문장(`예산 40만원`)으로 바꿔 넘기고, 장비는 3D 프린터·납땜 인두·멀티미터가 있다고 보고 시작합니다.

## 아직 안 된 것

- `src/owner/`, `src/pages/Admin.tsx`, `src/lib/admin.ts`·`data.ts` (원래 템플릿의 관리자 화면)는 라우트에 없고, 서버도 `/api/admin/*` 를 처리하지 않습니다.
- 3D 보기는 개념 모델입니다 (`hwcopilot/site/concept.py`). `HWCOPILOT_AI_3D=1` 이면 Claude 가 요청에 맞는 모양을 그리고
  (설계당 호출 1번), 아니면 분야 규칙으로 그립니다 (수중: 선체·돔·추진기·지느러미, 차량: 차체·바퀴, 드론: 팔·로터).
  실제 형상은 STL 링크로 받습니다.
- 화면 문구 일부가 "AI 생성" 기준으로 쓰여 있습니다. 엔진이 묻는 질문(장비, 크기 등)에 답하는 화면은 아직 없고, 상세 화면(`/p/<ID>`)에서 합니다.
- 진행 메시지는 엔진이 끝날 때까지 4초마다 정해진 문구로 보냅니다 (실제 단계와 일치하지 않을 수 있음).
