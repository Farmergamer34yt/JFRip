"""Reads a media folder, works out how it is organised, and names new files the same way."""
import os
import re
import unicodedata
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path

VIDEO = {".mkv", ".mp4", ".m4v", ".avi", ".mov", ".ts", ".m2ts", ".mpg", ".mpeg", ".wmv", ".webm", ".iso", ".vob"}
EXTRAS = {"extras", "featurettes", "trailers", "trailer", "behind the scenes", "deleted scenes", "interviews", "scenes", "shorts",
          "samples", "sample", "clips", "other", "theme-music", "backdrops", "subs", "subtitles"}
SEASON = re.compile(r"^(season|series|staffel|saison|temporada|s)([ ._-]*)(\d{1,4})$", re.I)
CODE = re.compile(r"(?<![a-z0-9])(?:(s)(\d{1,4})([ ._-]?)(e)(\d{1,3})((?:[ ._-]?-?e\d{1,3})*)|(\d{1,2})(x)(\d{2,3}))(?!\d)", re.I)
YEAR = r"(?:18|19|20)\d{2}"
ID_TAG = re.compile(r"\s*[\[{(](tmdbid|tmdb|imdbid|imdb|tvdbid|tvdb)([-=])([a-z0-9]+)[\]})]", re.I)
JUNK = re.compile(r"[ ._\-\[(]*\b(?:2160p|1080p|1080i|720p|576p|480p|4k|uhd|bluray|blu-ray|bdrip|brrip|dvdrip|dvd|web-?dl|webrip|hdtv|remux|x26[45]|h\.?26[45]|hevc|xvid|proper|repack|extended|unrated)\b.*$", re.I)
MOVIE_STYLES = [
    ("{title} ({year})", re.compile(rf"^(?P<t>.+?)[ ._]*\((?P<y>{YEAR})\)$")),
    ("{title} [{year}]", re.compile(rf"^(?P<t>.+?)[ ._]*\[(?P<y>{YEAR})\]$")),
    ("({year}) {title}", re.compile(rf"^\((?P<y>{YEAR})\)[ ._-]*(?P<t>.+)$")),
    ("{year} - {title}", re.compile(rf"^(?P<y>{YEAR}) - (?P<t>.+)$")),
    ("{title} - {year}", re.compile(rf"^(?P<t>.+?) - (?P<y>{YEAR})$")),
    ("{title} {year}", re.compile(rf"^(?P<t>.+?)[ ._](?P<y>{YEAR})$")),
]


def normal(text):
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().lower().replace("&", " and ")
    text = re.sub(r"^(.*), (the|a|an)$", r"\2 \1", text.strip())
    text = re.sub(r"['’`]", "", text)
    text = re.sub(r"[^a-z0-9]+", " ", text).strip()
    return re.sub(r"^(the|a|an) ", "", text)


def safe(text):
    text = re.sub(r"\s*:\s+", " - ", text.strip()).replace(":", "-")
    text = re.sub(r'[<>"/\\|?*\x00-\x1f]', "", text)
    text = re.sub(r"\s+", " ", text).strip(" .")
    while len(text.encode()) > 180:
        text = text[:-1].rstrip()
    return text or "Untitled"


def split_name(name):
    """Returns (title, year, style, separator, id tag style) for a folder or file name."""
    tag = ID_TAG.search(name)
    bare = ID_TAG.sub("", name).strip()
    for candidate in (bare, JUNK.sub("", bare)):
        for style, pattern in MOVIE_STYLES:
            m = pattern.match(candidate)
            if m and re.search(r"[^\W\d_]|\d", m["t"]):
                return tidy(m["t"]), int(m["y"]), style, separator(m["t"]), tag_style(tag)
    bare = JUNK.sub("", bare) or bare
    return tidy(bare), None, "{title}", separator(bare), tag_style(tag)


def tag_style(tag):
    return (tag.group(0).lstrip()[0], tag.group(1).lower(), tag.group(2), tag.group(0)[-1]) if tag else None


def separator(text):
    if " " in text:
        return " "
    return "." if "." in text.strip(".") else "_" if "_" in text else ""


