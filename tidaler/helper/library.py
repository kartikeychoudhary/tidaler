"""The signed-in account's playlists, and the tracks of a playlist, album or the account's favorite tracks.

Only public metadata leaves: ids, names, counts and each track's public record (as ISRC lookups give it).
"""

from collections.abc import Callable
from typing import Any

from tidalapi.media import Track
from tidalapi.session import Session

from tidaler.helper.isrc import normalize_isrc
from tidaler.helper.isrc_batch import quality_rank

PAGE = 100
# A playlist or favorites list longer than this is cut (the caller is told).
MAX_TRACKS = 10_000
FAVORITES = "favorites"
KINDS = ("playlist", "album", FAVORITES)


def _pages(fetch: Callable[[int, int], list[Any]], page: int = PAGE, cap: int = MAX_TRACKS) -> tuple[list[Any], bool]:
    """Read `fetch(limit, offset)` page by page; (items, cut short at `cap`)."""
    out: list[Any] = []
    while len(out) < cap:
        got: list[Any] = list(fetch(page, len(out)) or [])
        out.extend(got)
        if len(got) < page:
            return out, False
    return out[:cap], True


def account_playlists(session: Session) -> list[dict[str, Any]]:
    """The account's own and favorited playlists, "My Tracks" (its favorite tracks) first.

    Args:
        session (Session): A signed-in session.

    Returns:
        list[dict[str, Any]]: `{id, kind, name, tracks, own, creator, url}` each.
    """
    user = session.user
    me = str(getattr(user, "id", "") or "")
    favorites = user.favorites
    out: list[dict[str, Any]] = [
        {
            "id": FAVORITES,
            "kind": FAVORITES,
            "name": "My Tracks",
            "tracks": int(favorites.get_tracks_count() or 0),
            "own": True,
            "creator": "",
            "url": "https://tidal.com/my-collection/tracks",
        }
    ]
    seen: set[str] = set()
    found, _ = _pages(lambda limit, offset: user.playlist_and_favorite_playlists(offset=offset, limit=limit), 50)
    for p in found:
        pid = str(getattr(p, "id", "") or "")
        if not pid or pid in seen:
            continue
        seen.add(pid)
        creator = getattr(p, "creator", None)
        creator_id = str(getattr(creator, "id", "") or "")
        out.append(
            {
                "id": pid,
                "kind": "playlist",
                "name": str(getattr(p, "name", "") or ""),
                "tracks": int(getattr(p, "num_tracks", 0) or 0),
                "own": bool(me) and creator_id == me,
                "creator": str(getattr(creator, "name", "") or ""),
                "url": f"https://tidal.com/browse/playlist/{pid}",
            }
        )
    return out


def track_item(track: Track) -> dict[str, Any]:
    """A track of a list: its public record, length and whether it can be streamed now.

    A track TIDAL lists without a valid ISRC still comes through (its `isrc` empty): it downloads by its id.
    """
    try:
        isrc = normalize_isrc(track.isrc or "")
    except ValueError:
        isrc = ""
    item: dict[str, Any] = {
        "id": track.id,
        "isrc": isrc,
        "title": track.name,
        "artists": [artist.name for artist in track.artists or []],
        "album": track.album.name if track.album else None,
        "url": f"https://tidal.com/browse/track/{track.id}",
        "quality_rank": quality_rank(track),
    }
    item["duration"] = int(getattr(track, "duration", 0) or 0)
    item["available"] = bool(getattr(track, "available", True))
    return item


def collection(session: Session, kind: str, item_id: str) -> dict[str, Any]:
    """The tracks of a playlist, an album or the account's favorite tracks (`kind` = favorites).

    Args:
        session (Session): A signed-in session.
        kind (str): `playlist`, `album` or `favorites`.
        item_id (str): The playlist's or album's id (ignored for favorites).

    Returns:
        dict[str, Any]: `{kind, id, name, artist, tracks, cut}`; videos in a playlist are left out.

    Raises:
        ValueError: An unknown kind.
    """
    if kind == FAVORITES:
        favorites = session.user.favorites
        found, cut = _pages(lambda limit, offset: favorites.tracks(limit=limit, offset=offset))
        name, artist = "My Tracks", ""
    elif kind == "playlist":
        playlist = session.playlist(item_id)
        found, cut = _pages(lambda limit, offset: playlist.tracks(limit=limit, offset=offset))
        name = str(playlist.name or "")
        artist = str(getattr(getattr(playlist, "creator", None), "name", "") or "")
    elif kind == "album":
        album = session.album(item_id)
        found, cut = _pages(lambda limit, offset: album.tracks(limit=limit, offset=offset))
        name = str(album.name or "")
        artist = str(getattr(getattr(album, "artist", None), "name", "") or "")
    else:
        message = f"Unknown list kind {kind}"
        raise ValueError(message)
    tracks = [track_item(t) for t in found if isinstance(t, Track)]
    return {"kind": kind, "id": item_id, "name": name, "artist": artist, "tracks": tracks, "cut": cut}
