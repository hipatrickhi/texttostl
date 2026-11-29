from base64 import b64decode
from urllib.parse import urlsplit

from workers import Response, WorkerEntrypoint

from _workbench_assets import ASSETS
from hwcopilot.services.workbench import analyze_request


class Default(WorkerEntrypoint):
    async def fetch(self, request):
        path = urlsplit(request.url).path
        if path != "/api/analyze":
            if request.method not in {"GET", "HEAD"}:
                return Response("Method not allowed", status=405)
            asset = ASSETS.get("/index.html" if path == "/" else path)
            if not asset:
                return Response("Not found", status=404)
            media_type, encoded = asset
            cache = "public, max-age=31536000, immutable" if path.startswith("/assets/") else "public, max-age=300"
            return Response(None if request.method == "HEAD" else b64decode(encoded), headers={
                "Content-Type": media_type, "Cache-Control": cache, "X-Content-Type-Options": "nosniff",
            })
        if request.method != "POST":
            return Response.json({"error": "설계 분석 요청이 아니에요."}, status=405)
        length = request.headers.get("Content-Length")
        if not length or not length.isdigit() or int(length) > 80000:
            return Response.json({"error": "설계 내용을 줄여서 다시 시도해 주세요."}, status=413)
        status, data = analyze_request(await request.text())
        return Response.json(data, status=status, headers={"Cache-Control": "no-store"})
