#!/usr/bin/env python3
"""Move reviewed cross-release music tracks into new album folders safely.

The default mode is a read-only preflight. ``--apply`` is required before any
file, Jellyfin item, cover, manifest row, or journal is written. The input must
be an explicit approved-move JSON with a ``moves`` list; ``corrections`` and
other review batches are ignored by this tool.

Approved move shape::

    {
      "moves": [
        {
          "source_path": "/media/music/Old Album/Track [ID].opus",
          "destination_path": "/media/music/New Album/Track [ID].opus",
          "album": "New Album",
          "album_artist": "Primary Artist",
          "track_artists": ["Primary Artist", "Featured Artist"],
          "album_artists": ["Primary Artist"],
          "track": "10",
          "disc": "1",
          "source_url": "https://musicbrainz.org/release/<uuid>",
          "cover_art_url": "https://coverartarchive.org/release/<uuid>/front",
          "evidence": "Reviewed release identity and reason."
        }
      ]
    }

Only a new, unique destination album folder is accepted. Existing target
folders, ambiguous source/target state, manifest rows that are not an exact
single source-path match, non-zero user state, and visible playlist references
are holds. A cover is installed before the target audio is exposed. The
original audio is copied to private state first; the moved file keeps the
compressed-audio hash. The journal supports resuming after partial I/O and an
explicit, conservative rollback. No audio is ever deleted by rollback: the
retagged destination is moved to private storage and the verified original is
restored from its backup.
"""

import argparse
import copy
import errno
import json
import os
import re
import shutil
import stat
import subprocess
import tempfile
import time
import uuid
from datetime import datetime, timezone
from hashlib import sha256
from importlib import import_module
from pathlib import Path, PurePosixPath
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit

review = import_module("music-catalog-review")

CatalogError = review.CatalogError
AUDIO_SUFFIXES = review.AUDIO_SUFFIXES
MAX_EVIDENCE = review.MAX_EVIDENCE
MOVE_JOURNAL_NAME = "catalog-move-journal.json"
MOVE_JOURNAL_VERSION = 1
STAGING_PREFIX = ".catalog-move-"
ROLLBACK_DIR = "catalog-move-rollbacks"
COVER_NAME = "cover.jpg"
MANIFEST_NAME = "published.json"
MOVE_STATUSES = {
    "prepared", "backed_up", "target_created", "cover_installed", "tagged",
    "published", "source_removed", "manifest_updated", "verified",
    "refresh_pending", "failed", "rolled_back", "rollback_pending",
}


def source_tags(container):
    return review.source_tags(container)


def audio_hash(container):
    return review.audio_hash(container)


def rewrite_tags(source, output, options):
    return review.rewrite_tags(source, output, options)


class MoveError(CatalogError):
    """An approved move or its transaction state cannot be trusted."""


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _text(value, label, maximum=1_000):
    if not isinstance(value, str) or not value.strip():
        raise MoveError(f"{label} must be a non-empty string")
    if len(value) > maximum or "\x00" in value:
        raise MoveError(f"{label} is too long or contains a NUL")
    return value.strip()


def _uuid(value, label):
    try:
        parsed = uuid.UUID(str(value))
    except (ValueError, AttributeError, TypeError) as error:
        raise MoveError(f"{label} is not a UUID") from error
    return str(parsed)


def _source_release_id(value):
    value = review.validate_source_url(value)
    parts = urlsplit(value)
    host = (parts.hostname or "").casefold().rstrip(".")
    if host != "musicbrainz.org":
        raise MoveError("source_url must be an exact musicbrainz.org release URL")
    match = re.fullmatch(r"/release/([0-9a-fA-F-]{36})", parts.path.rstrip("/"))
    if not match:
        raise MoveError("source_url must have the form https://musicbrainz.org/release/<uuid>")
    return _uuid(match.group(1), "source_url release id")


def _cover_release_id(value, source_id):
    value = review.validate_image_url(value)
    parts = urlsplit(value)
    host = (parts.hostname or "").casefold().rstrip(".")
    if host != "coverartarchive.org":
        raise MoveError("cover_art_url must be a coverartarchive.org release image")
    match = re.fullmatch(r"/release/([0-9a-fA-F-]{36})/front(?:-\d+)?", parts.path.rstrip("/"))
    if not match:
        raise MoveError("cover_art_url must be .../release/<uuid>/front")
    cover_id = _uuid(match.group(1), "cover_art_url release id")
    if cover_id != source_id:
        raise MoveError("cover_art_url release id does not match source_url")
    return value


def _artists(value, label):
    if not isinstance(value, list) or not value:
        raise MoveError(f"{label} must be a non-empty list")
    result = []
    for index, item in enumerate(value):
        name = _text(item, f"{label}[{index}]", 500)
        if name.casefold() not in {entry.casefold() for entry in result}:
            result.append(name)
    return result


def move_key(move):
    value = move["source_path"] + "\0" + move["destination_path"]
    return "move:" + sha256(value.encode("utf-8")).hexdigest()[:24]


def load_moves(path):
    """Validate and normalize only the approved ``moves`` list."""
    payload = review.read_json(path, "approved move JSON")
    if not isinstance(payload, dict):
        raise MoveError("approved move JSON must contain an object")
    rows = payload.get("moves")
    if not isinstance(rows, list) or not rows:
        raise MoveError("approved move JSON must contain a non-empty moves list")
    seen_source = set()
    seen_destination = set()
    seen_album_folders = set()
    moves = []
    for index, row in enumerate(rows):
        label = f"moves[{index}]"
        if not isinstance(row, dict):
            raise MoveError(f"{label} must be an object")
        source_relative, source_path = review.library_parts(row.get("source_path"))
        destination_relative, destination_path = review.library_parts(row.get("destination_path"))
        if len(source_relative) != 2 or len(destination_relative) != 2:
            raise MoveError(f"{label} source and destination must be one album folder plus one file")
        if PurePosixPath(source_path).suffix.casefold() not in AUDIO_SUFFIXES:
            raise MoveError(f"{label}.source_path is not a supported audio file")
        if PurePosixPath(destination_path).suffix.casefold() not in AUDIO_SUFFIXES:
            raise MoveError(f"{label}.destination_path is not a supported audio file")
        if source_relative[-1] != destination_relative[-1]:
            raise MoveError(f"{label} must keep the exact source basename")
        if source_relative[0].casefold() == destination_relative[0].casefold():
            raise MoveError(f"{label} must move into a different album folder")
        if destination_path in seen_destination:
            raise MoveError(f"{label} reuses a destination path")
        if source_path in seen_source:
            raise MoveError(f"{label} reuses a source path")
        album = _text(row.get("album"), f"{label}.album", 500)
        album_artist = _text(row.get("album_artist"), f"{label}.album_artist", 500)
        track_artists = _artists(row.get("track_artists"), f"{label}.track_artists")
        album_artists = _artists(row.get("album_artists"), f"{label}.album_artists")
        if album_artists != [album_artist]:
            raise MoveError(f"{label}.album_artists must contain exactly the stated album_artist")
        _, track_text = review.position_target(row.get("track"), "track", f"{label}.track")
        disc, disc_text = review.position_target(row.get("disc"), "disc", f"{label}.disc")
        source_id = _source_release_id(row.get("source_url"))
        cover_url = _cover_release_id(row.get("cover_art_url"), source_id)
        evidence = row.get("evidence")
        if not isinstance(evidence, (str, list, dict)) or not evidence:
            raise MoveError(f"{label}.evidence must be present")
        if len(json.dumps(evidence, ensure_ascii=False)) > MAX_EVIDENCE:
            raise MoveError(f"{label}.evidence is too large")
        destination_folder = destination_relative[0]
        if destination_folder in seen_album_folders:
            raise MoveError(f"{label} shares a target album folder with another move")
        seen_source.add(source_path)
        seen_destination.add(destination_path)
        seen_album_folders.add(destination_folder)
        moves.append({
            "source_path": source_path,
            "destination_path": destination_path,
            "album": album,
            "album_artist": album_artist,
            "track_artists": track_artists,
            "album_artists": album_artists,
            "track": track_text,
            "disc": disc_text,
            "source_url": row["source_url"],
            "source_release_id": source_id,
            "cover_art_url": cover_url,
            "evidence": evidence,
        })
    return moves


