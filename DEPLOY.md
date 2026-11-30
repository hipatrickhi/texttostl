# 웹사이트로 공개하기 — 하드웨어 AI 코파일럿

사이트 하나에 화면 두 개와 엔진 API 가 함께 돕니다. `python -m hwcopilot.site` 가 모두 한 주소에서 띄웁니다.

```
브라우저 ──HTTP──▶ hwcopilot.site (Starlette + uvicorn, 프로세스 하나)
                    ├─ /                     formlab 첫 화면 (frontend/, React — 빌드 결과 frontend/dist)
                    ├─ /api/designs/...      formlab 설계 생성·목록 (hwcopilot/site/)
                    └─ 그 밖 전부 → hwcopilot.web (hwcopilot/web/)
                         ├─ /p/<ID>          프로젝트 작업 화면 (static/*.js, 빌드 불필요)
                         ├─ /api/p/<ID>/...  답변·변경·단계 판정·시험 기록·안전 확인·되돌리기·파일·내보내기
                         └─ 엔진 E0 오케스트레이터 → E1~E14 → 검증 관문(E13) → 프로젝트 그래프
저장: HWCOPILOT_DATA_DIR/projects/<ID>.json  (그래프)
      HWCOPILOT_DATA_DIR/artifacts/           (STL·STEP·SVG·코드, 내용 해시 주소)
```

## 1. 내 컴퓨터에서 먼저 실행해 보기

```bash
pip install -r requirements-web.txt          # 웹 서버
pip install -r requirements-cad.txt          # (선택) 3D 파일 STL·STEP 만들기
cd frontend && npm ci && npm run build && cd ..   # formlab 화면 빌드 (Node.js 24)
python -m hwcopilot.site                     # http://127.0.0.1:8000  (formlab + 엔진)
```

- formlab 없이 엔진 화면만 보려면 `python -m hwcopilot.web` (첫 화면도 엔진 화면, npm 불필요).
- 화면을 고치면서 개발할 때는 `python -m hwcopilot.site --reload` (8000) 와 `cd frontend && npm run dev` (5173) 를 같이 띄웁니다.
  5173 이 `/api`·`/p/`·`/static/` 요청을 8000 으로 넘깁니다. 자세한 것은 `frontend/README.md`.

Windows PowerShell 에서 한글이 깨지면 `$env:PYTHONIOENCODING="utf-8"` 를 먼저 실행하세요.
프로젝트는 실행한 폴더의 `webdata/` 에 저장됩니다 (`HWCOPILOT_DATA_DIR` 로 바꿀 수 있음).

## 2. Docker 로 실행

```bash
docker build -t hwcopilot .                  # 3D 커널 없이 작게: --build-arg WITH_CAD=0
docker run -p 8000:8000 -v hwcopilot-data:/data hwcopilot
```

- 1단계(node:24-slim)에서 `frontend/` 를 빌드하고, 2단계(python:3.13-slim)에 `hwcopilot/` 과 `frontend/dist` 만 복사합니다.
  `.env`(API 키)는 복사하지 않고 `.dockerignore` 로도 막아 둡니다. 비루트 사용자로 돌고, `/api/health` 로 상태를 확인합니다.
- `-v ...:/data` 가 없으면 컨테이너를 지울 때 프로젝트가 모두 사라집니다.

## 3. 인터넷에 공개하기 (예: Render)

