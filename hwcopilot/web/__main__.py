"""python -m hwcopilot.web [--host 0.0.0.0] [--port 8000] — 개발·단일 서버 실행."""
import argparse
import os

import uvicorn


def main() -> None:
    ap = argparse.ArgumentParser(description="하드웨어 AI 코파일럿 웹 서버")
    ap.add_argument("--host", default=os.environ.get("HOST", "127.0.0.1"))
    ap.add_argument("--port", type=int, default=int(os.environ.get("PORT", "8000")))
    args = ap.parse_args()
    uvicorn.run("hwcopilot.web.app:app", host=args.host, port=args.port, proxy_headers=True)


if __name__ == "__main__":
    main()
