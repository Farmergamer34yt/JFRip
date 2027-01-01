"""JFRip: copies each DVD you insert and files it into your Jellyfin library."""
import asyncio
import contextlib
import json
import logging
import os
import re
import shutil
import time
import uuid
from pathlib import Path
from urllib.parse import urlsplit

import aiohttp
from aiohttp import web

import drive as drives
from identify import Finder, classify, parse_label
from library import Collection, Library, safe

logging.basicConfig(level=logging.INFO, format="[JFRip] %(message)s")
log = logging.getLogger("jfrip")

CONFIG = Path(os.environ.get("CONFIG_DIR", "/config"))
MEDIA = Path(os.environ.get("MEDIA_DIR", "/media")).resolve()
PORT = int(os.environ.get("PORT", 8490))
SCALE = float(os.environ.get("TIME_SCALE", 1))
STAGING = MEDIA / ".jfrip"
STATIC = Path(__file__).parent / "static"
FFMPEG, FFPROBE = os.environ.get("FFMPEG", "ffmpeg"), os.environ.get("FFPROBE", "ffprobe")

DEFAULTS = {"automatic": True, "eject": True, "guess": False, "quality": "original", "min_minutes": 15, "movie_library": "", "tv_library": "",
            "tmdb_key": "", "jellyfin_url": "", "jellyfin_key": "", "notify_url": ""}
SECRETS = ("tmdb_key", "jellyfin_key", "notify_url")
ACTIVE = ("reading", "copying", "waiting", "converting", "filing")


def read_json(name, default):
    try:
        return json.loads((CONFIG / name).read_text())
    except FileNotFoundError:
        return default
    except ValueError:
        log.error("%s was damaged and has been set aside.", name)
        (CONFIG / name).rename(CONFIG / f"{name}.damaged-{int(time.time())}")
        return default


def write_json(name, data):
    tmp = CONFIG / f"{name}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(data, f, indent=1)
    os.replace(tmp, CONFIG / name)


class Problem(Exception):
    """Something the person can act on."""