def tidy(text):
    if " " not in text:
        text = re.sub(r"[._]+", " ", text)
    return text.strip(" -._")


def swap_article(title, trailing):
    if trailing:
        m = re.match(r"^(The|A|An) (.+)$", title)
        return f"{m[2]}, {m[1]}" if m else title
    return title


@dataclass
class Item:
    path: Path
    title: str
    year: int | None
    episodes: dict = field(default_factory=lambda: defaultdict(set))
    season_dirs: dict = field(default_factory=dict)


@dataclass
class Library:
    kind: str
    path: Path
    items: dict = field(default_factory=dict)
    folder: Counter = field(default_factory=Counter)
    file: Counter = field(default_factory=Counter)
    season: Counter = field(default_factory=Counter)
    episode: Counter = field(default_factory=Counter)
    articles: Counter = field(default_factory=Counter)
    seps: Counter = field(default_factory=Counter)
    tags: Counter = field(default_factory=Counter)
    letters: int = 0

    @property
    def count(self):
        return len(self.items)

    @property
    def score(self):
        return sum(2 if i.year else 1 for i in self.items.values()) + (3 if re.search(r"movie|film|tv|show|series|cinema", self.path.name, re.I) else 0)


def episode_style(stem):
    m = CODE.search(stem)
    if not m:
        return None
    before, after = stem[:m.start()], JUNK.sub("", stem[m.end():])
    name = re.sub(r"[ ._\-]+$", "", before)
    title = re.sub(r"^[ ._\-]+", "", after)
    if m.group(1):
        code = f"{m[1]}{{s:0{len(m[2])}}}{m[3]}{m[4]}{{e:0{len(m[5])}}}"
        season, first = int(m[2]), int(m[5])
        numbers = {first, *(int(n) for n in re.findall(r"e(\d+)", m[6], re.I))}
        if numbers:
            numbers = set(range(min(numbers), max(numbers) + 1))
    else:
        code = f"{{s:0{len(m[7])}}}{m[8]}{{e:0{len(m[9])}}}"
        season, numbers = int(m[7]), {int(m[9])}
    sep1 = before[len(name):] if name else ""
    sep2 = after[:len(after) - len(title)] if title else ""
    return (bool(name), bool(re.search(rf"\({YEAR}\)", name)), sep1, code, sep2 if title and re.search(r"\w", title) else None), season, numbers


def scan(root, limit=400_000):
    """Walks the media folder once, names only, and groups what it finds into libraries."""
    libraries, empty, seen = {}, [], 0

    def lib(kind, path):
        return libraries.setdefault((kind, path), Library(kind, path))

    root = Path(root)
    for current, dirs, files in os.walk(root, followlinks=False):
        dirs[:] = sorted(d for d in dirs if not d.startswith((".", "@", "$")) and d.lower() not in EXTRAS)
        here = Path(current)
        files.sort()
        seen += len(files)
        if seen > limit:
            break
        depth = len(here.relative_to(root).parts)
        videos = [f for f in files if Path(f).suffix.lower() in VIDEO and not f.startswith(".") and not re.search(r"[-. ](trailer|sample)$", Path(f).stem, re.I)]
        if not videos:
            if 0 < depth <= 3 and not files:
                empty.append(here)
            continue
        season_dir = SEASON.match(here.name) or here.name.lower() == "specials"
        episodes = [(f, episode_style(Path(f).stem)) for f in videos]
        if any(e for _, e in episodes) or season_dir:
            show = here.parent if season_dir else here
            if show == root or show.parent == here:
                continue
            base, letters = strip_letter(show.parent)
            library = lib("tv", base)
            title, year, style, sep, tag = split_name(show.name)
            if show not in library.items:
                library.items[show] = Item(show, title, year)
                note(library, style, title, sep, tag, letters)
            item = library.items[show]
            if season_dir and here.name.lower() != "specials":
                m = SEASON.match(here.name)
                item.season_dirs[int(m[3])] = here
                library.season[f"{m[1]}{m[2]}{{s:0{len(m[3])}}}"] += 1
            for _, e in episodes:
                if e:
                    item.episodes[e[1]] |= e[2]
                    library.episode[e[0]] += 1
                    if not season_dir:
                        library.season[""] += 1
            continue
        for f in videos:
            stem = Path(f).stem
            own = split_name(stem)
            parent = split_name(here.name)
            in_folder = here != root and (len(videos) <= 3 or normal(own[0]).startswith(normal(parent[0]) or "\0")) and (
                parent[1] or normal(own[0]).startswith(normal(parent[0]) or "\0"))
            if in_folder:
                base, letters = strip_letter(here.parent)
                library = lib("movie", base)
                if here not in library.items:
                    library.items[here] = Item(here, parent[0], parent[1])
                    note(library, parent[2], parent[0], parent[3], parent[4], letters)
                    bare = lambda n: ID_TAG.sub("", n).strip().lower()
                    same = bare(stem) == bare(here.name) or JUNK.sub("", bare(stem)) == bare(here.name)
                    library.file[("same", None) if same else (own[2], own[3])] += 1
            elif here != root:
                base, letters = strip_letter(here)
                library = lib("movie", base)
                library.items[here / f] = Item(here / f, own[0], own[1])
                library.articles[bool(re.search(r", (The|A|An)$", own[0]))] += bool(re.match(r"^(The|A|An) |.*, (The|A|An)$", own[0]))

    merge_nested(libraries)
    known = {l.path for l in libraries.values()}
    for path in empty:
        kind = "tv" if re.fullmatch(r"(tv|tv[ _-]?shows?|shows?|series|television)", path.name, re.I) else "movie" if re.fullmatch(r"(movies?|films?|cinema|dvds?)", path.name, re.I) else None
        if kind and path not in known and not any(p in known for p in path.parents):
            lib(kind, path)
    return sorted(libraries.values(), key=lambda l: -l.score)


