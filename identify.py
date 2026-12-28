"""Works out what a disc is from its label, its running times and free online databases."""
import asyncio
import difflib
import os
import re
import statistics
import time

import aiohttp

from library import normal

TMDB = os.environ.get("TMDB_URL", "https://api.themoviedb.org/3")
TVMAZE = os.environ.get("TVMAZE_URL", "https://api.tvmaze.com")
WIKIDATA = os.environ.get("WIKIDATA_URL", "https://www.wikidata.org/w/api.php")
AGENT = {"User-Agent": "JFRip/1.0 (https://github.com/Farmergamer34yt/JFRip)"}
NOISE = re.compile(r"\b(ws|fs|widescreen|fullscreen|full screen|wide screen|16x9|4x3|ntsc|pal|r[1-6]|se|ce|dvd|dvd ?video|video|special edition|collectors edition|"
                   r"unrated|theatrical|anniversary|edition|bonus|features?|feature film|region ?\d|us|uk|usa|na|eng|english|dts|disney)\b", re.I)
GENERIC = {"", "dvd", "dvd video", "dvdvideo", "video", "untitled", "disc", "disc 1", "new", "movie", "cdrom", "video ts", "dvd rom", "logical volume id", "default"}


def parse_label(label):
    text = re.sub(r"[_.\-]+", " ", label or "").strip()
    text = re.sub(r"(?<=[a-z])(?=[A-Z][a-z])", " ", text)
    season = disc = None
    for pattern in (r"\b(?:season|series|ssn|sea)\s*(\d{1,2})(?=\D|$)", r"\bs(\d{1,2})(?=\b|d\d|e\d)", r"\b(\d{1,2})(?:st|nd|rd|th) season\b"):
        m = re.search(pattern, text, re.I)
        if m:
            season = int(m[1])
            text = f"{text[:m.start()]} \x00 {text[m.end():]}"
            break
    m = re.search(r"\b(?:disc|disk|dvd|vol|volume|part|d)\s*(\d{1,2})\b", text, re.I)
    if m:
        disc = int(m[1])
        text = f"{text[:m.start()]} \x00 {text[m.end():]}"
    title = text.split("\x00")[0].strip() or text.replace("\x00", " ")
    title = re.sub(r"\s+", " ", NOISE.sub(" ", title)).strip() or re.sub(r"\s+", " ", title).strip()
    year = None
    m = re.search(r"\s((?:19|20)\d{2})$", title)
    if m and int(m[1]) <= time.localtime().tm_year + 1:
        year, title = int(m[1]), title[:m.start()]
    if normal(title) in GENERIC:
        title = ""
    return {"title": title.title(), "season": season, "disc": disc, "year": year}


def classify(titles, label, min_minutes):
    """Decides between a movie and TV episodes, and drops duplicates and 'play all' titles."""
    seen, usable = set(), []
    for t in titles:
        if t["minutes"] < min_minutes or t["key"] in seen:
            continue
        seen.add(t["key"])
        usable.append(t)
    if not usable:
        return {"kind": None, "titles": [], "note": f"No title on this disc is longer than {min_minutes} minutes."}
    longest = max(usable, key=lambda t: (t["minutes"], t["chapters"]))
    features = [t for t in usable if t["minutes"] >= 65 and t["minutes"] >= longest["minutes"] * 0.93]
    if len(features) > 12:
        return {"kind": "movie", "titles": [longest], "unsure": True, "note": "This disc has many near-identical titles, so check that the right one was copied."}
    episodes = [t for t in usable if 15 <= t["minutes"] <= 130]
    for t in sorted(usable, key=lambda t: -t["minutes"]):
        rest = [x for x in episodes if x is not t and x["minutes"] < t["minutes"]]
        if len(rest) >= 2 and abs(sum(x["minutes"] for x in rest) - t["minutes"]) <= max(1.5, t["minutes"] * 0.03):
            episodes = rest
            break
    if len(episodes) >= 2:
        middle = statistics.median_low([t["minutes"] for t in episodes])
        group = [t for t in episodes if middle * 0.7 <= t["minutes"] <= middle * 1.4 or middle * 1.75 <= t["minutes"] <= middle * 2.25]
        outside = [t for t in usable if t not in group and t["minutes"] > middle * 2.25 and t["minutes"] < sum(x["minutes"] for x in group) * 0.9]
        if label["season"] or (len(group) >= 3 and middle <= 75 and not outside):
            for t in group:
                t["span"] = 2 if t["minutes"] >= middle * 1.75 else 1
            return {"kind": "tv", "titles": sorted(group, key=lambda t: t["ix"])}
    if label["season"]:
        return {"kind": "tv", "titles": [longest | {"span": 1}]}
    if len(features) >= 2:
        return {"kind": "movie", "titles": [longest], "unsure": True, "note": "This disc has more than one full-length title. The longest was copied."}
    return {"kind": "movie", "titles": [longest], "unsure": longest["minutes"] < 60}