class App:
    def __init__(self):
        CONFIG.mkdir(parents=True, exist_ok=True)
        STAGING.mkdir(parents=True, exist_ok=True)
        (STAGING / ".ignore").touch()
        self.settings = {**DEFAULTS, **read_json("settings.json", {})}
        self.jobs = read_json("jobs.json", None)
        known = self.jobs is not None
        self.jobs = self.jobs or []
        self.stats = {"discs": 0, "bytes": 0, "movies": 0, "episodes": 0, **read_json("stats.json", {})}
        self.learned = {"labels": {}, "routes": [], **read_json("learned.json", {})}
        self.finder = Finder(self.settings)
        self.drives = {}
        self.minders = {}
        self.missing = []
        self.handled = {}
        self.running = {}
        self.reserved = {}
        self.clients = set()
        self.collection = None
        self.scanning = False
        self.file_lock = asyncio.Lock()
        self.convert_lock = asyncio.Lock()
        self.dirty = asyncio.Event()
        self.tasks = set()
        for job in self.jobs:
            if job["state"] in ("reading", "copying"):
                self.clear_staging(job)
                job.update(state="failed", message="JFRip was restarted before this disc finished. Put the disc in again.")
            elif job["state"] in ("waiting", "converting"):
                job.update(state="waiting", message="")
            elif job["state"] in ACTIVE:
                job.update(state="review", message="JFRip was restarted. Check this disc and file it.")

        if known:
            self.sweep_staging()

    def sweep_staging(self):
        """Deletes half-made copies that no disc in the list points to. They can be several gigabytes each."""
        keep = {j["id"] for j in self.jobs}
        for folder in STAGING.iterdir():
            if folder.is_dir() and re.fullmatch(r"[0-9a-f]{10}", folder.name) and folder.name not in keep:
                log.info("Deleting an unfinished copy left in %s", folder)
                shutil.rmtree(folder, ignore_errors=True)

    def resume(self):
        """Carries on with discs that were waiting to be converted when JFRip stopped."""
        for job in self.jobs:
            if job["state"] == "waiting":
                self.spawn(self.finish(job))

    def spawn(self, coro):
        task = asyncio.create_task(coro)
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)
        return task

    # ---------- state ----------
    def changed(self, save=False):
        if save:
            self.save_jobs()
        self.dirty.set()

    def save_jobs(self):
        """Keeps the newest 300 discs, and every disc that still has a copy waiting to be filed."""
        recent = {id(j) for j in self.jobs[-300:]}
        self.jobs = [j for j in self.jobs if id(j) in recent or j["state"] in ("review", *ACTIVE)]
        write_json("jobs.json", self.jobs)

    def count(self, job, sign):
        """Adds a filed disc to the totals, or takes it away again."""
        filed = [t for t in job["titles"] if t.get("dest")]
        self.stats["discs"] += sign
        self.stats["bytes"] += sign * sum(t["bytes"] for t in filed)
        self.stats["movies" if job["kind"] == "movie" else "episodes"] += sign * sum(t.get("span", 1) if job["kind"] == "tv" else 1 for t in filed)
        self.stats = {k: max(0, v) for k, v in self.stats.items()}
        write_json("stats.json", self.stats)

    def job(self, job_id):
        job = next((j for j in self.jobs if j["id"] == job_id), None)
        if not job:
            raise web.HTTPNotFound(text=json.dumps({"error": "That disc is no longer in the list."}), content_type="application/json")
        return job

    def snapshot(self):
        usage = shutil.disk_usage(MEDIA)
        libraries = []
        if self.collection:
            for l in self.collection.libraries:
                libraries.append({"kind": l.kind, "path": str(l.path.relative_to(MEDIA)), "count": l.count, "example": self.collection.style(l).example()})
        public = {k: (bool(v) if k in SECRETS else v) for k, v in self.settings.items()}
        return {
            "drives": [{"name": d["drive"].name, "model": d["drive"].model, "status": d["status"], "job": d.get("job"), "label": d.get("label", ""), "note": d.get("note", "")} for d in self.drives.values()],
            "missing_driver": self.missing,
            "jobs": [{k: v for k, v in j.items() if k != "work"} for i, j in reversed(list(enumerate(self.jobs, 120 - len(self.jobs)))) if i >= 0 or j["state"] == "review"],
            "stats": self.stats,
            "libraries": libraries, "scanning": self.scanning, "settings": public, "free": usage.free, "total": usage.total,
            "learned": len(self.learned["labels"]) + len(self.learned["routes"]),
        }

    async def broadcast(self):
        while True:
            await self.dirty.wait()
            self.dirty.clear()
            if self.clients:
                text = json.dumps(self.snapshot())
                for ws in list(self.clients):
                    try:
                        await asyncio.wait_for(ws.send_str(text), 5)
                    except Exception:
                        self.clients.discard(ws)
            await asyncio.sleep(0.5)

    # ---------- library ----------
    async def rescan(self):
        self.scanning = True
        self.changed()
        try:
            self.collection = await asyncio.to_thread(Collection, MEDIA)
        finally:
            self.scanning = False
            self.changed()
        return self.collection

    # ---------- watching drives ----------
    async def watch(self):
        """Looks for drives being added or removed. Each drive then gets its own minder, so a stuck one cannot hold up the rest."""
        while True:
            try:
                await self.find_drives()
            except Exception:
                log.exception("Drive search failed")
            await asyncio.sleep(3)

    async def find_drives(self):
        found = await asyncio.to_thread(drives.paths)
        for path in found:
            if path in self.drives:
                continue
            try:
                device = await asyncio.to_thread(drives.Drive, path)
            except OSError:
                continue
            log.info("Found drive %s (%s)", path, device.model)
            self.drives[path] = {"drive": device, "status": drives.BUSY}
            self.minders[path] = self.spawn(self.mind(path))
            self.changed()
        for path in [p for p in self.drives if p not in found and p not in self.running]:
            self.minders.pop(path).cancel()
            self.drives.pop(path)
            self.handled.pop(path, None)
            self.changed()
        missing = await asyncio.to_thread(drives.missing_driver)
        if missing != self.missing:
            self.missing = missing
            self.changed()

    async def mind(self, path):
        entry = self.drives[path]
        while True:
            if path not in self.running:
                try:
                    await self.check_drive(path, entry)
                except Exception:
                    log.exception("Drive check failed")
            await asyncio.sleep(2)

    async def check_drive(self, path, entry):
        try:
            status = await asyncio.to_thread(entry["drive"].status)
        except OSError:
            status = drives.BUSY
        if status != entry["status"]:
            entry["status"] = status
            self.changed()
        if status in (drives.EMPTY, drives.OPEN):
            self.handled.pop(path, None)
            entry.pop("job", None)
            entry.pop("label", None)
        elif status == drives.READY and path not in self.handled:
            if self.settings["automatic"]:
                self.start(path)
            elif "label" not in entry:
                try:
                    label, _ = await asyncio.to_thread(entry["drive"].identity)
                except OSError:
                    label = ""
                entry["label"] = label or "Unnamed disc"
                entry.pop("note", None)
                self.changed()

    def start(self, path, again=False):
        self.handled[path] = True
        self.drives[path].pop("note", None)
        self.running[path] = self.spawn(self.process(path, again))
        self.running[path].add_done_callback(lambda _: self.running.pop(path, None))

    async def open_drive(self, entry, note):
        """Opens the drive for the next disc. Some drives need a moment before they let go."""
        entry["note"] = note
        for attempt in range(6):
            try:
                await asyncio.to_thread(entry["drive"].eject)
                self.changed()
                return
            except OSError:
                await asyncio.sleep(1)
        entry["note"] = f"{note} The drive would not open by itself, so press its button."
        self.changed()

    # ---------- one disc ----------
    async def process(self, path, again):
        entry = self.drives[path]
        device = entry["drive"]
        job = {"id": uuid.uuid4().hex[:10], "drive": device.name, "created": int(time.time()), "state": "reading", "label": "", "title": "", "message": "", "progress": 0}
        try:
            label, disc = await asyncio.to_thread(device.identity)
            done = next((j for j in self.jobs if j.get("disc") == disc and j["state"] in ("done", "review", "waiting", "converting", "filing")), None)
            if done and not again:
                entry["job"] = done["id"]
                self.changed()
                if self.settings["automatic"]:
                    await self.open_drive(entry, f"{self.name(done)} was already copied. Ready for the next disc.")
                return
            job.update(disc=disc, label=label)
            self.jobs.append(job)
            entry["job"] = job["id"]
            self.changed(save=True)
            if await asyncio.to_thread(device.locked) and not drives.can_unlock():
                raise Problem("This disc is copy-protected. JFRip can only copy discs that are not locked. The README explains more.")
            inner, titles = await drives.titles(path, SCALE)
            job["label"] = label or inner
            info = parse_label(job["label"])
            choice = classify(titles, info, self.settings["min_minutes"])
            if not choice["titles"]:
                raise Problem(choice.get("note") or "Nothing on this disc could be copied.")
            job.update(kind=choice["kind"], season=info["season"], disc_number=info["disc"], unsure=choice.get("unsure", False), message=choice.get("note", ""),
                       title=info["title"], year=info["year"], titles=[{k: v for k, v in t.items() if k != "key"} for t in choice["titles"]])
            finding = self.spawn(self.identify(job, info))
            try:
                await self.copy(job, path)
            except BaseException:
                finding.cancel()
                raise
            await finding
            self.spawn(self.finish(job))
            if self.settings["automatic"] or self.settings["eject"]:
                await self.open_drive(entry, f"{self.name(job)} is copied. Ready for the next disc.")
        except asyncio.CancelledError:
            self.clear_staging(job)
            job.update(state="cancelled", message="Stopped.")
        except Problem as exc:
            self.clear_staging(job)
            job.update(state="failed", message=str(exc))
            log.warning("%s: %s", job["label"] or device.name, exc)
        except Exception as exc:
            self.clear_staging(job)
            job.update(state="failed", message=str(exc) if isinstance(exc, RuntimeError) else "The disc could not be read. Clean it and try again.")
            log.exception("Disc failed")
        finally:
            self.reserved.pop(job["id"], None)
            self.changed(save=True)
        if job["state"] == "failed":
            self.tell(f"{job['label'] or 'A disc'} was not copied. {job['message']}")
        if job["state"] == "failed" and self.settings["automatic"]:
            await self.open_drive(entry, f"{job['label'] or 'That disc'} was not copied. {job['message']}")

    @staticmethod
    def name(job):
        title = job["match"]["title"] if job.get("match") else job.get("title") or job["label"] or "That disc"
        return f"{title}, season {job['season']}" if job.get("kind") == "tv" and job.get("season") else title

    def clear_staging(self, job):
        shutil.rmtree(STAGING / job["id"], ignore_errors=True)

    async def copy(self, job, path):
        need = sum(t["size"] for t in job["titles"]) * (1.7 if self.settings["quality"] == "small" else 1.05)
        free = shutil.disk_usage(STAGING).free - sum(self.reserved.values())
        if free < need + 1e9:
            raise Problem(f"Not enough space. This disc needs {need / 1e9:.1f} GB and {max(0, free) / 1e9:.1f} GB is free.")
        self.reserved[job["id"]] = need
        folder = STAGING / job["id"]
        folder.mkdir()
        total = sum(t["seconds"] for t in job["titles"])
        done = 0.0
        job["state"] = "copying"
        for t in job["titles"]:
            out = folder / f"title{t['ix']:02}.mkv"
            for attempt in (1, 2):
                await self.ffmpeg(job, ["-f", "dvdvideo", "-title", str(t["ix"]), "-i", path], ["-map", "0:v:0", "-map", "0:a?", "-map", "0:s?", "-c", "copy", *await self.audio_fix(path, t)], out, done, total)
                length, _ = await self.measure(out)
                if length >= t["seconds"] * 0.97 - 2:
                    break
                if attempt == 2:
                    raise Problem(f"Title {t['ix']} stopped early ({length / 60:.0f} of {t['seconds'] / 60:.0f} minutes). The disc may be scratched or copy-protected.")
            done += t["seconds"]
            t["file"] = out.name
        job["progress"] = 1

    async def audio_fix(self, path, t):
        """MKV cannot hold the DVD's own uncompressed sound, so that is stored losslessly as FLAC."""
        process = await asyncio.create_subprocess_exec(FFPROBE, "-v", "error", "-f", "dvdvideo", "-title", str(t["ix"]), "-select_streams", "a", "-show_entries", "stream=codec_name", "-of", "csv=p=0", path,
                                                       stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
        out, _ = await process.communicate()
        return [x for i, codec in enumerate(out.decode().split()) if codec.startswith("pcm_dvd") for x in (f"-c:a:{i}", "flac")]

    async def ffmpeg(self, job, source, options, out, done, total):
        process = await asyncio.create_subprocess_exec(
            "nice", "-n", "10", FFMPEG, "-nostdin", "-v", "error", "-y", *source, *options, "-max_muxing_queue_size", "4096", "-progress", "pipe:1", str(out),
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        errors = []

        async def drain():
            async for line in process.stderr:
                errors.append(line.decode("utf-8", "replace").strip())
                del errors[:-20]

        drainer = asyncio.create_task(drain())
        began = time.monotonic()
        try:
            while line := await asyncio.wait_for(process.stdout.readline(), 600):
                key, _, value = line.decode().strip().partition("=")
                if key == "out_time_us" and value.isdigit():
                    job["progress"] = round(min(1, (done + int(value) / 1e6) / total), 4)
                    spent = time.monotonic() - began
                    ahead = job["progress"] - done / total
                    job["eta"] = int(spent / ahead * (1 - job["progress"])) if ahead > 0.01 else None
                    self.changed()
            if await process.wait():
                log.warning("ffmpeg: %s", " / ".join(errors[-3:]))
        except asyncio.TimeoutError:
            raise Problem("The drive stopped answering. Clean the disc and try again.")
        finally:
            if process.returncode is None:
                process.kill()
                await process.wait()
            drainer.cancel()

    async def measure(self, path):
        process = await asyncio.create_subprocess_exec(FFPROBE, "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path), stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
        out, _ = await process.communicate()
        try:
            return float(out.decode().strip()), process.returncode
        except ValueError:
            return 0.0, process.returncode

    # ---------- what is it ----------
    async def identify(self, job, info):
        memory = self.learned["labels"].get(self.label_key(info))
        if memory and info["title"]:
            job.update(match=memory["match"], kind=memory["kind"], title=memory["match"]["title"], candidates=[])
            return
        minutes = max(t["minutes"] for t in job["titles"])
        try:
            sure, found = await self.finder.identify(job["kind"], info, minutes)
        except (aiohttp.ClientError, asyncio.TimeoutError, RuntimeError, KeyError, ValueError) as exc:
            log.warning("Lookup failed: %s", exc)
            job["candidates"] = []
            job["lookup_error"] = str(exc) if isinstance(exc, RuntimeError) else "The online lookup did not work."
            return
        job["candidates"] = found
        if sure:
            job.update(match=sure, title=sure["title"])
        self.changed()

    @staticmethod
    def label_key(info):
        return safe(info["title"]).lower()

    async def finish(self, job, converted=False):
        """Converts if asked to, then files the disc, or asks for help if anything is uncertain."""
        try:
            if self.settings["quality"] == "small" and not converted:
                await self.convert(job)
            if not job.get("match") and self.settings["guess"]:
                self.guess(job)
            if not job.get("match"):
                return self.ask(job, job.get("lookup_error") or "JFRip is not sure what this disc is.")
            if job.get("unsure") and not self.settings["guess"]:
                return self.ask(job, job["message"] or "This disc is unusual, so check it before it is filed.")
            async with self.file_lock:
                await self.rescan()
                if job["kind"] == "tv":
                    reason = await self.number_episodes(job)
                    if reason:
                        return self.ask(job, reason)
                await self.place(job)
            self.retry_waiting(job)
        except Problem as exc:
            self.ask(job, str(exc))
        except Exception:
            log.exception("Filing failed")
            self.ask(job, "Filing did not work. The copy is safe. Check the details and try again.")

    @staticmethod
    def guess(job):
        """Uses the best match when nobody wants to be asked, but only if the name is reasonably close."""
        best = next(iter(job.get("candidates") or []), None)
        if best and best["score"] >= 0.75:
            job.update(match=best, title=best["title"], guessed=True)

    def retry_waiting(self, done):
        """Discs copied out of order, or in several drives at once, are filed as soon as the one before them is."""
        for job in self.jobs:
            if job["state"] == "review" and job.get("needs_disc") and self.same_season(job, done) and job["needs_disc"] == done.get("disc_number"):
                job.update(state="filing", message="")
                self.spawn(self.finish_waiting(job))

    async def finish_waiting(self, job):
        job.pop("needs_disc", None)
        await self.finish(job, converted=True)

    @staticmethod
    def same_season(a, b):
        return bool(a.get("match") and b.get("match")) and a.get("kind") == b.get("kind") == "tv" and a["match"]["title"] == b["match"]["title"] and a.get("season") == b.get("season")

    def ask(self, job, reason):
        job.update(state="review", message=reason)
        self.changed(save=True)
        if not job.get("needs_disc"):
            self.tell(f"{self.name(job)} needs your help. {reason}")

    async def convert(self, job):
        job.update(state="waiting", progress=0)
        self.changed(save=True)
        async with self.convert_lock:
            job["state"] = "converting"
            total, done = sum(t["seconds"] for t in job["titles"]), 0.0
            for t in job["titles"]:
                if t.get("small"):
                    done += t["seconds"]
                    continue
                source = STAGING / job["id"] / t["file"]
                out = source.with_suffix(".small.mkv")
                await self.ffmpeg(job, ["-i", str(source)], ["-map", "0", "-c", "copy", "-c:v", "libx264", "-preset", "medium", "-crf", "19", "-vf", "bwdif=mode=send_frame:deint=interlaced"], out, done, total)
                if (await self.measure(out))[0] >= t["seconds"] * 0.97 - 2:
                    out.replace(source)
                else:
                    out.unlink(missing_ok=True)
                    log.warning("Converting title %s failed, so the original was kept.", t["ix"])
                t["small"] = True
                done += t["seconds"]
                self.changed(save=True)

    async def number_episodes(self, job):
        """Continues from the last episode already in the library. Returns a reason if that would be a guess."""
        season, disc = job.get("season"), job.get("disc_number")
        if not season:
            return "The label does not say which season this is."
        hit = self.collection.find("tv", job["match"])
        have = hit[1].episodes.get(season, set()) if hit else set()
        first = 1
        if disc in (None, 1) and have:
            return f"Season {season} already has episodes, so check which ones these are."
        if disc and disc > 1:
            before = next((j for j in reversed(self.jobs) if j["state"] == "done" and self.same_season(j, job) and j.get("disc_number") == disc - 1), None)
            if not before:
                job["needs_disc"] = disc - 1
                return f"This is disc {disc}. It files itself once disc {disc - 1} has been filed, or you can number the episodes here."
            first = max(t["episode"] + t.get("span", 1) for t in before["titles"] if t.get("episode") is not None)
        known = {e["number"]: e for e in await self.finder.episodes(job["match"], season)}
        number = first
        for t in job["titles"]:
            t["episode"] = number
            number += t.get("span", 1)
        if known and number - 1 > max(known):
            return f"This disc has more episodes than are left in season {season}."
        lengths = [known[t["episode"]]["runtime"] for t in job["titles"] if t["episode"] in known]
        if any(r and abs(r - t["minutes"]) > max(12, r * 0.4) for r, t in zip(lengths, job["titles"]) if t.get("span", 1) == 1):
            return "The episode lengths do not match the ones listed online."
        self.name_episodes(job, known)
        return None

    @staticmethod
    def name_episodes(job, known):
        for t in job["titles"]:
            if t.get("episode") is None:
                continue
            names = [known[n]["name"] for n in range(t["episode"], t["episode"] + t.get("span", 1)) if n in known and known[n]["name"]]
            t["name"] = " + ".join(names)

    # ---------- filing ----------
    def plan(self, job, library=None):
        """Lists where each file will go, without touching anything."""
        match, kind = job["match"], job["kind"]
        hit = self.collection.find(kind, match)
        if library and hit and hit[0].path != self.inside(library):
            hit = None
        if library and not hit:
            path = self.inside(library)
            target = next((l for l in self.collection.of(kind) if l.path == path), None) or Library(kind, path)
        elif hit:
            target = hit[0]
        else:
            target = self.collection.choose(kind, match, self.settings[f"{kind}_library"] and self.inside(self.settings[f"{kind}_library"]), self.learned["routes"])
        style = self.collection.style(target)
        moves = []
        if kind == "movie":
            folder = target.path / style.title_folder(match)
            if hit:
                raise Problem(f"{match['title']} is already in your library, in {hit[1].path.relative_to(MEDIA)}.")
            moves.append((job["titles"][0], folder / f"{style.movie_file(match)}.mkv"))
        else:
            show = hit[1].path if hit else target.path / style.title_folder(match)
            season = job["season"]
            folder = hit[1].season_dirs.get(season) if hit else None
            if not folder:
                name = style.season.format(s=season) if style.season else ""
                sample = next(iter(hit[1].season_dirs.values()), None) if hit else None
                if sample:
                    stem = sample.name.rstrip("0123456789")
                    name = f"{stem}{season:0{len(sample.name) - len(stem)}}"
                folder = show / name if name else show
            for t in job["titles"]:
                if t.get("episode") is None:
                    continue
                moves.append((t, folder / f"{style.episode_file(match, season, t['episode'], t['episode'] + t.get('span', 1) - 1, t.get('name'))}.mkv"))
        if not moves:
            raise Problem("Choose at least one episode to keep.")
        if len({m[1] for m in moves}) != len(moves):
            raise Problem("Two titles have the same episode number.")
        have = hit[1].episodes.get(job["season"], set()) if hit and kind == "tv" else set()
        for t, dest in moves:
            self.inside(dest)
            if dest.exists() or (kind == "tv" and t["episode"] in have):
                raise Problem(f"{dest.relative_to(MEDIA)} is already there. Nothing was replaced.")
        return target, moves

    @staticmethod
    def inside(path):
        path = Path(os.path.normpath(MEDIA / path))
        if not path.is_relative_to(MEDIA) or path.is_relative_to(STAGING) or not Path(os.path.realpath(path)).is_relative_to(MEDIA):
            raise Problem("Choose a folder inside your media folder.")
        return path

    async def place(self, job, library=None):
        """Moves the files into the library. The caller holds file_lock."""
        target, moves = self.plan(job, library)
        job["state"] = "filing"
        self.changed()
        await asyncio.to_thread(self.move, job, target.path, moves)
        for t, dest in moves:
            t.update(dest=str(dest.relative_to(MEDIA)), bytes=dest.stat().st_size)
        self.count(job, 1)
        job.update(state="done", message="", library=str(target.path.relative_to(MEDIA)), files=[str(d.relative_to(MEDIA)) for _, d in moves], finished=int(time.time()), undo=True)
        for key in ("candidates", "needs_disc"):
            job.pop(key, None)
        self.clear_staging(job)
        log.info("Filed %s in %s", job["match"]["title"], moves[0][1].parent)
        self.changed(save=True)
        self.spawn(self.rescan())
        self.spawn(self.tell_jellyfin())
        self.tell(f"{self.name(job)} is in your library.")

    async def undo(self, job):
        """Takes a filed disc back out of the library so it can be filed again. The caller holds file_lock."""
        titles = [t for t in job["titles"] if t.get("dest")]
        paths = [(self.inside(t["dest"]), STAGING / job["id"] / t["file"], t) for t in titles]
        for path, _, t in paths:
            if not path.is_file() or path.stat().st_size != t["bytes"]:
                raise Problem(f"{t['dest']} was moved, changed or deleted, so this cannot be undone here.")
        library = self.inside(job["library"])
        await asyncio.to_thread(self.take_back, [p[:2] for p in paths], library)
        self.count(job, -1)
        for t in titles:
            t.pop("dest"), t.pop("bytes")
        job["titles"] = titles
        for key in ("files", "library", "finished", "undo", "guessed"):
            job.pop(key, None)
        # The answer that put it there was wrong, so do not use it again for the next disc.
        if self.learned["labels"].pop(self.label_key(parse_label(job["label"])), None):
            write_json("learned.json", self.learned)
        job.update(state="review", message="Taken back out of your library. Correct the details and file it again.")
        self.changed(save=True)
        self.spawn(self.rescan())
        self.spawn(self.tell_jellyfin())

    @staticmethod
    def take_back(paths, library):
        moved = []
        try:
            for path, staged in paths:
                staged.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(path, staged)
                moved.append((path, staged))
        except OSError:
            for path, staged in moved:
                shutil.move(staged, path)
            raise
        for folder in {p.parent for p, _ in paths}:
            while folder != library and folder.is_relative_to(library):
                try:
                    folder.rmdir()
                except OSError:
                    break
                folder = folder.parent

    def tell(self, text):
        if self.settings["notify_url"]:
            self.spawn(self.notify(text))

    async def notify(self, text):
        """Sends a message to a Discord webhook, or as plain text to ntfy and similar services."""
        url = self.settings["notify_url"]
        discord = re.match(r"https://(\w+\.)?discord(app)?\.com/api/webhooks/", url)
        body = {"json": {"content": text[:1900], "allowed_mentions": {"parse": []}}} if discord else {"data": text.encode(), "headers": {"Title": "JFRip", "Content-Type": "text/plain; charset=utf-8"}}
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15)) as s:
                async with s.post(url, **body) as r:
                    r.raise_for_status()
            return True
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as exc:
            log.warning("The notification could not be sent: %s", type(exc).__name__)
            return False

    def move(self, job, library, moves):
        parent = library
        while not parent.exists():
            parent = parent.parent
        like = parent.stat()

        def own(path, mode):
            with contextlib.suppress(OSError):
                os.chown(path, like.st_uid, like.st_gid)
                os.chmod(path, mode)

        placed = []
        try:
            for t, dest in moves:
                missing = [p for p in (dest.parent, *dest.parent.parents) if not p.exists()]
                dest.parent.mkdir(parents=True, exist_ok=True)
                for p in missing:
                    own(p, (like.st_mode & 0o777) | 0o755)
                source = STAGING / job["id"] / t["file"]
                try:
                    os.link(source, dest)
                except FileExistsError:
                    raise Problem(f"{dest.relative_to(MEDIA)} is already there. Nothing was replaced.")
                except OSError:
                    part = dest.with_name(f".{dest.name}.part")
                    shutil.copyfile(source, part)
                    if dest.exists():
                        part.unlink()
                        raise Problem(f"{dest.relative_to(MEDIA)} is already there. Nothing was replaced.")
                    part.rename(dest)
                placed.append(dest)
                own(dest, 0o664)
        except BaseException:
            for dest in placed:
                dest.unlink(missing_ok=True)
            raise

    async def tell_jellyfin(self):
        url, key = self.settings["jellyfin_url"].rstrip("/"), self.settings["jellyfin_key"]
        if not url or not key:
            return
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20)) as s:
                async with s.post(f"{url}/Library/Refresh", headers={"Authorization": f'MediaBrowser Token="{key}"'}) as r:
                    r.raise_for_status()
        except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
            log.warning("Jellyfin could not be told to refresh: %s", exc)

    # ---------- learning from corrections ----------
    def learn(self, job, library):
        info = parse_label(job["label"])
        slim = {k: v for k, v in job["match"].items() if k not in ("score", "sure", "overview")}
        if info["title"]:
            self.learned["labels"][self.label_key(info)] = {"kind": job["kind"], "match": slim}
        genres = sorted({g.lower() for g in job["match"].get("genres", [])})
        if library and genres:
            route = {"kind": job["kind"], "genres": genres, "library": str(self.inside(library))}
            self.learned["routes"] = [r for r in self.learned["routes"] if (r["kind"], r["genres"]) != (route["kind"], route["genres"])][-200:] + [route]
        write_json("learned.json", self.learned)


