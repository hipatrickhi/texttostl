"""실행 문맥 표시 (스레드·요청마다 따로). 환경변수처럼 프로세스 전체를 바꾸지 않는다.

PREVIEW: 대화 미리보기(agent/preview.py)가 그래프 사본으로 엔진을 돌리는 중이면 True.
         비싸거나 밖에 흔적을 남기는 일(펌웨어 컴파일 등)을 건너뛰는 데 쓴다.
"""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from typing import Iterator

PREVIEW: ContextVar[bool] = ContextVar("hwcopilot_preview", default=False)


@contextmanager
def previewing() -> Iterator[None]:
    token = PREVIEW.set(True)
    try:
        yield
    finally:
        PREVIEW.reset(token)