def move_journal_path(state):
    return Path(state) / MOVE_JOURNAL_NAME


def load_move_journal(state):
    path = move_journal_path(state)
    if not path.exists():
        return {"version": MOVE_JOURNAL_VERSION, "operations": {}}
    value = review.read_json(path, "catalog move journal")
    if not isinstance(value, dict) or not isinstance(value.get("operations"), dict):
        raise MoveError("catalog move journal must contain an operations object")
    if any(not isinstance(key, str) or not isinstance(entry, dict)
           for key, entry in value["operations"].items()):
        raise MoveError("catalog move journal contains an invalid operation")
    value.setdefault("version", MOVE_JOURNAL_VERSION)
    return value


def write_move_journal(state, journal):
    review.atomic_write_json(move_journal_path(state), journal)


def journal_update(state, journal, key, entry, status, detail=None, **updates):
    if status not in MOVE_STATUSES:
        raise MoveError(f"invalid move journal status: {status}")
    entry.update(updates)
    entry["status"] = status
    entry["updated_at"] = now()
    history = entry.setdefault("history", [])
    history.append({"at": entry["updated_at"], "status": status, "detail": detail})
    del history[:-40]
    journal["operations"][key] = entry
    write_move_journal(state, journal)


def manifest_row(manifest, path):
    if not isinstance(manifest, dict):
        raise MoveError("published.json must contain an object")
    return [(key, value) for key, value in manifest.items()
            if isinstance(value, dict) and value.get("path") == path]


def manifest_state(manifest, move):
    source = manifest_row(manifest, move["source_path"])
    destination = manifest_row(manifest, move["destination_path"])
    if len(source) == 1 and not destination:
        return "source", source[0]
    if not source and len(destination) == 1:
        return "destination", destination[0]
    if len(source) > 1 or len(destination) > 1:
        return "ambiguous", None
    return "missing", None


def _target_contents(target_folder):
    if not target_folder.exists():
        return []
    if target_folder.is_symlink() or not target_folder.is_dir():
        raise MoveError("target album folder is not a real directory")
    return sorted(path.name for path in target_folder.iterdir())


def _source_state(source, library):
    if source.is_symlink() or not source.is_file():
        raise MoveError("source is missing, a symlink, or not a regular file")
    try:
        resolved = source.resolve(strict=True)
    except OSError as error:
        raise MoveError("source cannot be resolved") from error
    if resolved != source or library not in source.parents:
        raise MoveError("source resolves outside the Music library")
    return resolved


def _target_state(destination, media, journal_entry):
    library = (Path(media) / "music").resolve(strict=True)
    target_folder = destination.parent
    if target_folder.parent.resolve(strict=True) != library:
        raise MoveError("destination must be directly under /media/music")
    if destination.name != PurePosixPath(destination.name).name:
        raise MoveError("destination basename is invalid")
    resume = bool(journal_entry and journal_entry.get("status") in {
        "prepared", "backed_up", "target_created", "cover_installed", "tagged",
        "published", "source_removed", "manifest_updated", "verified",
        "failed", "refresh_pending", "rollback_pending",
    })
    if target_folder.exists():
        if target_folder.is_symlink() or not target_folder.is_dir():
            raise MoveError("target album exists but is not a real directory")
        contents = _target_contents(target_folder)
        if not resume:
            raise MoveError("target album folder already exists; new unique folder required")
        allowed = {COVER_NAME, destination.name}
        if any(name not in allowed for name in contents):
            raise MoveError("target album contains unexpected files")
        if any(PurePosixPath(name).suffix.casefold() in AUDIO_SUFFIXES
               and name != destination.name for name in contents):
            raise MoveError("target album already contains other audio")
        if destination.name in contents and COVER_NAME not in contents:
            raise MoveError("target audio exists without the verified cover")
    if destination.exists() and not resume:
        raise MoveError("destination file already exists")
    return target_folder, resume


def _jellyfin_audio(api):
    rows = api.music("Audio")
    if not isinstance(rows, list):
        raise MoveError("Jellyfin Audio response is invalid")
    return rows


def _jellyfin_albums(api):
    rows = api.music("MusicAlbum")
    if not isinstance(rows, list):
        raise MoveError("Jellyfin MusicAlbum response is invalid")
    return rows


def _item_by_path(rows, path):
    matches = [row for row in rows if row.get("Path") == path]
    return matches[0] if len(matches) == 1 else None


def _users(api):
    users = api.get("/Users")
    if not isinstance(users, list) or len(users) < 2:
        raise MoveError("at least two Jellyfin users are required for the user-state gate")
    result = []
    for user in users:
        if not isinstance(user, dict):
            raise MoveError("Jellyfin users response is invalid")
        result.append({"id": _text(user.get("Id"), "Jellyfin user id", 100),
                       "name": _text(user.get("Name"), "Jellyfin user name", 300)})
    return result


def _playlist_item_ids(api, user_id, playlist_id):
    output = []
    start = 0
    while True:
        page = api.get(f"/Playlists/{playlist_id}/Items", UserId=user_id,
                       StartIndex=start, Limit=200)
        items = page.get("Items") if isinstance(page, dict) else None
        if not isinstance(items, list):
            raise MoveError("Jellyfin playlist response is invalid")
        output.extend(str(item.get("Id")) for item in items
                      if isinstance(item, dict) and item.get("Id"))
        start += len(items)
        total = page.get("TotalRecordCount")
        if not items or (isinstance(total, int) and start >= total):
            return output


def user_state(api, users, item_id):
    """Reject any play, favourite, resume, played, or visible-playlist use."""
    checked = []
    for user in users:
        uid = user["id"]
        row = api.get(f"/Users/{uid}/Items/{item_id}")
        if not isinstance(row, dict):
            raise MoveError("Jellyfin user item response is invalid")
        data = row.get("UserData")
        if not isinstance(data, dict):
            raise MoveError("Jellyfin user data is missing")
        if int(data.get("PlayCount") or 0) != 0:
            raise MoveError(f"user {user['name']} has a play count")
        if bool(data.get("IsFavorite")):
            raise MoveError(f"user {user['name']} has a favourite")
        if bool(data.get("Played")):
            raise MoveError(f"user {user['name']} has played state")
        if int(data.get("PlaybackPositionTicks") or 0) != 0:
            raise MoveError(f"user {user['name']} has a resume position")
        playlists = api.get("/Items", UserId=uid, Recursive="true",
                            IncludeItemTypes="Playlist", Fields="Path")
        rows = playlists.get("Items") if isinstance(playlists, dict) else None
        if not isinstance(rows, list):
            raise MoveError("Jellyfin playlist list is invalid")
        for playlist in rows:
            if not isinstance(playlist, dict) or not playlist.get("Id"):
                raise MoveError("Jellyfin playlist row is invalid")
            if item_id in _playlist_item_ids(api, uid, playlist["Id"]):
                raise MoveError(f"user {user['name']} has a visible playlist reference")
        checked.append(user["name"])
    return checked