# ---------- web ----------
state: App


def reply(**data):
    return web.json_response({"ok": True, **data})


@web.middleware
async def guard(request, handler):
    origin = request.headers.get("Origin")
    if origin and urlsplit(origin).netloc.lower() != request.host.lower():
        return web.json_response({"error": "Open JFRip directly to do that."}, status=403)
    try:
        response = await handler(request)
    except Problem as exc:
        return web.json_response({"error": str(exc)}, status=409)
    except (KeyError, ValueError, TypeError) as exc:
        log.warning("Bad request: %r", exc)
        return web.json_response({"error": "That request was not valid."}, status=400)
    if not response.prepared:
        response.headers.setdefault("Cache-Control", "no-cache")
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Content-Security-Policy"] = "default-src 'self'; style-src 'self' 'unsafe-inline'; frame-ancestors 'self'"
    return response


async def events(request):
    ws = web.WebSocketResponse(heartbeat=20)
    await ws.prepare(request)
    await ws.send_json(state.snapshot())
    state.clients.add(ws)
    try:
        async for _ in ws:
            pass
    finally:
        state.clients.discard(ws)
    return ws


async def drive_action(request):
    entry = next((d for d in state.drives.values() if d["drive"].name == request.match_info["name"]), None)
    if not entry:
        raise Problem("That drive is not connected.")
    path = entry["drive"].path
    if path in state.running:
        raise Problem("The drive is busy. Stop the copy first.")
    if request.match_info["action"] == "eject":
        try:
            await asyncio.to_thread(entry["drive"].eject)
        except OSError:
            raise Problem("The drive did not open.")
    else:
        if entry["status"] != drives.READY:
            raise Problem("There is no disc in the drive.")
        state.start(path, again=True)
    return reply()


