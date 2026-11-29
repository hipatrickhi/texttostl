"""웹사이트(API) 테스트. httpx 없이 ASGI 앱을 직접 부른다."""
import asyncio
import io
import json
import zipfile

import pytest

starlette = pytest.importorskip("starlette")


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("HWCOPILOT_DATA_DIR", str(tmp_path / "webdata"))
    monkeypatch.delenv("HWCOPILOT_ARTIFACTS", raising=False)
    monkeypatch.setenv("HWCOPILOT_USE_AI", "0")
    from hwcopilot.services import artifacts
    from hwcopilot.web import app as webapp
    saved = artifacts.store()
    webapp.limiter.hits.clear()
    application = webapp.make_app()
    yield Client(application)
    artifacts._STORE = saved


class Client:
    def __init__(self, app):
        self.app = app

    def request(self, method, path, body=None):
        raw = json.dumps(body).encode() if body is not None else b""
        q = ""
        if "?" in path:
            path, q = path.split("?", 1)
        scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": method, "path": path,
                 "raw_path": path.encode(), "query_string": q.encode(), "scheme": "http", "root_path": "",
                 "server": ("test", 80), "client": ("127.0.0.1", 5000),
                 "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(raw)).encode())]}
        msgs = [{"type": "http.request", "body": raw, "more_body": False}]
        out = {"status": None, "headers": {}, "body": b""}

        async def receive():
            return msgs.pop(0) if msgs else {"type": "http.disconnect"}

        async def send(m):
            if m["type"] == "http.response.start":
                out["status"] = m["status"]
                out["headers"] = {k.decode().lower(): v.decode() for k, v in m["headers"]}
            elif m["type"] == "http.response.body":
                out["body"] += m.get("body", b"")

        asyncio.run(self.app(scope, receive, send))
        return Resp(out)

    def get(self, path):
        return self.request("GET", path)

    def post(self, path, body=None):
        return self.request("POST", path, body if body is not None else {})


class Resp:
    def __init__(self, o):
        self.status, self.headers, self.content = o["status"], o["headers"], o["body"]

    def json(self):
        return json.loads(self.content)

    @property
    def text(self):
        return self.content.decode("utf-8")


def make(client, brief="온도와 습도를 1분마다 기록하는 계측 장치, 예산 10만원"):
    r = client.post("/api/projects", {"brief": brief, "answers": {"equipment": ["fdm", "soldering"]}})
    assert r.status == 200, r.text
    return r.json()["id"]


def test_index_and_security_headers(client):
    r = client.get("/")
    assert r.status == 200 and "<main id=\"app\">" in r.text
    assert "script-src 'self'" in r.headers["content-security-policy"]
    assert r.headers["referrer-policy"] == "no-referrer" and r.headers["x-frame-options"] == "DENY"
    assert client.get("/p/abcdefghijklmnopqrstuvwx").status == 200        # 화면 경로는 같은 index
    assert client.get("/static/app.js").status == 200


def test_create_view_and_validation(client):
    pid = make(client)
    v = client.get(f"/api/p/{pid}").json()
    assert v["brief"].startswith("온도와 습도") and v["parts"] and v["steps"] and v["status"]["stages"]
    assert all("snapshot" not in p for p in v["parts"])
    assert client.post("/api/projects", {"brief": "  "}).status == 400
    assert client.get("/api/p/nope").status == 404
    assert client.get("/api/p/" + "a" * 24).status == 404


def test_answer_change_message(client):
    pid = make(client)
    v = client.get(f"/api/p/{pid}").json()
    q = v["questions"][0]
    assert client.post(f"/api/p/{pid}/answer", {"key": q["key"], "value": "처음"}).status == 200
    r0 = v["requirements"][0]
    assert client.post(f"/api/p/{pid}/change", {"node_id": r0["id"], "fields": {"target": r0["target"]}}).status == 200
    r = client.post(f"/api/p/{pid}/change", {"node_id": "NOPE-1", "fields": {"x": 1}})
    assert r.status == 400 and "없는 항목" in r.json()["error"]
    assert client.post(f"/api/p/{pid}/change", {"node_id": r0["id"], "fields": "x"}).status == 400
    assert client.post(f"/api/p/{pid}/message", {"text": "왜 레귤레이터가 필요해?"}).status == 200
    v2 = client.get(f"/api/p/{pid}").json()
    assert v2["rev"] > v["rev"] and any(e["student"] for e in v2["log"])


