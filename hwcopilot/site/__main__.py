"""python -m hwcopilot.site [--host 127.0.0.1] [--port 8000] [--reload]

formlab 화면 + 엔진 API 웹사이트를 띄운다 (hwcopilot/site/server.py).
배포 환경에서는 HOST=0.0.0.0, PORT=<플랫폼이 주는 포트> 로 실행한다.
"""
from __future__ import annotations

import argparse
import os


def main() -> None:
    ap = argparse.ArgumentParser(prog="python -m hwcopilot.site")
    ap.add_argument("--host", default=os.environ.get("HOST", "127.0.0.1"))
    ap.add_argument("--port", type=int, default=int(os.environ.get("PORT", "8000")))
    ap.add_argument("--reload", action="store_true", help="코드가 바뀌면 다시 시작 (개발용)")
    args = ap.parse_args()
    import uvicorn

    behind_proxy = os.environ.get("HWCOPILOT_TRUST_PROXY") == "1"
    # 워커는 하나: 프로젝트 잠금·요청 제한이 프로세스 메모리에 있어 여러 워커면 같은 프로젝트에 동시에 쓸 수 있다.
    # 플랫폼 프록시(Render 등) 뒤에서는 그 프록시가 보낸 X-Forwarded-For/Proto 를 믿어야 https·접속 IP 가 맞는다.
    uvicorn.run("hwcopilot.site.server:app", host=args.host, port=args.port, reload=args.reload, workers=1,
                proxy_headers=True, forwarded_allow_ips="*" if behind_proxy else "127.0.0.1")


if __name__ == "__main__":
    main()