async def job_stop(request):
    job = state.job(request.match_info["id"])
    path = next((p for p, d in state.drives.items() if d.get("job") == job["id"] and p in state.running), None)
    if not path or job["state"] not in ("reading", "copying"):
        raise Problem("This disc is not being copied.")
    state.running[path].cancel()
    return reply()


async def job_remove(request):
    job = state.job(request.match_info["id"])
    if job["state"] in ACTIVE:
        raise Problem("This disc is still being worked on.")
    state.clear_staging(job)
    state.jobs.remove(job)
    state.changed(save=True)
    return reply()


async def job_undo(request):
    job = state.job(request.match_info["id"])
    async with state.file_lock:
        if job["state"] != "done" or not job.get("undo"):
            raise Problem("This disc cannot be undone.")
        try:
            await state.undo(job)
        except OSError:
            log.exception("Undo failed")
            raise Problem("The files could not be moved. Check that JFRip can write to that folder.")
    return reply()


async def notify_test(request):
    if not state.settings["notify_url"]:
        raise Problem("Save a notification address first.")
    if not await state.notify("This is a test from JFRip."):
        raise Problem("The message could not be sent. Check the address.")
    return reply()


async def metrics(request):
    """Totals in the format Prometheus reads."""
    usage = await asyncio.to_thread(shutil.disk_usage, MEDIA)
    values = [("discs_filed", "Discs filed in the library", state.stats["discs"]), ("filed_bytes", "Size of everything filed", state.stats["bytes"]),
              ("discs_waiting", "Discs that need help", sum(j["state"] == "review" for j in state.jobs)), ("discs_active", "Discs being worked on", sum(j["state"] in ACTIVE for j in state.jobs)),
              ("drives", "DVD drives connected", len(state.drives)), ("media_free_bytes", "Free space in the media folder", usage.free)]
    return web.Response(text="".join(f"# HELP jfrip_{n} {d}\n# TYPE jfrip_{n} gauge\njfrip_{n} {v}\n" for n, d, v in values), headers={"Content-Type": "text/plain; version=0.0.4; charset=utf-8"})