def test_files_only_from_own_project(client):
    pid = make(client)
    v = client.get(f"/api/p/{pid}").json()
    code = v["code"][0]["files"][0]
    r = client.get(f"/api/p/{pid}/file/{code['sha256']}")
    assert r.status == 200 and "sandbox" in r.headers["content-security-policy"]
    other = make(client, "라인을 따라가는 로봇카, 예산 15만원")
    # 다른 프로젝트 ID 로는 이 프로젝트가 참조하지 않는 해시를 꺼낼 수 없다
    ov = client.get(f"/api/p/{other}").json()
    own = {f["sha256"] for c in ov["code"] for f in c["files"]}
    if code["sha256"] not in own:
        assert client.get(f"/api/p/{other}/file/{code['sha256']}").status == 404
    assert client.get(f"/api/p/{pid}/file/{'0' * 64}").status == 404


def test_docs_wiring_and_export(client):
    pid = make(client)
    r = client.get(f"/api/p/{pid}/doc?name=research_log.md")
    assert r.status == 200 and r.text.startswith("# 연구일지")
    assert client.get(f"/api/p/{pid}/doc?name=../../etc/passwd").status == 404
    svg = client.get(f"/api/p/{pid}/wiring.svg")
    assert svg.status == 200 and svg.text.startswith("<svg")
    z = client.get(f"/api/p/{pid}/export.zip")
    names = zipfile.ZipFile(io.BytesIO(z.content)).namelist()
    assert "research_log.md" in names and "repro/bom.csv" in names


def test_safety_confirm_roles(client):
    pid = make(client)
    v = client.get(f"/api/p/{pid}").json()
    item = next(i for i in v["safety_issues"] if i.get("confirm_required"))
    bad = client.post(f"/api/p/{pid}/confirm", {"issue_id": item["id"], "by": "나", "role": "학생"})
    assert bad.status == 400
    ok = client.post(f"/api/p/{pid}/confirm", {"issue_id": item["id"], "by": "김교사", "role": "지도교사"})
    assert ok.status == 200
    v2 = client.get(f"/api/p/{pid}").json()
    assert next(i for i in v2["safety_issues"] if i["id"] == item["id"])["state"] == "confirmed"


def test_record_measurements_flow_to_analysis(client):
    pid = make(client)
    v = client.get(f"/api/p/{pid}").json()
    t = next(t for t in v["tests"] if t.get("method") == "measure" and t.get("quantity"))
    for cond, vals in (("실온", [1.0, 1.02, 0.98, 1.01, 0.99]), ("냉장고", [0.8, 0.82, 0.79, 0.81, 0.8])):
        r = client.post(f"/api/p/{pid}/record", {"test_id": t["id"], "values": vals, "quantity": t["quantity"],
                                                 "unit": t.get("unit"), "condition": cond})
        assert r.status == 200, r.text
    v2 = client.get(f"/api/p/{pid}").json()
    t2 = next(x for x in v2["tests"] if x["id"] == t["id"])
    assert {e["condition"] for e in t2["result"]} == {"실온", "냉장고"}
    assert client.post(f"/api/p/{pid}/record", {"test_id": t["id"], "values": ["x"]}).status == 400


def test_step_and_revert_and_delete(client):
    pid = make(client)
    v = client.get(f"/api/p/{pid}").json()
    st = next(s for s in v["steps"] if s["state"] == "ready")
    body = {"step_id": st["id"], "done": True}
    if (st.get("verify") or {}).get("by") == "guardian_or_teacher":
        body.update(by="김교사", role="지도교사")
    assert client.post(f"/api/p/{pid}/step", body).status == 200
    assert client.post(f"/api/p/{pid}/step", {"step_id": "STP-999", "done": True}).status == 400
    v2 = client.get(f"/api/p/{pid}").json()
    rev = next(e["rev"] for e in reversed(v2["log"]) if e["student"])
    assert client.post(f"/api/p/{pid}/revert", {"rev": rev}).status == 200
    assert client.post(f"/api/p/{pid}/revert", {"rev": "x"}).status == 400
    assert client.request("DELETE", f"/api/p/{pid}").json() == {"deleted": True}
    assert client.get(f"/api/p/{pid}").status == 404


def test_rate_limit_on_create(client, monkeypatch):
    monkeypatch.setenv("HWCOPILOT_CREATE_PER_HOUR", "1")
    make(client)
    r = client.post("/api/projects", {"brief": "두 번째"})
    assert r.status == 429