def preflight_move(api, state, media, move, journal, users, audio_rows, manifest):
    key = move_key(move)
    entry = journal.get("operations", {}).get(key)
    if entry and (entry.get("source_path") != move["source_path"]
                  or entry.get("destination_path") != move["destination_path"]):
        raise MoveError("journal entry paths do not match the approved move")
    if entry and entry.get("media") and Path(entry["media"]) != Path(media).resolve(strict=True):
        raise MoveError("journal entry media root does not match this library")
    library = (Path(media) / "music").resolve(strict=True)
    source = review.host_path(media, review.library_parts(move["source_path"])[0])
    destination = review.host_path(media, review.library_parts(move["destination_path"])[0])
    target_folder, resume = _target_state(destination, media, entry)
    result = {
        "source_path": move["source_path"],
        "destination_path": move["destination_path"],
        "album": move["album"],
        "album_artist": move["album_artist"],
        "status": "ready",
        "reason": None,
        "source_sha256": None,
        "jellyfin_item_id": None,
        "video_id": None,
        "users_checked": [],
        "resume": resume,
    }
    source_exists = source.exists()
    destination_exists = destination.exists()
    if entry and entry.get("status") == "verified":
        if source_exists or _item_by_path(audio_rows, move["source_path"]):
            raise MoveError("verified journal entry still has a source file or Jellyfin item")
        if not destination_exists:
            raise MoveError("verified journal entry has no destination file")
        state_name, manifest_pair = manifest_state(manifest, move)
        if state_name != "destination":
            raise MoveError("verified journal entry does not match the manifest")
        result.update(status="already_verified", reason=None,
                      video_id=manifest_pair[0], source_sha256=entry.get("source_sha256"))
        return result
    if source_exists:
        _source_state(source, library)
        item = _item_by_path(audio_rows, move["source_path"])
        if not item or not item.get("Id"):
            raise MoveError("source is not indexed as exactly one Jellyfin track")
        if item.get("Id") in {row.get("Id") for row in audio_rows
                             if row.get("Path") == move["destination_path"]}:
            raise MoveError("source and destination resolve to the same Jellyfin item")
        evidence_id = re.search(r"Jellyfin item ([0-9a-fA-F]{32})", str(move.get("evidence", "")))
        if evidence_id and evidence_id.group(1).casefold() != str(item["Id"]).casefold():
            raise MoveError("Jellyfin item id changed from the approved evidence")
        result["jellyfin_item_id"] = item["Id"]
        result["source_sha256"] = review.digest_file(source)
        result["users_checked"] = user_state(api, users, item["Id"])
    elif not (entry and entry.get("status") in {
            "published", "source_removed", "manifest_updated", "verified"}):
        raise MoveError("source is missing and there is no resumable journal state")
    if destination_exists:
        if not entry:
            raise MoveError("destination already exists without a journal entry")
        if entry.get("status") not in {"published", "source_removed", "manifest_updated", "verified"}:
            raise MoveError("destination exists before the journal says it was published")
        expected = entry.get("destination_sha256")
        if not expected or review.digest_file(destination) != expected:
            raise MoveError("destination digest does not match the journal")
    state_name, manifest_pair = manifest_state(manifest, move)
    if state_name == "ambiguous" or state_name == "missing":
        raise MoveError(f"published.json has {state_name} exact source/destination rows")
    if state_name == "source":
        if manifest_pair[1].get("path") != move["source_path"]:
            raise MoveError("published.json source row is unexpected")
        result["video_id"] = manifest_pair[0]
        if destination_exists and (not entry or entry.get("status") not in {
                "published", "source_removed", "manifest_updated", "verified"}):
            raise MoveError("destination file exists while manifest still names the source")
    elif state_name == "destination":
        if not destination_exists:
            raise MoveError("manifest names the destination but the file is missing")
        result["video_id"] = manifest_pair[0]
    # The target folder must not have any audio before publication.
    if target_folder.exists():
        contents = _target_contents(target_folder)
        if any(PurePosixPath(name).suffix.casefold() in AUDIO_SUFFIXES
               and name != destination.name for name in contents):
            raise MoveError("target album currently contains other audio")
        if COVER_NAME in contents and entry:
            expected = entry.get("cover_sha256")
            cover = target_folder / COVER_NAME
            if expected and (cover.is_symlink() or review.digest_file(cover) != expected):
                raise MoveError("target cover changed from the journal")
            if not expected and entry.get("status") not in {"prepared", "target_created"}:
                raise MoveError("target cover digest is missing from the journal")
    return result


def preflight(api, state, media, moves, journal):
    """Read-only preflight for all approved moves; no state is written."""
    users = _users(api)
    audio_rows = _jellyfin_audio(api)
    manifest = review.read_json(Path(state) / MANIFEST_NAME, "published.json", {})
    results = []
    for move in moves:
        try:
            result = preflight_move(api, state, media, move, journal, users,
                                    audio_rows, manifest)
        except (MoveError, CatalogError, OSError, ValueError) as error:
            result = {"source_path": move["source_path"],
                      "destination_path": move["destination_path"],
                      "album": move["album"], "album_artist": move["album_artist"],
                      "status": "hold", "reason": str(error),
                      "source_sha256": None, "jellyfin_item_id": None,
                      "video_id": None, "users_checked": [], "resume": False}
        results.append(result)
    return {"moves": results,
            "users": [user["name"] for user in users],
            "manifest": str(Path(state) / MANIFEST_NAME)}



def _staging_dir(media, key, destination_name):
    suffix = key.split(":", 1)[1]
    path = Path(media) / f"{STAGING_PREFIX}{suffix}"
    if path.exists():
        if path.is_symlink() or not path.is_dir():
            raise MoveError("staging path is not a real directory")
        unexpected = [item.name for item in path.iterdir() if item.name != destination_name]
        if unexpected:
            raise MoveError("staging directory contains unexpected files")
    else:
        path.mkdir(mode=0o700)
        os.chmod(path, 0o700)
        review.fsync_directory(path.parent)
    return path


def fetch_cover(move, fetch=review.fetch_image, decoder=review.decode_jpeg):
    try:
        data = fetch(move["cover_art_url"], decoder=decoder)
    except (review.ImagePolicyError, OSError, ValueError, subprocess.SubprocessError) as error:
        raise MoveError(f"cover_fetch_failed:{type(error).__name__}") from error
    if not isinstance(data, (bytes, bytearray)) or not data:
        raise MoveError("cover response is empty")
    digest = review.digest_bytes(bytes(data))
    return bytes(data), digest


