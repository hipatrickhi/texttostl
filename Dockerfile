# 웹사이트 이미지 (DEPLOY.md 참고)
#   첫 화면: formlab (frontend/, React) — 엔진 API·프로젝트 상세 화면(/p/<ID>): hwcopilot.web
#   docker build -t hwcopilot .                      # 3D 커널(build123d) 없이 작게: --build-arg WITH_CAD=0
#   docker run -p 8000:8000 -v hwcopilot-data:/data hwcopilot
# .env(API 키)는 복사하지 않는다 (.dockerignore). 키는 실행 환경의 비밀 값(secret)으로 넣는다.

# 1) formlab 화면 빌드
FROM node:24-slim AS frontend
WORKDIR /src/frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./
RUN npm run build

# 2) 엔진 + 웹 서버
FROM python:3.13-slim
ARG WITH_CAD=1
ENV PYTHONUNBUFFERED=1 \
    PYTHONIOENCODING=utf-8 \
    PIP_NO_CACHE_DIR=1 \
    HWCOPILOT_DATA_DIR=/data \
    HWCOPILOT_FRONTEND_DIST=/app/frontend/dist \
    HWCOPILOT_TRUST_PROXY=1 \
    HOST=0.0.0.0 \
    PORT=8000
WORKDIR /app
COPY requirements-web.txt requirements-cad.txt ./
RUN pip install -r requirements-web.txt \
    && if [ "$WITH_CAD" = "1" ]; then \
         apt-get update \
         && apt-get install -y --no-install-recommends libgl1 libglib2.0-0 libgomp1 \
         && rm -rf /var/lib/apt/lists/* \
         && pip install -r requirements-cad.txt; \
       fi
COPY hwcopilot/ hwcopilot/
COPY --from=frontend /src/frontend/dist /app/frontend/dist
RUN useradd --create-home app && mkdir -p /data && chown app /data
USER app
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=3 \
  CMD python -c "import os, urllib.request; urllib.request.urlopen('http://127.0.0.1:%s/api/health' % os.environ.get('PORT', '8000'), timeout=4)"
# 프로세스 하나(uvicorn 워커 1개)로 돈다: 프로젝트 잠금·요청 제한이 프로세스 메모리에 있다.
# PORT 환경변수로 받은 포트로 연다 (Render·Railway·Fly.io 공통).
CMD ["python", "-m", "hwcopilot.site"]
