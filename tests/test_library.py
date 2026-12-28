import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
import os
import random

import pytest

import library
from library import Collection, normal, safe


@pytest.fixture(autouse=True, params=["forwards", "backwards", 1, 2, 3])
def listing_order(request, monkeypatch):
    """Disks list files in different orders. The result must not depend on it."""
    walk = os.walk

    def shuffled(*args, **kwargs):
        for here, dirs, files in walk(*args, **kwargs):
            for names in (dirs, files):
                names.sort(reverse=request.param == "backwards")
                if isinstance(request.param, int):
                    random.Random(request.param).shuffle(names)
            yield here, dirs, files

    monkeypatch.setattr(library.os, "walk", shuffled)

MATRIX = {"title": "The Matrix", "year": 1999, "tmdb": "603", "imdb": "tt0133093", "genres": ["Action"]}
OFFICE = {"title": "The Office", "year": 2005, "tmdb": "2316", "tvdb": "73244", "genres": ["Comedy"]}


def tree(root, *files):
    for f in files:
        p = root / f
        p.parent.mkdir(parents=True, exist_ok=True)
        p.touch()
    return Collection(root)


def movie(c, m=MATRIX):
    lib = c.choose("movie", m)
    s = c.style(lib)
    return str((lib.path / s.title_folder(m) / f"{s.movie_file(m)}.mkv").relative_to(c.root))


def episode(c, m=OFFICE, season=2, first=1, last=1, title="The Dundies"):
    hit = c.find("tv", m)
    lib = hit[0] if hit else c.choose("tv", m)
    s = c.style(lib)
    show = hit[1].path if hit else lib.path / s.title_folder(m)
    return str((show / (s.season.format(s=season) if s.season else "") / f"{s.episode_file(m, season, first, last, title)}.mkv").relative_to(c.root))


def test_empty_library_uses_jellyfin_layout(tmp_path):
    c = tree(tmp_path)
    assert movie(c) == "Movies/The Matrix (1999)/The Matrix (1999).mkv"
    assert episode(c) == "TV Shows/The Office (2005)/Season 02/The Office - S02E01 - The Dundies.mkv"


def test_empty_named_folders_are_used(tmp_path):
    (tmp_path / "Media/Films").mkdir(parents=True)
    (tmp_path / "Media/Series").mkdir()
    c = Collection(tmp_path)
    assert movie(c).startswith("Media/Films/")
    assert episode(c).startswith("Media/Series/")


def test_standard(tmp_path):
    c = tree(tmp_path, "Movies/Alien (1979)/Alien (1979).mkv", "Movies/Heat (1995)/Heat (1995) - 1080p.mkv", "Movies/Heat (1995)/extras/making.mkv",
             "TV/Lost (2004)/Season 1/Lost - S01E01 - Pilot.mkv", "TV/Lost (2004)/Season 1/Lost - S01E02.mkv", "TV/Lost (2004)/Season 1/Lost - S01E03 - Tabula Rasa.mkv")
    assert movie(c) == "Movies/The Matrix (1999)/The Matrix (1999).mkv"
    assert episode(c) == "TV/The Office (2005)/Season 2/The Office - S02E01 - The Dundies.mkv"


def test_dots_ids_letters_and_trailing_article(tmp_path):
    c = tree(tmp_path / "a", "films/Alien.(1979)/Alien.1979.1080p.BluRay.x264.mkv", "films/Blade.Runner.(1982)/Blade.Runner.1982.DVDRip.mkv")
    assert movie(c) == "films/The.Matrix.(1999)/The.Matrix.1999.mkv"
    c = tree(tmp_path / "b", "Movies/Alien (1979) [tmdbid-348]/Alien (1979) [tmdbid-348].mkv", "Movies/Heat (1995) [tmdbid-949]/Heat (1995) [tmdbid-949].mp4")
    assert movie(c) == "Movies/The Matrix (1999) [tmdbid-603]/The Matrix (1999) [tmdbid-603].mkv"
    c = tree(tmp_path / "c", "Movies/A/Alien (1979)/Alien (1979).mkv", "Movies/G/Godfather, The (1972)/Godfather, The (1972).mkv", "Movies/T/Thing, The (1982)/Thing, The (1982).mkv")
    assert movie(c) == "Movies/M/Matrix, The (1999)/Matrix, The (1999).mkv"