def _new_target_folder(state, target_folder, source, entry, key, journal):
    if target_folder.exists():
        if target_folder.is_symlink() or not target_folder.is_dir():
            raise MoveError("target album is not a real directory")
        contents = _target_contents(target_folder)
        if any(name not in {COVER_NAME} for name in contents):
            raise MoveError("target album contains unexpected files")
        return False
    try:
        mode = stat.S_IMODE(source.parent.stat().st_mode)
    except OSError:
        mode = 0o2770
    target_folder.mkdir(mode=mode)
    os.chmod(target_folder, mode)
    try:
        source_stat = source.parent.stat()
        os.chown(target_folder, source_stat.st_uid, source_stat.st_gid)
    except (OSError, PermissionError):
        pass
    review.fsync_directory(target_folder.parent)
    journal_update(state, journal, key, entry, "target_created",
                   "Target album folder created")
    return True


def _install_cover(target_folder, data, digest, entry, state, journal, key):
    cover = target_folder / COVER_NAME
    if cover.exists():
        if cover.is_symlink() or review.digest_file(cover) != digest:
            raise MoveError("existing target cover does not match the verified image")
        journal_update(state, journal, key, entry, "cover_installed",
                       "Verified cover already current", cover_sha256=digest)
        return False
    review._install_image(target_folder, cover, data, replace=False)
    if cover.is_symlink() or review.digest_file(cover) != digest:
        raise MoveError("installed cover digest verification failed")
    journal_update(state, journal, key, entry, "cover_installed", "Verified cover installed",
                   cover_sha256=digest)
    return True


def _hash_text(value):
    if isinstance(value, (bytes, bytearray)):
        return bytes(value).decode("utf-8", "replace").strip()
    return str(value).strip()


def _tag_options(current, move):
    expected = dict(current)
    expected["album"] = move["album"]
    expected["artist"] = "; ".join(move["track_artists"])
    expected["album_artist"] = move["album_artist"]
    expected["track"] = move["track"]
    expected["disc"] = move["disc"]
    excluded = {"encoder", "major_brand", "minor_version", "compatible_brands"}
    return expected, [
        argument for name, value in expected.items()
        if value is not None and name not in excluded
        for argument in ("-metadata", f"{name}={value}")
    ]


def stage_audio(state, media, move, entry, journal, key, *, tags=None,
                hasher=None, rewriter=None):
    tags = tags or source_tags
    hasher = hasher or audio_hash
    rewriter = rewriter or rewrite_tags
    source = review.host_path(media, review.library_parts(move["source_path"])[0])
    destination = review.host_path(media, review.library_parts(move["destination_path"])[0])
    staging = _staging_dir(media, key, destination.name)
    output = staging / destination.name
    source_container = review.container_path(media, source)
    output_container = review.container_path(media, output)
    if output.exists():
        # A previous run may have completed the rewrite. Revalidate it before
        # treating it as resumable. If the crash happened before the journal
        # recorded the digest, the complete output is validated again below.
        if entry.get("staged_sha256"):
            if review.digest_file(output) != entry["staged_sha256"]:
                raise MoveError("staging file changed from the journal")
            if not entry.get("source_audio_hash") or _hash_text(hasher(output_container)) != entry["source_audio_hash"]:
                raise MoveError("staging audio hash changed from the journal")
            return output
        if not entry.get("source_audio_hash"):
            source_hash = _hash_text(hasher(source_container))
            entry["source_audio_hash"] = source_hash
        else:
            source_hash = entry["source_audio_hash"]
        try:
            recovered = tags(output_container)
            if not isinstance(recovered, dict):
                raise MoveError("staging tags are invalid")
            if (recovered.get("album") != move["album"]
                    or recovered.get("artist") != "; ".join(move["track_artists"])
                    or _tag_value(recovered, "album_artist") != move["album_artist"]
                    or str(recovered.get("track") or "") != move["track"]
                    or str(recovered.get("disc") or "") != move["disc"]
                    or _hash_text(hasher(output_container)) != source_hash):
                raise MoveError("staging output is not a completed tag rewrite")
        except (MoveError, CatalogError, OSError, ValueError, subprocess.SubprocessError) as error:
            raise MoveError(f"staging_recovery_failed:{type(error).__name__}") from error
        digest = review.digest_file(output)
        journal_update(state, journal, key, entry, "tagged",
                       "Recovered completed staging rewrite",
                       staged_sha256=digest, destination_sha256=digest,
                       source_audio_hash=source_hash, title=recovered.get("title"))
        return output
    try:
        current = tags(source_container)
    except (CatalogError, OSError, ValueError, subprocess.SubprocessError) as error:
        raise MoveError(f"source_tags_unreadable:{type(error).__name__}") from error
    if not isinstance(current, dict):
        raise MoveError("source tags are invalid")
    expected, options = _tag_options(current, move)
    source_hash = entry.get("source_audio_hash")
    if not source_hash:
        source_hash = hasher(source_container)
    try:
        rewriter(source_container, output_container, options)
        updated = tags(output_container)
        if not isinstance(updated, dict):
            raise MoveError("rewritten tags are invalid")
        if updated.get("album") != move["album"]:
            raise MoveError("rewritten album tag mismatch")
        if updated.get("artist") != "; ".join(move["track_artists"]):
            raise MoveError("rewritten artist tag mismatch")
        if (updated.get("album_artist") or updated.get("albumartist")) != move["album_artist"]:
            raise MoveError("rewritten album_artist tag mismatch")
        if str(updated.get("track") or "") != move["track"]:
            raise MoveError("rewritten track tag mismatch")
        if str(updated.get("disc") or "") != move["disc"]:
            raise MoveError("rewritten disc tag mismatch")
        if _hash_text(hasher(output_container)) != source_hash:
            raise MoveError("compressed audio hash changed during tag rewrite")
    except (MoveError, CatalogError, OSError, ValueError, subprocess.SubprocessError) as error:
        if output.exists():
            output.unlink()
        raise MoveError(f"tag_rewrite_failed:{type(error).__name__}") from error
    output.chmod(stat.S_IMODE(source.stat().st_mode))
    staged_digest = review.digest_file(output)
    review.fsync_directory(staging)
    journal_update(state, journal, key, entry, "tagged", "Source retagged in private staging",
                   staged_sha256=staged_digest, destination_sha256=staged_digest,
                   source_audio_hash=source_hash, title=current.get("title"))
    return output


def _copy_atomic(source, destination):
    """Copy a regular file to a new target without exposing a partial file."""
    destination.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=f".{destination.name}.",
                                             suffix=".tmp", dir=destination.parent)
    temporary = Path(temporary)
    try:
        os.fchmod(descriptor, stat.S_IMODE(source.stat().st_mode))
        with os.fdopen(descriptor, "wb") as output, source.open("rb") as stream:
            shutil.copyfileobj(stream, output, 1024 * 1024)
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, destination)
        review.fsync_directory(destination.parent)
    finally:
        if temporary.exists():
            temporary.unlink()


