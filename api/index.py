"""Vercel 서버리스 함수: 엔진 API (가벼운 버전).

화면(frontend/dist)은 Vercel 이 정적 파일로 내고, /api/·/p/·/static/ 요청만 여기로 온다 (vercel.json).
제약: build123d 가 없어 STL·STEP 파일은 만들지 않고, /tmp 는 임시라 만든 설계가 오래 남지 않는다.
전체 기능(STL, 저장)은 Docker·Render 배포를 쓴다 (DEPLOY.md).
"""
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ.setdefault("HWCOPILOT_DATA_DIR", "/tmp/webdata")
os.environ.setdefault("HWCOPILOT_TRUST_PROXY", "1")

from hwcopilot.site.server import app  # noqa: E402,F401  (Vercel 이 ASGI 앱 `app` 을 찾는다)
