from contextlib import asynccontextmanager

from starlette.testclient import TestClient

from sbagent import service as service_mod
from sbagent.sb.client import SBUnavailableError
from sbagent.service import Service
from sbagent.web import build_app
from tests.fakes.fake_space import FakeTasks, make_agent, make_cfg


def test_web_health_upload_and_auth(tmp_path):
    svc = Service(make_cfg(tmp_path, WEB__TOKEN="s3cret"))
    client = TestClient(build_app(svc))
    r = client.get("/health")
    assert r.status_code == 200 and r.json()["status"] == "ok"
    assert "<form" in client.get("/").text

    files = [("files", ("note.md", b"# Hi\ntext\n", "text/markdown"))]
    r = client.post("/upload", data={"token": "wrong"}, files=files)
    assert r.status_code == 403 and svc.queue.empty()

    files = [
        ("files", ("note.md", b"# Hi\ntext\n", "text/markdown")),
        ("files", ("image.png", b"\x89PNG", "image/png")),
    ]
    r = client.post("/upload", data={"token": "s3cret"}, files=files)
    assert r.status_code == 200
    assert "note.md: queued" in r.text and "image.png: skipped" in r.text
    assert svc.queue.qsize() == 1

    assert client.get("/jobs").status_code == 401
    jobs = client.get("/jobs", headers={"Authorization": "Bearer s3cret"}).json()
    assert jobs[0]["file"] == "note.md" and jobs[0]["status"] == "queued"


async def test_service_cycle_imports_uploads_and_fixes(tmp_path, monkeypatch):
    tasks = FakeTasks(fix=lambda c: c.replace("teh", "the"))
    agent, space, _ = make_agent(
        tmp_path, {"Note": "---\nagent: fix\n---\nThis is teh text.\n"}, tasks
    )

    @asynccontextmanager
    async def fake_open(cfg, llm=True):
        yield agent

    monkeypatch.setattr(service_mod, "open_agent", fake_open)
    svc = Service(agent.cfg)
    job = svc.submit("upload.md", "# Uploaded\nhello\n")
    await svc.cycle({"fix", "inbox", "map"})
    assert svc.state["last_error"] == ""
    assert job.status == "done" and job.page == "Uploaded"
    assert space.pages["Note"] == "This is the text.\n"
    assert "Agent/Rules" in space.pages and "Library/Agent/Commands" in space.pages
    assert any(p.startswith("Agent/Log/") for p in space.pages)


async def test_service_survives_unreachable_silverbullet(tmp_path, monkeypatch):
    @asynccontextmanager
    async def down(cfg, llm=True):
        raise SBUnavailableError("Cannot reach SilverBullet")
        yield

    monkeypatch.setattr(service_mod, "open_agent", down)
    svc = Service(make_cfg(tmp_path))
    await svc.cycle({"map"})
    assert svc.state["silverbullet"] == "unreachable"
    alive, info = svc.health()
    assert alive and "Cannot reach" in info["last_error"]
