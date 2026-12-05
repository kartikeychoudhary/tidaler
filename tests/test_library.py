"""The account's playlists and a list's tracks: paged reads, only public metadata, videos left out."""

from typing import Any
from unittest.mock import Mock

import pytest
from tidalapi.media import Track

from tidaler import integration_worker as worker
from tidaler.helper import library


def track(i: int) -> Track:
    t = Mock(spec=Track)
    t.id = i
    t.isrc = f"TCAFX21{i:05d}"
    t.name = f"Song {i}"
    t.artists = [Mock(**{"name": "Artist"})]
    t.album = Mock(**{"name": "Album"})
    t.media_metadata_tags = ["LOSSLESS"]
    t.audio_quality = "LOSSLESS"
    t.duration = 200
    t.available = True
    return t


def paged(items: list[Any]) -> Any:
    def fetch(limit: int = 50, offset: int = 0, **_: Any) -> list[Any]:
        return items[offset : offset + limit]

    return fetch


def test_playlists_own_and_favorited_with_my_tracks_first() -> None:
    session = Mock()
    session.user.id = 7
    session.user.favorites.get_tracks_count.return_value = 3
    mine = Mock(id="aaa", num_tracks=12, creator=Mock(id=7))
    mine.name = "Mine"
    mine.creator.name = "me"
    theirs = Mock(id="bbb", num_tracks=40, creator=Mock(id=9))
    theirs.name = "Theirs"
    session.user.playlist_and_favorite_playlists.side_effect = lambda offset=0, limit=50: [mine, theirs, mine][
        offset : offset + limit
    ]
    out = library.account_playlists(session)
    assert [p["id"] for p in out] == ["favorites", "aaa", "bbb"]
    assert out[0]["tracks"] == 3
    assert (out[1]["own"], out[2]["own"]) == (True, False)
    assert out[2]["url"] == "https://tidal.com/browse/playlist/bbb"


def test_a_playlist_is_read_page_by_page_without_videos() -> None:
    session = Mock()
    bad = track(251)
    bad.isrc = "NOT-AN-ISRC"
    items: list[Any] = [track(i) for i in range(1, 251)] + [bad, Mock(name="a video")]
    playlist = Mock(tracks=paged(items))
    playlist.name = "Long"
    playlist.creator.name = "me"
    session.playlist.return_value = playlist
    out = library.collection(session, "playlist", "abc")
    assert len(out["tracks"]) == 251 and not out["cut"]
    assert out["tracks"][-1]["isrc"] == "", "a track without a valid ISRC still comes through"
    first = out["tracks"][0]
    assert first["url"] == "https://tidal.com/browse/track/1" and first["duration"] == 200
    assert first["isrc"] == "TCAFX2100001" and first["available"] is True


def test_favorites_and_unknown_kinds() -> None:
    session = Mock()
    session.user.favorites.tracks = paged([track(1), track(2)])
    out = library.collection(session, "favorites", "")
    assert out["name"] == "My Tracks" and len(out["tracks"]) == 2
    with pytest.raises(ValueError):
        library.collection(session, "mix", "x")


def test_worker_validates_the_new_actions() -> None:
    w = worker.Worker.__new__(worker.Worker)
    w.role = "lookup"
    w.validate({"action": "playlists"})
    w.validate({"action": "inspect", "kind": "favorites"})
    w.validate({"action": "inspect", "kind": "playlist", "id": "abc"})
    for bad in [{"action": "inspect", "kind": "playlist"}, {"action": "inspect", "kind": "mix", "id": "x"}]:
        with pytest.raises(ValueError):
            w.validate(bad)
    w.role = "download"
    with pytest.raises(ValueError):
        w.validate({"action": "playlists"})