def test_episode_styles(tmp_path):
    c = tree(tmp_path / "a", "TV/Lost/S01/Lost.S01E01.Pilot.720p.HDTV.mkv", "TV/Lost/S01/Lost.S01E02.Walkabout.mkv", "TV/Fringe/S02/Fringe.S02E05.Dream.Logic.mkv")
    assert episode(c) == "TV/The Office/S02/The.Office.S02E01.The.Dundies.mkv"
    c = tree(tmp_path / "b", "TV/Lost/Season 1/1x01 - Pilot.mkv", "TV/Lost/Season 1/1x02 - Walkabout.mkv")
    assert episode(c) == "TV/The Office/Season 2/2x01 - The Dundies.mkv"
    c = tree(tmp_path / "c", "TV/Lost/s01e01.mkv", "TV/Lost/s01e02.mkv")
    assert episode(c) == "TV/The Office/s02e01 - The Dundies.mkv"
    c = tree(tmp_path / "d", "TV/Lost (2004)/Season 01/Lost (2004) - S01E01-E02 - Pilot.mkv", "TV/Lost (2004)/Season 01/Lost (2004) - S01E03.mkv")
    assert episode(c, first=3, last=4) == "TV/The Office (2005)/Season 02/The Office (2005) - S02E03-E04 - The Dundies.mkv"
    assert c.of("tv")[0].items[tmp_path / "d/TV/Lost (2004)"].episodes[1] == {1, 2, 3}


def test_joins_existing_show(tmp_path):
    c = tree(tmp_path, "TV/Office, The/Season 1/Office - S01E01 - Pilot.mkv", "TV/Lost (2004)/Season 01/Lost - S01E01 - Pilot.mkv", "TV/Fringe (2008)/Season 01/Fringe - S01E01 - Pilot.mkv")
    assert episode(c).startswith("TV/Office, The/")


def test_collections_and_flat_movies(tmp_path):
    c = tree(tmp_path / "a", "Movies/Alien (1979)/Alien (1979).mkv", "Movies/Heat (1995)/Heat (1995).mkv", "Movies/Star Wars Collection/Star Wars (1977)/Star Wars (1977).mkv")
    assert [str(l.path.relative_to(c.root)) for l in c.libraries] == ["Movies"] and c.libraries[0].count == 3
    c = tree(tmp_path / "b", "Movies/Alien (1979).mkv", "Movies/Heat (1995).mkv", "Movies/Jaws (1975).mkv", "Movies/Up (2009).mkv")
    assert movie(c) == "Movies/The Matrix (1999)/The Matrix (1999).mkv"


def test_picks_library_by_genre_and_correction(tmp_path):
    c = tree(tmp_path, *(f"Movies/M{i} (199{i})/M{i} (199{i}).mkv" for i in range(5)), "Kids Movies/Shrek (2001)/Shrek (2001).mkv", "Classics/Jaws (1975)/Jaws (1975).mkv")
    up = {"title": "Up", "year": 2009, "genres": ["Animation", "Family"]}
    assert movie(c, up).startswith("Kids Movies/")
    assert movie(c).startswith("Movies/")
    west = {"title": "High Noon", "year": 1952, "genres": ["Western"]}
    assert c.choose("movie", west).path.name == "Movies"
    assert c.choose("movie", west, routes=[{"kind": "movie", "genres": ["western"], "library": str(tmp_path / "Classics")}]).path.name == "Classics"


def test_find_and_names(tmp_path):
    c = tree(tmp_path, "Movies/The Thing (1982)/The Thing (1982).mkv", "Movies/Heat (1995)/Heat (1995).mkv")
    assert c.find("movie", {"title": "The Thing", "year": 1982})
    assert not c.find("movie", {"title": "The Thing", "year": 2011})
    assert safe("Mission: Impossible") == "Mission - Impossible" and safe("AC/DC: ../../etc") == "ACDC - ....etc" and safe("..") == "Untitled"
    assert normal("Amélie & Co.") == normal("Amelie and Co")


def test_ignores_music_and_hidden(tmp_path):
    c = tree(tmp_path, "Music/Artist/Album/01.flac", ".jfrip/x/Alien (1979).mkv", "Movies/Heat (1995)/Heat (1995).mkv")
    assert [l.path.name for l in c.libraries] == ["Movies"]