def publish_staged(state, media, move, entry, journal, key):
    staging = _staging_dir(media, key, PurePosixPath(move["destination_path"]).name)
    staged = staging / PurePosixPath(move["destination_path"]).name
    destination = review.host_path(media, review.library_parts(move["destination_path"])[0])
    if not staged.is_file() or staged.is_symlink():
        raise MoveError("staged audio is missing")
    expected = entry.get("staged_sha256")
    if not expected or review.digest_file(staged) != expected:
        raise MoveError("staged audio changed from the journal")
    if destination.exists():
        if review.digest_file(destination) != expected:
            raise MoveError("existing destination differs from staged audio")
        return False
    if destination.parent != destination.parent.resolve(strict=True):
        raise MoveError("destination parent is not a real directory")
    try:
        os.replace(staged, destination)
    except OSError as error:
        if error.errno != errno.EXDEV:
            raise
        _copy_atomic(staged, destination)
        staged.unlink()
        review.fsync_directory(staging)
    review.fsync_directory(destination.parent)
    if review.digest_file(destination) != expected:
        raise MoveError("published destination digest mismatch")
    journal_update(state, journal, key, entry, "published", "Audio exposed in target album",
                   destination_sha256=expected)
    return True


def _manifest_update(state, journal, key, entry, move):
    manifest_path = Path(state) / MANIFEST_NAME
    before = review.read_json(manifest_path, "published.json", {})
    if not isinstance(before, dict):
        raise MoveError("published.json must contain an object")
    name, pair = manifest_state(before, move)
    if name == "destination":
        return False
    if name != "source":
        raise MoveError(f"published.json has {name} exact source/destination rows")
    video, row = pair
    previous = copy.deepcopy(row)
    try:
        backup = review.backup_file(state, key + "-manifest", manifest_path)
    except (CatalogError, OSError) as error:
        raise MoveError(f"manifest_backup_failed:{type(error).__name__}") from error
    expected = copy.deepcopy(before)
    expected[video]["path"] = move["destination_path"]
    try:
        review.atomic_write_json(manifest_path, expected)
        after = review.read_json(manifest_path, "published.json")
        if after != expected:
            raise MoveError("published.json changed beyond the affected row")
    except (MoveError, CatalogError, OSError, ValueError) as error:
        review.atomic_write_json(manifest_path, before)
        raise MoveError(f"manifest_update_failed:{type(error).__name__}") from error
    journal_update(state, journal, key, entry, "manifest_updated",
                   "Only the exact source manifest row was retargeted",
                   manifest_video_id=video, manifest_row_before=previous,
                   manifest_backup=backup)
    return True


def _remove_source(state, journal, key, entry, move):
    source = review.host_path(media=Path(entry["media"]), relative=review.library_parts(move["source_path"])[0])
    if not source.exists():
        if not entry.get("source_sha256"):
            raise MoveError("source is already absent without a recorded digest")
        return False
    if source.is_symlink() or not source.is_file():
        raise MoveError("source became a non-regular file")
    if review.digest_file(source) != entry.get("source_sha256"):
        raise MoveError("source changed after backup")
    backup = entry.get("backup")
    if (not backup or not Path(backup.get("path", "")).exists()
            or review.digest_file(Path(backup["path"])) != entry["source_sha256"]):
        raise MoveError("original backup is missing or changed")
    source.unlink()
    review.fsync_directory(source.parent)
    journal_update(state, journal, key, entry, "source_removed",
                   "Original source removed after verified target publication")
    return True


def _apply_one(api, state, media, move, journal, fetch, decoder, *,
               tags=None, hasher=None, rewriter=None):
    key = move_key(move)
    entry = journal["operations"].get(key)
    if entry and entry.get("status") == "verified":
        return {"source_path": move["source_path"], "destination_path": move["destination_path"],
                "status": "already_verified", "reason": None}
    if entry is None:
        entry = {
            "kind": "move", "source_path": move["source_path"],
            "destination_path": move["destination_path"],
            "album": move["album"], "album_artist": move["album_artist"],
            "source_url": move["source_url"], "cover_art_url": move["cover_art_url"],
            "evidence": move["evidence"], "created_at": now(), "attempts": 0,
            "media": str(Path(media).resolve(strict=True)),
        }
    entry["media"] = str(Path(media).resolve(strict=True))
    entry["attempts"] = int(entry.get("attempts", 0)) + 1
    source = review.host_path(media, review.library_parts(move["source_path"])[0])
    if not entry.get("jellyfin_item_id") and source.exists():
        source_item = _item_by_path(_jellyfin_audio(api), move["source_path"])
        if source_item and source_item.get("Id"):
            entry["jellyfin_item_id"] = source_item["Id"]
    destination = review.host_path(media, review.library_parts(move["destination_path"])[0])
    target_folder = destination.parent
    if not entry.get("source_sha256") and source.exists():
        entry["source_sha256"] = review.digest_file(source)
        entry["source_mode"] = stat.S_IMODE(source.stat().st_mode)
    if not entry.get("source_audio_hash") and source.exists():
        entry["source_audio_hash"] = _hash_text((hasher or audio_hash)(review.container_path(media, source)))
    if not entry.get("backup"):
        try:
            backup = review.backup_file(state, key, source)
        except (CatalogError, OSError) as error:
            journal_update(state, journal, key, entry, "failed", f"backup_failed:{type(error).__name__}")
            raise MoveError(f"backup_failed:{type(error).__name__}") from error
        if backup["sha256"] != entry["source_sha256"]:
            journal_update(state, journal, key, entry, "failed", "backup_digest_mismatch")
            raise MoveError("backup digest mismatch")
        entry["backup"] = backup
        journal_update(state, journal, key, entry, "backed_up", "Original preserved outside Music")
    backup = entry["backup"]
    if (not Path(backup["path"]).exists()
            or review.digest_file(Path(backup["path"])) != entry["source_sha256"]):
        raise MoveError("original backup is missing or changed")
    if not target_folder.exists():
        if not source.exists():
            raise MoveError("source is missing before target folder creation")
        _new_target_folder(state, target_folder, source, entry, key, journal)
    elif entry.get("status") not in {
            "prepared", "backed_up", "target_created", "cover_installed", "tagged",
            "published", "source_removed", "manifest_updated", "verified",
            "failed", "refresh_pending", "rollback_pending"}:
        raise MoveError("target album exists without a resumable journal state")
    if not entry.get("cover_sha256") or not (target_folder / COVER_NAME).exists():
        if not entry.get("cover_sha256"):
            entry["cover_art_url"] = move["cover_art_url"]
        data, digest = fetch_cover(move, fetch=fetch, decoder=decoder)
        _install_cover(target_folder, data, digest, entry, state, journal, key)
    elif review.digest_file(target_folder / COVER_NAME) != entry["cover_sha256"]:
        raise MoveError("target cover changed from the journal")
    if not entry.get("destination_sha256") or not destination.exists():
        stage_audio(state, media, move, entry, journal, key, tags=tags,
                    hasher=hasher, rewriter=rewriter)
        publish_staged(state, media, move, entry, journal, key)
    elif review.digest_file(destination) != entry["destination_sha256"]:
        raise MoveError("destination changed from the journal")
    if source.exists():
        _remove_source(state, journal, key, entry, move)
    if manifest_state(review.read_json(Path(state) / MANIFEST_NAME, "published.json", {}), move)[0] != "destination":
        _manifest_update(state, journal, key, entry, move)
    return {"source_path": move["source_path"], "destination_path": move["destination_path"],
            "status": "published", "reason": None}



def _album_for_path(albums, path):
    matches = [row for row in albums if row.get("Path") == path]
    return matches[0] if len(matches) == 1 else None