async def search(request):
    data = await request.json()
    kind = "tv" if data["kind"] == "tv" else "movie"
    try:
        found = await state.finder.search(kind, str(data["title"]).strip()[:120])
    except (aiohttp.ClientError, asyncio.TimeoutError):
        raise Problem("The online lookup did not work. Try again, or type the details yourself.")
    except RuntimeError as exc:
        raise Problem(str(exc))
    return reply(results=found)


def corrected(job, data):
    """A copy of the job with the person's answers applied."""
    fixed = json.loads(json.dumps(job))
    m = data["match"]
    title = str(m["title"]).strip()
    if not title:
        raise Problem("Enter a title.")
    known = next((c for c in job.get("candidates") or [] if c["source"] == m.get("source") and str(c["id"]) == str(m.get("id"))), None)
    text = lambda k: str(m[k])[:40] if m.get(k) else None
    fixed["match"] = known or {"source": str(m.get("source") or "manual"), "id": m.get("id"), "title": title, "year": int(m["year"]) if m.get("year") else None,
                               "genres": [str(g) for g in m.get("genres") or []], "tmdb": text("tmdb"), "imdb": text("imdb"), "tvdb": text("tvdb")}
    fixed["kind"] = "tv" if data["kind"] == "tv" else "movie"
    if fixed["kind"] == "tv":
        fixed["season"] = max(0, min(9999, int(data["season"])))
        picks = {int(p["ix"]): p for p in data["episodes"]}
        for t in fixed["titles"]:
            pick = picks.get(t["ix"], {})
            t["episode"] = int(pick["episode"]) if pick.get("episode") not in (None, "") else None
            t["span"] = max(1, min(4, int(pick.get("span") or 1)))
            t["name"] = ""
    else:
        chosen = int(data.get("title_ix") or fixed["titles"][0]["ix"])
        fixed["titles"].sort(key=lambda t: t["ix"] != chosen)
    return fixed