def note(library, style, title, sep, tag, letters):
    library.folder[style] += 1
    if re.match(r"^(The|A|An) ", title) or re.search(r", (The|A|An)$", title):
        library.articles[bool(re.search(r", (The|A|An)$", title))] += 1
    if sep:
        library.seps[sep] += 1
    library.tags[tag] += 1
    library.letters += 1 if letters else -1


def strip_letter(path):
    return (path.parent, True) if re.fullmatch(r"[A-Za-z#]|0-9|\d-\d", path.name) and path.name else (path, False)


def merge_nested(libraries):
    """'Movies/Star Wars Collection/...' belongs to Movies. It is not a library of its own."""
    for key in sorted(libraries, key=lambda k: -len(k[1].parts)):
        kind, path = key
        if key not in libraries:
            continue
        for parent in path.parents:
            outer = libraries.get((kind, parent))
            if outer and outer.count >= libraries[key].count:
                inner = libraries.pop(key)
                outer.items.update(inner.items)
                for name in ("folder", "file", "season", "episode", "articles", "seps", "tags"):
                    getattr(outer, name).update(getattr(inner, name))
                break


def top(counter, default):
    """The most common value. A tie goes to the default, then to the fuller style, never to chance."""
    if not counter:
        return default
    return max(counter, key=lambda k: (counter[k], k == default, sum(x is not None for x in k) if isinstance(k, tuple) else 0, str(k)))