1. 이 저장소를 GitHub 에 올립니다 (`.env` 는 `.gitignore` 에 있어 올라가지 않습니다 — 올리기 전에 `git status` 로 확인).
2. [Render](https://render.com) 에 가입 → **New → Blueprint** → 저장소 선택. 루트의 `render.yaml` 대로 서비스가 만들어집니다.
   - Docker 이미지 빌드, 상태 확인 `/api/health`, 영구 디스크 `/data` (1 GB).
   - 영구 디스크는 유료 인스턴스에서만 쓸 수 있습니다. 요금은 Render 요금 페이지에서 확인하세요.
3. 배포가 끝나면 `https://<서비스 이름>.onrender.com` 주소가 생기고 HTTPS 는 자동입니다.
4. 내 도메인을 쓰려면 Render 의 **Settings → Custom Domains** 에서 도메인을 추가하고, 도메인 업체에서 안내된 DNS 레코드를 넣습니다.
5. 이후에는 GitHub 에 push 하면 자동으로 다시 배포됩니다 (`autoDeploy: true`).

다른 곳(Railway, Fly.io, 학교·개인 서버)도 같습니다. 필요한 것은 세 가지뿐입니다:
**Docker 이미지 실행**, **영구 볼륨을 `/data` 에 연결**, **`PORT` 환경변수로 받은 포트로 열기**(Dockerfile 이 처리).
서버 한 대에 직접 올릴 때는 앞에 Caddy·Nginx 같은 HTTPS 프록시를 두고 `HWCOPILOT_TRUST_PROXY=1` 로 둡니다.

## 4. 환경변수

| 이름 | 기본값 | 뜻 |
|---|---|---|
| `HWCOPILOT_DATA_DIR` | `webdata` (Docker: `/data`) | 프로젝트·산출물 저장 폴더. 영구 디스크에 두세요 |
| `HWCOPILOT_USE_AI` | `0` | `1` 이면 Claude 사용 (요구사항 초안·설명 등). 없어도 규칙 기반으로 모두 동작 |
| `ANTHROPIC_BASE_URL` | — | AI 게이트웨이 주소 (예: BAZE `https://api.baze.co/v1/gateway/claude`). **비밀 값**으로 |
| `ANTHROPIC_AUTH_TOKEN` | — | 게이트웨이 키 (Bearer). **비밀 값**으로 넣고 파일·코드에 쓰지 마세요. 이때 `ANTHROPIC_API_KEY` 는 비워 둠 |
| `ANTHROPIC_API_KEY` | — | 게이트웨이 없이 Anthropic 에 직접 붙일 때만 (`sk-ant-…`). **비밀 값** |
| `HWCOPILOT_AI_MODEL` | `claude-opus-5-5` | 게이트웨이가 모델 이름을 다르게 부를 때만 바꿈 |
| `HWCOPILOT_AI_3D` | `0` | `1` 이면 Claude 가 3D 개념 모델을 그림 (설계 판단의 AI 사용으로는 세지 않음) |
| `HWCOPILOT_AI_CAD` | `0` | `1` 이면 Claude 가 build123d 코드로 전용 부품 설계 (build123d 필요) |
| `HWCOPILOT_FRONTEND_DIST` | Docker: `/app/frontend/dist` | formlab 빌드 결과 폴더 |
| `HWCOPILOT_CREATE_PER_HOUR` | `20` | IP 하나가 한 시간에 만들 수 있는 프로젝트 수 (formlab 설계 생성도 같은 값, 카운터는 따로) |
| `HWCOPILOT_POST_PER_MIN` | `60` | IP 하나의 분당 변경 요청 수 |
| `HWCOPILOT_TRUST_PROXY` | Docker: `1` | 프록시 뒤에서 실제 접속 IP 를 `X-Forwarded-For` 로 읽음 |

## 5. AI 를 켤 때 (선택)

- 누구나 들어올 수 있는 사이트에서 AI 를 켜면 방문자마다 사용료가 듭니다. 게이트웨이(BAZE)나 Anthropic 콘솔에서 **월 사용 한도**를 먼저 정하세요.
- Render 에서는 `ANTHROPIC_BASE_URL`·`ANTHROPIC_AUTH_TOKEN` 을 대시보드에서 비밀 값으로 넣고 `HWCOPILOT_USE_AI` 를 `1` 로 바꿉니다
  (`render.yaml` 에 자리가 있음, 값은 저장소에 넣지 않음).
- 요청 제한(위 두 값)을 낮게 두고, 사용량을 지켜본 뒤 늘리세요.
- 모든 AI 호출은 프로젝트의 AI 사용 내역서(문서 탭)에 남습니다.

### AI 가 실제로 켜져 있는지 확인하기 (Vercel·Render 공통)

환경변수 점검표 (값은 여기에 쓰지 말고 대시보드의 비밀 값으로만 넣습니다):

| 확인 | 이름 | 필요한 경우 |
|---|---|---|
| ☐ | `HWCOPILOT_USE_AI` = `1` | 항상 (없으면 AI 꺼짐) |
| ☐ | `ANTHROPIC_API_KEY` | Anthropic 에 직접 붙일 때 (`sk-ant-…`) |
| ☐ | `ANTHROPIC_BASE_URL` + `ANTHROPIC_AUTH_TOKEN` | 게이트웨이를 거칠 때 (이때 `ANTHROPIC_API_KEY` 는 비움) |
| ☐ | `HWCOPILOT_AI_3D` = `1` | 선택: Claude 가 3D 개념 모델을 그림 |
| ☐ | `HWCOPILOT_AI_CAD` = `1` | 선택: Claude 가 build123d 코드로 전용 부품 설계 |

Vercel 에서는 환경변수를 바꾼 뒤 **다시 배포(Redeploy)** 해야 적용됩니다.

확인 방법: 브라우저로 `https://<배포 주소>/api/meta` 를 엽니다.

- `"ai": "on"` 이면 켜져 있습니다. `"gateway": true` 면 게이트웨이를 거칩니다.
- `"ai": "off"` 이면 `reason_code` 가 이유입니다:
  `off_flag`(HWCOPILOT_USE_AI 가 1 이 아님) · `no_package`(anthropic 패키지 없음) · `no_key`(키 없음) ·
  `bad_key`(sk-ant- 키가 아닌데 게이트웨이 주소 없음) · `client_error`(클라이언트 생성 실패 — 서버 로그 확인)
- `features` 는 선택 기능(`ai_3d`, `ai_cad`)과 `build123d` 설치 여부입니다.

`/api/meta` 는 설정만 봅니다. 키가 실제로 통하는지는 내 컴퓨터에서 같은 환경변수로
`python -m hwcopilot ai-check` 를 실행해 확인합니다 (짧은 호출 1번, 사용료가 조금 듭니다).
실행하면 비용 안내 뒤 확인을 묻고, 확인하지 않으면 부르지 않습니다. 묻지 않고 바로 부르려면 `--yes` 를 붙입니다.
설계 결과 화면에 "AI 없이 규칙만으로 만든 결과예요" 가 보이면 그 설계에서는 AI 호출이 하나도 성공하지 않은 것입니다.

## 6. 공개 전에 꼭 확인할 것

- **접근 방식**: 로그인이 없습니다. 프로젝트 주소(`/p/<무작위 ID>`)가 곧 열쇠라서, 링크를 아는 사람은 누구나 열고 고칠 수 있습니다.
  학교·대회처럼 계정이 필요하면 로그인(예: 학교 계정 OAuth)을 앞에 붙여야 합니다.
- **안전 확인**: 보호자·지도교사 확인은 이름과 역할을 입력받아 기록하는 방식이고, 본인 확인은 하지 않습니다.
- **개인정보**: 학생(미성년자)이 씁니다. 저장하는 개인정보는 확인자 이름 정도지만, 설명·메시지에 개인정보를 쓰지 않도록 안내하고
  **개인정보 처리방침** 페이지(수집 항목, 보관 기간, 삭제 방법 — 화면의 '삭제' 버튼)를 준비하세요. 국내 서비스면 개인정보 보호법을 확인하세요.
- **데이터 정확도**: 부품 사양·가격, 센서 정확도, 규정 문구는 대부분 '추정'입니다. 사이트에 그렇게 표시되지만, 공개 전에 데이터시트와 원문으로
  확인할수록 '추정' 표시가 줄어듭니다.
- **백업**: `/data` 폴더를 정기적으로 복사해 두세요 (Render 는 디스크 스냅숏 기능 확인).
- **라이선스**: 서버는 arduino-cli(GPL)를 포함하지 않습니다(컴파일 검사는 '못 함'으로 표시). 넣으려면 별도 프로세스로만 부르고
  상업적 이용이면 Arduino 측 조건을 확인하세요. Ultralytics(AGPL)는 서버에서 쓰지 않습니다.
- **확장**: 지금은 프로세스 하나(파일 저장 + 메모리 잠금, uvicorn 워커 1개)로 동작합니다. 워커를 늘리면 같은 프로젝트에 동시에 써서
  깨질 수 있으니, 사용자가 많아지면 데이터베이스와 공유 잠금으로 바꾼 뒤 늘리세요.
- **이미지 빌드 미확인**: 이 문서를 쓴 PC 에 Docker 가 없어 이미지 빌드는 아직 해 보지 못했습니다. 첫 배포 때 Render 빌드 로그를 확인하세요.

## 7. 문제 해결

| 증상 | 확인할 것 |
|---|---|
| 3D 파일(STL)이 없음 | `requirements-cad.txt`(build123d) 설치 여부. Docker 는 `WITH_CAD=1`(기본) |
| 재배포 뒤 프로젝트가 사라짐 | `/data` 에 영구 디스크가 연결됐는지 |
| 429 오류 | 요청 제한. 환경변수로 조정 |
| 컴파일 검사 '못 함' | 서버에 arduino-cli/PlatformIO 가 없음 (정상). 학생 PC 에서 컴파일 |
| 첫 화면이 엔진 화면으로 나옴 | `frontend/dist` 가 없음 → `npm run build`, 또는 `HWCOPILOT_FRONTEND_DIST` 경로 확인 |

## 8. 개발

```bash
python -m pytest -q tests/test_web.py tests/test_site_adapter.py    # 웹 API·사이트 연결 테스트
```

엔진 API 목록은 `hwcopilot/web/app.py` 의 `make_app()`, formlab 쪽 API 는 `hwcopilot/site/server.py` 에 있습니다.
엔진 작업 화면은 `hwcopilot/web/static/` 의 순수 JS 라 빌드가 필요 없고, formlab 화면은 `frontend/` (React·Vite) 입니다.