async def job_file(request):
    job = state.job(request.match_info["id"])
    if job["state"] != "review":
        raise Problem("This disc is not waiting for you.")
    data = await request.json()
    fixed = corrected(job, data)
    if not state.collection or not data.get("preview"):
        await state.rescan()
    if fixed["kind"] == "tv" and fixed["match"]["source"] in ("tmdb", "tvmaze"):
        state.name_episodes(fixed, {e["number"]: e for e in await state.finder.episodes(fixed["match"], fixed["season"])})
    library = data.get("library") or None
    if data.get("preview"):
        _, moves = state.plan(fixed, library)
        return reply(files=[str(d.relative_to(MEDIA)) for _, d in moves])
    state.plan(fixed, library)
    if job["state"] != "review":
        raise Problem("This disc is already being filed.")
    job.update(fixed)
    try:
        async with state.file_lock:
            await state.rescan()
            await state.place(job, library)
    except Problem:
        state.ask(job, job.get("message") or "Check this disc and file it.")
        raise
    except Exception:
        log.exception("Filing failed")
        state.ask(job, "Filing did not work. The copy is safe.")
        raise Problem("The files could not be moved. Check that JFRip can write to that folder.")
    state.learn(job, library)
    state.retry_waiting(job)
    return reply(files=job["files"])