class Style:
    """The naming habits of one library, falling back to every library of that kind, then to Jellyfin's own layout."""

    def __init__(self, library, everything):
        peers = [l for l in everything if l.kind == library.kind]

        def vote(name, default):
            own = getattr(library, name)
            if sum(own.values()) >= 2:
                return top(own, default)
            merged = Counter()
            for p in peers:
                merged.update(getattr(p, name))
            return top(merged, default)

        self.kind = library.kind
        self.folder = vote("folder", "{title} ({year})")
        self.file = vote("file", ("same", None))
        self.season = vote("season", "Season {s:02}")
        self.episode = vote("episode", (True, False, " - ", "S{s:02}E{e:02}", " - "))
        self.trailing_article = vote("articles", False)
        self.sep = vote("seps", " ")
        self.tag = vote("tags", None)
        self.letters = library.letters > 0

    def name(self, style, match, sep=None, tag=True):
        title = swap_article(safe(match["title"]), self.trailing_article)
        year = match.get("year")
        text = style.format(title=title, year=year) if year else title
        sep = sep or self.sep
        if sep != " ":
            text = re.sub(r"[ ,]+", sep, text)
        if tag and self.tag:
            kind, value = self.tag[1], None
            if kind.startswith("tmdb"):
                value = match.get("tmdb")
            elif kind.startswith("imdb"):
                value = match.get("imdb")
            elif kind.startswith("tvdb"):
                value = match.get("tvdb")
            if value:
                text += f" {self.tag[0]}{kind}{self.tag[2]}{value}{self.tag[3]}"
        return text

    def title_folder(self, match):
        name = self.name(self.folder, match)
        if not self.letters:
            return Path(name)
        first = normal(match["title"])[:1].upper()
        return Path(first if first.isalpha() else "#") / name

    def movie_file(self, match):
        folder = self.name(self.folder, match)
        return folder if self.file[0] == "same" else self.name(self.file[0], match, self.file[1], tag=False)

    def episode_file(self, match, season, first, last, title):
        has_name, has_year, sep1, code, sep2 = self.episode
        text = code.format(s=season, e=first)
        if last > first:
            text += f"-E{last:02}"
        if has_name:
            show = swap_article(safe(match["title"]), self.trailing_article)
            if has_year and match.get("year"):
                show += f" ({match['year']})"
            if sep1 in (".", "_"):
                show = re.sub(r"[ ,]+", sep1, show)
            text = f"{show}{sep1 or ' - '}{text}"
        if title and (sep2 or not has_name):
            name = safe(title)
            text += (sep2 or " - ") + (re.sub(r"[ ,]+", sep2, name) if sep2 in (".", "_") else name)
        return text

    def example(self):
        match = {"title": "The Example", "year": 1999, "tmdb": "123", "imdb": "tt0000123", "tvdb": "123"}
        if self.kind == "movie":
            return str(self.title_folder(match) / f"{self.movie_file(match)}.mkv")
        season = self.season.format(s=1) if self.season else ""
        return str(self.title_folder(match) / season / f"{self.episode_file(match, 1, 2, 2, 'Pilot')}.mkv")


GENRE_WORDS = {"kids": {"family", "animation", "children", "kids"}, "family": {"family", "children", "kids"}, "children": {"family", "children", "kids"},
               "cartoon": {"animation"}, "animat": {"animation"}, "anime": {"anime"}, "document": {"documentary"}, "horror": {"horror"}}


class Collection:
    def __init__(self, root):
        self.root = Path(root)
        self.libraries = scan(root)

    def of(self, kind):
        return [l for l in self.libraries if l.kind == kind]

    def style(self, library):
        return Style(library, self.libraries)

    def find(self, kind, match):
        """Finds something already in the library, so a new season joins its show."""
        want, year = normal(match["title"]), match.get("year")
        found = [(l, i) for l in self.of(kind) for i in l.items.values() if normal(i.title) == want]
        exact = [x for x in found if x[1].year and year and abs(x[1].year - year) <= (1 if kind == "movie" else 0)]
        loose = [x for x in found if not x[1].year or not year]
        return (exact or loose or [None])[0]

    def choose(self, kind, match, preferred=None, routes=()):
        """Picks a library: the fixed choice, then past corrections, then folder names, then the biggest."""
        options = self.of(kind)
        if preferred:
            path = Path(preferred)
            return next((l for l in options if l.path == path), None) or Library(kind, path)
        genres = {g.lower() for g in match.get("genres", [])}
        votes = Counter()
        for r in routes:
            if r["kind"] == kind and genres & set(r["genres"]):
                votes[r["library"]] += len(genres & set(r["genres"])) / len(genres | set(r["genres"]))
        for path, weight in votes.most_common(1):
            hit = next((l for l in options if str(l.path) == path), None)
            if hit and weight >= 0.5:
                return hit
        special = lambda l: next((v for k, v in GENRE_WORDS.items() if k in l.path.name.lower()), None)
        for l in options:
            if special(l) and special(l) & genres:
                return l
        plain = [l for l in options if not special(l)]
        return (plain or options or [Library(kind, self.root / ("Movies" if kind == "movie" else "TV Shows"))])[0]
