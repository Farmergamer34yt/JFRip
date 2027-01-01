import asyncio
import importlib
import json
import sys
from pathlib import Path

import pytest
from aiohttp import web

sys.path.insert(0, str(Path(__file__).parent.parent))

MATRIX = {"source": "tmdb", "id": 603, "title": "The Matrix", "year": 1999, "tmdb": "603", "genres": ["Action"]}
ID = "0123456789"


@pytest.fixture
def jfrip(tmp_path, monkeypatch):
    monkeypatch.setenv("CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("MEDIA_DIR", str(tmp_path / "media"))
    import app
    return importlib.reload(app)


def copied(jfrip, job_id=ID, **extra):
    """A disc that has been copied but not filed."""
    folder = jfrip.STAGING / job_id
    folder.mkdir(parents=True)
    (folder / "title01.mkv").write_bytes(b"film" * 100)
    return {"id": job_id, "state": "review", "label": "THE_MATRIX", "title": "The Matrix", "kind": "movie", "season": None, "disc": job_id, "message": "", "created": 1,
            "match": dict(MATRIX), "titles": [{"ix": 1, "seconds": 8160, "minutes": 136, "file": "title01.mkv"}], **extra}


def restart(jfrip, jobs):
    jfrip.CONFIG.mkdir(parents=True, exist_ok=True)
    jfrip.write_json("jobs.json", jobs)
    return jfrip.App()


async def settle(app):
    while app.tasks:
        await asyncio.gather(*app.tasks)


def test_undo_puts_everything_back(jfrip):
    async def run():
        app = restart(jfrip, [copied(jfrip)])
        job = app.jobs[0]
        await app.rescan()
        await app.place(job)
        app.learn(job, None)
        await settle(app)
        film = jfrip.MEDIA / "Movies/The Matrix (1999)/The Matrix (1999).mkv"
        assert film.is_file() and app.stats == {"discs": 1, "bytes": 400, "movies": 1, "episodes": 0}
        assert app.learned["labels"]
        await app.undo(job)
        await settle(app)
        assert job["state"] == "review" and not film.parent.exists()
        assert (jfrip.STAGING / ID / "title01.mkv").read_bytes() == b"film" * 100
        assert app.stats["discs"] == app.stats["bytes"] == 0 and not app.learned["labels"]
        await app.place(job)
        assert film.is_file()
        await settle(app)
    asyncio.run(run())


def test_undo_leaves_changed_files_and_other_files_alone(jfrip):
    async def run():
        app = restart(jfrip, [copied(jfrip)])
        job = app.jobs[0]
        await app.rescan()
        await app.place(job)
        film = jfrip.MEDIA / job["files"][0]
        original = film.read_bytes()
        film.write_bytes(b"a better copy")
        with pytest.raises(jfrip.Problem):
            await app.undo(job)
        assert film.read_bytes() == b"a better copy" and job["state"] == "done"
        film.write_bytes(original)
        poster = film.with_name("poster.jpg")
        poster.touch()
        await app.undo(job)
        assert poster.exists() and not film.exists()
        await settle(app)
    asyncio.run(run())


def test_restart_deletes_only_abandoned_copies(jfrip):
    copied(jfrip, "aaaaaaaaaa")
    other = jfrip.STAGING / "something-else"
    other.mkdir()
    app = restart(jfrip, [copied(jfrip), copied(jfrip, "bbbbbbbbbb", state="copying")])
    assert sorted(p.name for p in jfrip.STAGING.iterdir() if p.is_dir()) == [ID, "something-else"]
    assert [j["state"] for j in app.jobs] == ["review", "failed"]


def test_restart_keeps_every_copy_if_the_list_is_damaged(jfrip):
    copied(jfrip)
    jfrip.CONFIG.mkdir(parents=True)
    (jfrip.CONFIG / "jobs.json").write_text("{oops")
    jfrip.App()
    assert (jfrip.STAGING / ID / "title01.mkv").exists()


def test_discs_waiting_for_help_are_never_forgotten(jfrip):
    app = restart(jfrip, [copied(jfrip)] + [{"id": str(n), "state": "done"} for n in range(400)])
    app.save_jobs()
    saved = json.loads((jfrip.CONFIG / "jobs.json").read_text())
    assert len(saved) == 301 and saved[0]["id"] == ID
    assert app.snapshot()["jobs"][-1]["id"] == ID


def test_a_waiting_conversion_carries_on_after_a_restart(jfrip):
    async def run():
        app = restart(jfrip, [copied(jfrip, state="converting")])
        app.settings["quality"] = "small"
        converted = []

        async def convert(job):
            converted.append(job["id"])
        app.convert = convert
        app.resume()
        await settle(app)
        assert converted == [ID] and app.jobs[0]["state"] == "done"
    asyncio.run(run())


def test_notifications(jfrip):
    async def run():
        got = []

        async def hook(request):
            got.append((request.headers["Title"], await request.text()))
            return web.Response()
        server = web.Application()
        server.router.add_post("/discs", hook)
        runner = web.AppRunner(server)
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        port = runner.addresses[0][1]
        app = restart(jfrip, [copied(jfrip)])
        app.settings["notify_url"] = f"http://127.0.0.1:{port}/discs"
        app.ask(app.jobs[0], "Is it “Amélie”?")
        await settle(app)
        assert got == [("JFRip", "The Matrix needs your help. Is it “Amélie”?")]
        app.settings["notify_url"] = f"http://127.0.0.1:{port}/missing"
        assert not await app.notify("x")
        assert app.snapshot()["settings"]["notify_url"] is True
        await runner.cleanup()
    asyncio.run(run())