async def save_settings(request):
    data = await request.json()
    new = dict(state.settings)
    for k in ("automatic", "eject", "guess"):
        if k in data:
            new[k] = bool(data[k])
    if "quality" in data:
        new["quality"] = "small" if data["quality"] == "small" else "original"
    if "min_minutes" in data:
        new["min_minutes"] = max(1, min(120, int(data["min_minutes"])))
    for k in ("movie_library", "tv_library"):
        if k in data:
            new[k] = str(state.inside(data[k]).relative_to(MEDIA)) if data[k] else ""
    if "jellyfin_url" in data:
        url = str(data["jellyfin_url"]).strip()
        if url and not url.startswith(("http://", "https://")):
            raise Problem("The Jellyfin address needs to start with http:// or https://")
        new["jellyfin_url"] = url
    if data.get("notify_url") and not str(data["notify_url"]).strip().startswith(("http://", "https://")):
        raise Problem("The notification address needs to start with http:// or https://")
    for k in SECRETS:
        if data.get(k):
            new[k] = str(data[k]).strip()
        elif data.get(f"clear_{k}"):
            new[k] = ""
    state.settings.update(new)
    write_json("settings.json", state.settings)
    state.changed()
    return reply()


async def folders(request):
    here = state.inside(request.query.get("path", ""))
    try:
        names = sorted((e.name for e in os.scandir(here) if e.is_dir(follow_symlinks=False) and not e.name.startswith((".", "@"))), key=str.lower)
    except OSError:
        raise Problem("That folder cannot be opened.")
    return reply(path="" if here == MEDIA else str(here.relative_to(MEDIA)), folders=names)