def _album_artist_ok(album, expected):
    values = review.names(album.get("AlbumArtists")) or review.names(album.get("Artists"))
    if not values:
        return False
    text = "; ".join(values)
    return expected == text or expected in values


def _tag_value(tags, name):
    value = tags.get(name)
    if value is None and name == "album_artist":
        value = tags.get("albumartist")
    return value


def verify_move(api, state, media, move, journal, *, tags=None, hasher=None):
    tags = tags or source_tags
    hasher = hasher or audio_hash
    key = move_key(move)
    entry = journal["operations"].get(key)
    if not entry:
        return {"source_path": move["source_path"], "status": "hold", "reason": "no journal entry"}
    destination = review.host_path(media, review.library_parts(move["destination_path"])[0])
    source = review.host_path(media, review.library_parts(move["source_path"])[0])
    target_folder = destination.parent
    audio = _jellyfin_audio(api)
    albums = _jellyfin_albums(api)
    if source.exists():
        return {"source_path": move["source_path"], "status": "hold",
                "reason": "source file still exists"}
    if _item_by_path(audio, move["source_path"]):
        return {"source_path": move["source_path"], "status": "hold",
                "reason": "source path still indexed"}
    track = _item_by_path(audio, move["destination_path"])
    if not track or not track.get("Id"):
        return {"source_path": move["source_path"], "status": "refresh_pending",
                "reason": "destination not indexed yet"}
    album = _album_for_path(albums, review.container_path(media, target_folder))
    if not album or not album.get("Id"):
        return {"source_path": move["source_path"], "status": "refresh_pending",
                "reason": "target album not indexed yet"}
    if (album.get("Name") or "").strip() != move["album"]:
        return {"source_path": move["source_path"], "status": "hold",
                "reason": "target album name mismatch"}
    if not _album_artist_ok(album, move["album_artist"]):
        return {"source_path": move["source_path"], "status": "hold",
                "reason": "target album artist mismatch"}
    if track.get("AlbumId") != album.get("Id"):
        return {"source_path": move["source_path"], "status": "hold",
                "reason": "track album id mismatch"}
    if (track.get("Album") or "").strip() != move["album"]:
        return {"source_path": move["source_path"], "status": "hold",
                "reason": "track album mismatch"}
    if str(track.get("IndexNumber")) != move["track"]:
        return {"source_path": move["source_path"], "status": "hold",
                "reason": "track number mismatch"}
    if str(track.get("ParentIndexNumber")) != move["disc"]:
        return {"source_path": move["source_path"], "status": "hold",
                "reason": "disc number mismatch"}
    if not _album_artist_ok(track, move["album_artist"]):
        return {"source_path": move["source_path"], "status": "hold",
                "reason": "track album artist mismatch"}
    if not (album.get("ImageTags") or {}).get("Primary"):
        return {"source_path": move["source_path"], "status": "refresh_pending",
                "reason": "target album Primary image missing"}
    try:
        primary = api.request(f"/Items/{album['Id']}/Images/Primary")
    except (HTTPError, OSError, URLError) as error:
        return {"source_path": move["source_path"], "status": "refresh_pending",
                "reason": f"primary_image_unreadable:{type(error).__name__}"}
    if review.digest_bytes(primary) != entry.get("cover_sha256"):
        return {"source_path": move["source_path"], "status": "hold",
                "reason": "target Primary image is not the verified cover"}
    try:
        observed_tags = tags(review.container_path(media, destination))
        expected_artist = "; ".join(move["track_artists"])
        if (observed_tags.get("album") != move["album"]
                or observed_tags.get("artist") != expected_artist
                or _tag_value(observed_tags, "album_artist") != move["album_artist"]
                or str(observed_tags.get("track") or "") != move["track"]
                or str(observed_tags.get("disc") or "") != move["disc"]):
            return {"source_path": move["source_path"], "status": "hold",
                    "reason": "destination source tags mismatch"}
        if _hash_text(hasher(review.container_path(media, destination))) != entry.get("source_audio_hash"):
            return {"source_path": move["source_path"], "status": "hold",
                    "reason": "destination compressed audio hash mismatch"}
    except (CatalogError, OSError, ValueError, subprocess.SubprocessError) as error:
        return {"source_path": move["source_path"], "status": "refresh_pending",
                "reason": f"destination_tags_unreadable:{type(error).__name__}"}
    contents = _target_contents(target_folder)
    if sorted(contents) != sorted([COVER_NAME, destination.name]):
        return {"source_path": move["source_path"], "status": "hold",
                "reason": "target album contains unexpected files"}
    if (target_folder / COVER_NAME).is_symlink() or review.digest_file(target_folder / COVER_NAME) != entry.get("cover_sha256"):
        return {"source_path": move["source_path"], "status": "hold",
                "reason": "target cover changed"}
    manifest = review.read_json(Path(state) / MANIFEST_NAME, "published.json", {})
    name, pair = manifest_state(manifest, move)
    if name != "destination" or pair[1].get("path") != move["destination_path"]:
        return {"source_path": move["source_path"], "status": "hold",
                "reason": "manifest row not retargeted to destination"}
    journal_update(state, journal, key, entry, "verified",
                   "Jellyfin indexed destination, metadata, cover and manifest verified",
                   target_album_id=album["Id"], target_track_id=track["Id"])
    # Remove only the exact staging file/directory created by this operation.
    staging = Path(media) / f"{STAGING_PREFIX}{key.split(':', 1)[1]}"
    if staging.exists() and not staging.is_symlink():
        for item in list(staging.iterdir()):
            if item.name == destination.name and item.is_file() and not item.is_symlink():
                item.unlink()
        try:
            staging.rmdir()
        except OSError:
            pass
    return {"source_path": move["source_path"], "status": "verified", "reason": None,
            "destination_path": move["destination_path"], "album_id": album["Id"]}


def refresh_and_verify(api, state, media, moves, journal, *, sleep=time.sleep,
                       timeout=120, interval=5, tags=None, hasher=None):
    try:
        api.request("/Library/Refresh", "POST")
    except (HTTPError, OSError, URLError) as error:
        results = []
        for move in moves:
            key = move_key(move)
            entry = journal["operations"].get(key, {})
            if entry.get("status") == "verified":
                results.append({"source_path": move["source_path"], "status": "verified"})
                continue
            journal_update(state, journal, key, entry, "refresh_pending",
                           f"library_refresh_failed:{type(error).__name__}")
            results.append({"source_path": move["source_path"],
                            "status": "refresh_pending",
                            "reason": f"library_refresh_failed:{type(error).__name__}"})
        return results
    deadline = time.monotonic() + max(0, timeout)
    results = []
    while True:
        results = []
        for move in moves:
            try:
                results.append(verify_move(api, state, media, move, journal,
                                           tags=tags, hasher=hasher))
            except (MoveError, CatalogError, OSError, ValueError, subprocess.SubprocessError) as error:
                results.append({"source_path": move["source_path"], "status": "hold",
                                "reason": f"{type(error).__name__}: {error}"})
        if all(row["status"] == "verified" for row in results):
            return results
        if time.monotonic() >= deadline:
            for move, row in zip(moves, results):
                if row["status"] != "verified":
                    key = move_key(move)
                    entry = journal["operations"].get(key, {})
                    journal_update(state, journal, key, entry, "refresh_pending",
                                   row.get("reason") or "Jellyfin verification pending")
            return results
        sleep(interval)