def similar(a, b):
    a, b = normal(a), normal(b)
    if not a or not b:
        return 0.0
    if a.replace(" ", "") == b.replace(" ", ""):
        return 1.0
    return difflib.SequenceMatcher(None, a, b).ratio()


def runtime_fits(minutes, listed):
    """PAL discs play 4% fast, so allow for that."""
    return bool(listed) and any(abs(minutes * k - listed) <= 3.5 for k in (1, 25 / 24))


class Finder:
    def __init__(self, settings):
        self.settings = settings
        self.session = None

    async def get(self, url, params=None, headers=None):
        if not self.session:
            self.session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15), headers=AGENT)
        for attempt in range(3):
            async with self.session.get(url, params=params, headers=headers) as r:
                if r.status == 429 and attempt < 2:
                    await asyncio.sleep(float(r.headers.get("Retry-After", 2)))
                    continue
                if r.status == 404:
                    return None
                if r.status == 401:
                    raise RuntimeError("TMDB did not accept the API key.")
                r.raise_for_status()
                return await r.json()

    async def tmdb(self, path, **params):
        key = self.settings["tmdb_key"]
        if len(key) > 40:
            return await self.get(f"{TMDB}{path}", params, {"Authorization": f"Bearer {key}"})
        return await self.get(f"{TMDB}{path}", {**params, "api_key": key})

    async def search(self, kind, title, year=None):
        if not title:
            return []
        if self.settings["tmdb_key"]:
            return await self._tmdb(kind, title, year)
        return await (self._wikidata(title) if kind == "movie" else self._tvmaze(title))

    async def _tmdb(self, kind, title, year):
        path = "movie" if kind == "movie" else "tv"
        data = await self.tmdb(f"/search/{path}", query=title) or {}
        rows = data.get("results", [])[:8]
        details = await asyncio.gather(*(self.tmdb(f"/{path}/{r['id']}", append_to_response="external_ids") for r in rows))
        out = []
        for d in details:
            if not d:
                continue
            date = d.get("release_date") or d.get("first_air_date") or ""
            ids = d.get("external_ids") or {}
            out.append({"source": "tmdb", "id": d["id"], "title": d.get("title") or d.get("name"), "year": int(date[:4]) if date[:4].isdigit() else None,
                        "runtime": d.get("runtime") or 0, "genres": [g["name"] for g in d.get("genres", [])], "tmdb": str(d["id"]),
                        "imdb": d.get("imdb_id") or ids.get("imdb_id"), "tvdb": str(ids["tvdb_id"]) if ids.get("tvdb_id") else None,
                        "seasons": [s["season_number"] for s in d.get("seasons", [])], "overview": (d.get("overview") or "")[:220]})
        return out

    async def _tvmaze(self, title):
        rows = await self.get(f"{TVMAZE}/search/shows", {"q": title}) or []
        out = []
        for r in rows[:8]:
            s = r["show"]
            ids = s.get("externals") or {}
            premiered = s.get("premiered") or ""
            out.append({"source": "tvmaze", "id": s["id"], "title": s["name"], "year": int(premiered[:4]) if premiered else None, "runtime": s.get("averageRuntime") or 0,
                        "genres": s.get("genres") or ([s["type"]] if s.get("type") else []), "tmdb": None, "imdb": ids.get("imdb"),
                        "tvdb": str(ids["thetvdb"]) if ids.get("thetvdb") else None, "overview": re.sub(r"<[^>]+>", "", s.get("summary") or "")[:220]})
        return out

    async def _wikidata(self, title):
        found = await self.get(WIKIDATA, {"action": "query", "list": "search", "srsearch": f"{title} haswbstatement:P31=Q11424|P31=Q202866|P31=Q24862|P31=Q506240", "srlimit": "10", "format": "json"}) or {}
        ids = [r["title"] for r in found.get("query", {}).get("search", [])]
        if not ids:
            return []
        data = await self.get(WIKIDATA, {"action": "wbgetentities", "ids": "|".join(ids), "props": "claims|labels|descriptions", "languages": "en", "format": "json"}) or {}
        out = []
        for q in ids:
            e = data.get("entities", {}).get(q, {})
            name = e.get("labels", {}).get("en", {}).get("value")
            values = lambda p: [c["mainsnak"]["datavalue"]["value"] for c in e.get("claims", {}).get(p, []) if c["mainsnak"].get("datavalue")]
            years = [int(v["time"][1:5]) for v in values("P577")]
            times = [float(v["amount"]) for v in values("P2047") if v.get("unit", "").endswith("Q7727")]
            if name:
                out.append({"source": "wikidata", "id": q, "title": name, "year": min(years) if years else None, "runtime": times[0] if times else 0, "runtimes": times,
                            "genres": [], "tmdb": next(iter(values("P4947")), None), "imdb": next(iter(values("P345")), None), "tvdb": None,
                            "overview": e.get("descriptions", {}).get("en", {}).get("value", "")})
        return out

    async def episodes(self, match, season):
        """Episode names and lengths, or an empty list if they are not known."""
        try:
            if match["source"] == "tmdb":
                data = await self.tmdb(f"/tv/{match['id']}/season/{season}") or {}
                return [{"number": e["episode_number"], "name": e["name"], "runtime": e.get("runtime") or 0} for e in data.get("episodes", [])]
            if match["source"] == "tvmaze":
                data = await self.get(f"{TVMAZE}/shows/{match['id']}/episodes") or []
                return [{"number": e["number"], "name": e["name"], "runtime": e.get("runtime") or 0} for e in data if e["season"] == season and e.get("number")]
        except (aiohttp.ClientError, asyncio.TimeoutError, RuntimeError):
            pass
        return []

    async def identify(self, kind, label, minutes):
        """Returns (sure match or None, candidates). It is only sure when the name and the running time agree."""
        found = await self.search(kind, label["title"], label["year"])
        ranked = []
        for position, m in enumerate(found):
            name = similar(label["title"], m["title"])
            times = m.get("runtimes") or [m["runtime"]]
            fits = kind == "movie" and any(runtime_fits(minutes, t) for t in times)
            m["score"] = round(name + (0.35 if fits else 0) + (0.3 if label["year"] and label["year"] == m["year"] else 0) - position * 0.01, 3)
            m["sure"] = name >= 0.93 and (fits if kind == "movie" else True)
            ranked.append(m)
        ranked.sort(key=lambda m: -m["score"])
        sure = [m for m in ranked if m["sure"]]
        if len(sure) > 1 and kind == "movie":
            sure = sure[:1] if sure[0]["score"] - sure[1]["score"] >= 0.1 else []
        elif len(sure) > 1:
            top = [m for m in sure if similar(label["title"], m["title"]) == similar(label["title"], sure[0]["title"])]
            if label["season"] and self.settings["tmdb_key"]:
                top = [m for m in top if label["season"] in m.get("seasons", [])]
            sure = top if len(top) == 1 else []
        return (sure[0] if sure else None), ranked[:6]

    async def close(self):
        if self.session:
            await self.session.close()