async def find_drives(request):
    await state.find_drives()
    return reply(count=len(state.drives))


async def rescan(request):
    await state.rescan()
    return reply()


async def forget(request):
    state.learned.update(labels={}, routes=[])
    write_json("learned.json", state.learned)
    state.changed()
    return reply()


async def index(request):
    return web.FileResponse(STATIC / "index.html")


async def health(request):
    return reply()


async def lifecycle(app):
    global state
    state = App()
    state.resume()
    tasks = [asyncio.create_task(state.broadcast()), asyncio.create_task(state.rescan()), asyncio.create_task(state.watch())]
    log.info("Media folder: %s. Open http://<this server>:%s", MEDIA, PORT)
    yield
    for task in [*tasks, *state.running.values()]:
        task.cancel()
    await asyncio.gather(*tasks, *state.running.values(), return_exceptions=True)
    state.save_jobs()
    await state.finder.close()


def make_app():
    app = web.Application(middlewares=[guard])
    app.cleanup_ctx.append(lifecycle)
    app.add_routes([
        web.get("/", index), web.get("/api/health", health), web.get("/api/events", events),
        web.post("/api/drives", find_drives), web.post(r"/api/drives/{name}/{action:eject|copy}", drive_action), web.post("/api/jobs/{id}/stop", job_stop),
        web.post("/api/jobs/{id}/undo", job_undo), web.post("/api/notify", notify_test), web.get("/metrics", metrics),
        web.delete("/api/jobs/{id}", job_remove), web.post("/api/jobs/{id}/file", job_file), web.post("/api/search", search),
        web.post("/api/settings", save_settings), web.get("/api/folders", folders), web.post("/api/rescan", rescan), web.post("/api/forget", forget),
        web.static("/static/", STATIC)])
    return app


if __name__ == "__main__":
    web.run_app(make_app(), host="0.0.0.0", port=PORT, print=None, access_log=None, shutdown_timeout=5)