def _rollback_path(state, key, filename):
    root = Path(state) / ROLLBACK_DIR / key.split(":", 1)[1]
    if root.exists():
        if root.is_symlink() or not root.is_dir():
            raise MoveError("rollback storage is not a real directory")
    else:
        root.mkdir(parents=True, mode=0o700)
        os.chmod(root, 0o700)
    destination = root / filename
    if destination.exists():
        raise MoveError("rollback storage already contains this file")
    return destination


def _restore_original(backup, source, expected_digest, mode=None):
    if source.exists():
        raise MoveError("source path reappeared during rollback")
    source.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=f".{source.name}.", suffix=".restore",
                                             dir=source.parent)
    temporary = Path(temporary)
    try:
        os.fchmod(descriptor, mode if mode is not None else stat.S_IMODE(backup.stat().st_mode))
        with os.fdopen(descriptor, "wb") as output, backup.open("rb") as stream:
            shutil.copyfileobj(stream, output, 1024 * 1024)
            output.flush()
            os.fsync(output.fileno())
        if review.digest_file(temporary) != expected_digest:
            raise MoveError("restored original digest mismatch")
        os.replace(temporary, source)
        review.fsync_directory(source.parent)
    finally:
        if temporary.exists():
            temporary.unlink()
    if review.digest_file(source) != expected_digest:
        raise MoveError("restored original verification failed")


def _restore_manifest(state, entry, move):
    manifest_path = Path(state) / MANIFEST_NAME
    manifest = review.read_json(manifest_path, "published.json", {})
    if not isinstance(manifest, dict):
        raise MoveError("published.json must contain an object")
    name, pair = manifest_state(manifest, move)
    if name == "source":
        return False
    if name != "destination":
        raise MoveError(f"published.json has {name} rollback rows")
    video, row = pair
    expected = copy.deepcopy(manifest)
    expected[video]["path"] = move["source_path"]
    review.atomic_write_json(manifest_path, expected)
    after = review.read_json(manifest_path, "published.json")
    if after != expected:
        raise MoveError("published.json changed beyond the rollback row")
    return True


def _remove_owned_cover(target_folder, entry):
    cover = target_folder / COVER_NAME
    if not cover.exists():
        return False
    if cover.is_symlink() or review.digest_file(cover) != entry.get("cover_sha256"):
        raise MoveError("target cover is not the journal-owned image")
    contents = [item for item in target_folder.iterdir() if item != cover]
    if contents:
        return False
    cover.unlink()
    review.fsync_directory(target_folder)
    try:
        target_folder.rmdir()
    except OSError:
        pass
    return True


def rollback_move(api, state, media, move, journal, *, apply=False,
                  sleep=time.sleep, timeout=60, interval=5):
    key = move_key(move)
    entry = journal["operations"].get(key)
    if not entry:
        return {"source_path": move["source_path"], "status": "hold",
                "reason": "no journal entry"}
    if entry.get("status") == "rolled_back":
        return {"source_path": move["source_path"], "status": "already_rolled_back"}
    source = review.host_path(media, review.library_parts(move["source_path"])[0])
    destination = review.host_path(media, review.library_parts(move["destination_path"])[0])
    target_folder = destination.parent
    backup = entry.get("backup")
    if not backup or not Path(backup.get("path", "")).exists():
        return {"source_path": move["source_path"], "status": "hold",
                "reason": "original backup is missing"}
    if review.digest_file(Path(backup["path"])) != entry.get("source_sha256"):
        return {"source_path": move["source_path"], "status": "hold",
                "reason": "original backup digest changed"}
    if not apply:
        return {"source_path": move["source_path"], "status": "ready",
                "reason": "rollback preflight only"}
    published_states = {"published", "source_removed", "manifest_updated", "verified"}
    if entry.get("status") == "rollback_pending" and entry.get("rollback_storage"):
        stored = Path(entry["rollback_storage"])
        if source.exists() and review.digest_file(source) != entry.get("source_sha256"):
            return {"source_path": move["source_path"], "status": "hold",
                    "reason": "source exists with unexpected digest"}
        if not source.exists():
            if not stored.exists() or review.digest_file(stored) != entry.get("destination_sha256"):
                return {"source_path": move["source_path"], "status": "hold",
                        "reason": "rollback audio is missing or changed"}
            _restore_original(Path(backup["path"]), source, entry["source_sha256"],
                              entry.get("source_mode"))
        manifest = review.read_json(Path(state) / MANIFEST_NAME, "published.json", {})
        if manifest_state(manifest, move)[0] == "destination":
            _restore_manifest(state, entry, move)
        _remove_owned_cover(target_folder, entry)
        journal_update(state, journal, key, entry, "rolled_back",
                       "Resumed rollback; original restored and retagged audio retained")
        return {"source_path": move["source_path"], "status": "rolled_back"}
    if entry.get("status") in published_states:
        if source.exists():
            if review.digest_file(source) == entry.get("source_sha256"):
                if destination.exists():
                    if (not entry.get("destination_sha256")
                            or review.digest_file(destination) != entry["destination_sha256"]):
                        return {"source_path": move["source_path"], "status": "hold",
                                "reason": "destination changed from the journal"}
                    rollback_path = _rollback_path(state, key, destination.name)
                    os.replace(destination, rollback_path)
                    review.fsync_directory(target_folder)
                if manifest_state(review.read_json(Path(state) / MANIFEST_NAME, "published.json", {}), move)[0] == "destination":
                    _restore_manifest(state, entry, move)
                _remove_owned_cover(target_folder, entry)
                journal_update(state, journal, key, entry, "rolled_back",
                               "Rollback completed; retagged destination retained outside Music")
                return {"source_path": move["source_path"], "status": "rolled_back"}
            return {"source_path": move["source_path"], "status": "hold",
                    "reason": "source exists with unexpected digest"}
        if not destination.exists():
            return {"source_path": move["source_path"], "status": "hold",
                    "reason": "destination is missing"}
        if (not entry.get("destination_sha256")
                or review.digest_file(destination) != entry["destination_sha256"]):
            return {"source_path": move["source_path"], "status": "hold",
                    "reason": "destination changed from the journal"}
        rollback_path = None
        try:
            rollback_path = _rollback_path(state, key, destination.name)
            os.replace(destination, rollback_path)
            review.fsync_directory(target_folder)
            journal_update(state, journal, key, entry, "rollback_pending",
                           "Destination retained outside Music; restoring original",
                           rollback_storage=str(rollback_path))
            _restore_original(Path(backup["path"]), source, entry["source_sha256"],
                              entry.get("source_mode"))
            if manifest_state(review.read_json(Path(state) / MANIFEST_NAME, "published.json", {}), move)[0] == "destination":
                _restore_manifest(state, entry, move)
            _remove_owned_cover(target_folder, entry)
        except (MoveError, CatalogError, OSError, ValueError) as error:
            journal_update(state, journal, key, entry, "rollback_pending",
                           f"{type(error).__name__}: {error}",
                           rollback_storage=str(rollback_path) if rollback_path else None)
            return {"source_path": move["source_path"], "status": "rollback_pending",
                    "reason": f"{type(error).__name__}: {error}"}
        journal_update(state, journal, key, entry, "rolled_back",
                       "Original restored; retagged destination retained outside Music")
        return {"source_path": move["source_path"], "status": "rolled_back"}
    # A crash before publication never needs to move audio: the source is the
    # original. Remove only the journal-owned cover and empty target folder.
    if source.exists() and review.digest_file(source) != entry.get("source_sha256"):
        return {"source_path": move["source_path"], "status": "hold",
                "reason": "source digest changed before rollback"}
    if target_folder.exists():
        _remove_owned_cover(target_folder, entry)
    journal_update(state, journal, key, entry, "rolled_back",
                   "Pre-publication rollback; source retained")
    return {"source_path": move["source_path"], "status": "rolled_back"}


def apply_moves(api, state, media, moves, journal, preflight_report, *,
                fetch=review.fetch_image, decoder=review.decode_jpeg,
                sleep=time.sleep, timeout=120, interval=5,
                tags=None, hasher=None, rewriter=None):
    holds = [row for row in preflight_report["moves"] if row["status"] == "hold"]
    if holds:
        return {"moves": [], "holds": holds, "status": "hold_before_write"}
    results = []
    for move, row in zip(moves, preflight_report["moves"]):
        if row["status"] == "already_verified":
            results.append({"source_path": move["source_path"],
                            "destination_path": move["destination_path"],
                            "status": "already_verified", "reason": None})
            continue
        try:
            result = _apply_one(api, state, media, move, journal, fetch, decoder,
                                tags=tags, hasher=hasher, rewriter=rewriter)
            results.append(result)
        except (MoveError, CatalogError, OSError, ValueError, subprocess.SubprocessError) as error:
            key = move_key(move)
            entry = journal["operations"].get(key, {})
            journal_update(state, journal, key, entry, "failed",
                           f"{type(error).__name__}: {error}")
            results.append({"source_path": move["source_path"],
                            "destination_path": move["destination_path"],
                            "status": "failed", "reason": f"{type(error).__name__}: {error}"})
            break
    refresh_moves = [move for move in moves
                     if journal["operations"].get(move_key(move), {}).get("status") in {
                         "published", "source_removed", "manifest_updated", "verified",
                         "refresh_pending"}]
    if refresh_moves:
        verified = refresh_and_verify(api, state, media, refresh_moves, journal,
                                      sleep=sleep, timeout=timeout, interval=interval,
                                      tags=tags, hasher=hasher)
        verified_by_path = {row["source_path"]: row for row in verified}
        for row in results:
            if row["status"] == "published":
                row.update(verified_by_path.get(row["source_path"], row))
    return {"moves": results, "holds": [], "status": "applied"}


def rollback_moves(api, state, media, moves, journal, *, apply=False,
                   sleep=time.sleep, timeout=60, interval=5):
    results = []
    for move in reversed(moves):
        try:
            results.append(rollback_move(api, state, media, move, journal, apply=apply))
        except (MoveError, CatalogError, OSError, ValueError, subprocess.SubprocessError) as error:
            results.append({"source_path": move["source_path"], "status": "hold",
                            "reason": f"{type(error).__name__}: {error}"})
    if apply and any(row["status"] in {"rolled_back", "rollback_pending"} for row in results):
        try:
            api.request("/Library/Refresh", "POST")
        except (HTTPError, OSError, URLError):
            pass
    return results


def summary(report):
    lines = [f"Music catalog move: {report['mode']}"]
    for row in report.get("moves", []) + report.get("holds", []):
        line = f"  {row['status'].upper()} {row.get('source_path')}"
        if row.get("reason"):
            line += f": {row['reason']}"
        lines.append(line)
    if report.get("counts"):
        lines.append("Counts: " + ", ".join(f"{key}={value}" for key, value in report["counts"].items()))
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", type=Path, default=Path("/data/apps/music"))
    parser.add_argument("--media", type=Path, default=Path("/data/apps/smb"))
    parser.add_argument("--approved", type=Path, required=True,
                        help="Explicit approved moves JSON")
    parser.add_argument("--apply", action="store_true",
                        help="Apply the approved moves; default is read-only preflight")
    parser.add_argument("--rollback", action="store_true",
                        help="Rollback journaled moves; requires --apply")
    parser.add_argument("--report", type=Path, help="Write the private JSON report")
    parser.add_argument("--json", action="store_true", help="Print JSON report")
    parser.add_argument("--refresh-timeout", type=float, default=120)
    parser.add_argument("--refresh-interval", type=float, default=5)
    args = parser.parse_args()
    if args.rollback and not args.apply:
        parser.error("--rollback requires --apply")
    if args.refresh_timeout < 0 or args.refresh_interval < 0:
        parser.error("refresh timeout and interval must not be negative")
    try:
        state = args.state.resolve(strict=True)
        media = args.media.resolve(strict=True)
        moves = load_moves(args.approved)
        with review.library_lock(state, exclusive=args.apply):
            journal = load_move_journal(state)
            with review.local_jellyfin() as api:
                if args.rollback:
                    rows = rollback_moves(api, state, media, moves, journal,
                                          apply=True, timeout=args.refresh_timeout,
                                          interval=args.refresh_interval)
                    report = {"mode": "rollback", "moves": rows,
                              "counts": {"moves": len(moves),
                                         "rolled_back": sum(1 for row in rows if row["status"] == "rolled_back"),
                                         "holds": sum(1 for row in rows if row["status"] == "hold")}}
                else:
                    preflight_report = preflight(api, state, media, moves, journal)
                    if args.apply:
                        applied = apply_moves(api, state, media, moves, journal,
                                              preflight_report, timeout=args.refresh_timeout,
                                              interval=args.refresh_interval)
                        report = {"mode": "apply", "moves": applied["moves"],
                                  "holds": applied["holds"],
                                  "preflight": preflight_report["moves"],
                                  "counts": {
                                      "moves": len(moves),
                                      "ready": sum(1 for row in preflight_report["moves"] if row["status"] in {"ready", "resume"}),
                                      "already_verified": sum(1 for row in preflight_report["moves"] if row["status"] == "already_verified"),
                                      "holds": sum(1 for row in preflight_report["moves"] if row["status"] == "hold"),
                                  }}
                    else:
                        report = {"mode": "preflight", "moves": preflight_report["moves"],
                                  "users": preflight_report["users"],
                                  "counts": {
                                      "moves": len(moves),
                                      "ready": sum(1 for row in preflight_report["moves"] if row["status"] in {"ready", "resume"}),
                                      "already_verified": sum(1 for row in preflight_report["moves"] if row["status"] == "already_verified"),
                                      "holds": sum(1 for row in preflight_report["moves"] if row["status"] == "hold"),
                                  }}
        if args.report:
            review.atomic_write_json(args.report, report)
        if args.json:
            print(json.dumps(report, indent=2, ensure_ascii=False))
        else:
            print(summary(report))
        if args.apply and any(row["status"] in {"hold", "failed", "refresh_pending"}
                              for row in report.get("moves", []) + report.get("holds", [])):
            raise SystemExit(1)
    except (MoveError, CatalogError, OSError, ValueError, subprocess.SubprocessError) as error:
        parser.exit(1, f"music catalog move: {error}\n")


if __name__ == "__main__":
    main()
