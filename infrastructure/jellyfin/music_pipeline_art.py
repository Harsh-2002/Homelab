"""Prepare release artwork before publication and fill missing Jellyfin album images."""

from collections import defaultdict
import fcntl
from hashlib import sha256
from http.client import HTTPException
from importlib import import_module
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time
from urllib.error import HTTPError

from music_inputs import text_key
from music_jellyfin import write_json


SCRIPTS = Path(__file__).parent
artwork = import_module("music-artwork")
IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".avif", ".gif", ".tbn"}
PUBLISHABLE_IMAGES = {".jpg", ".jpeg", ".png", ".webp"}
FRONT_STEMS = {"cover", "folder", "front"}
AUDIO_EXTENSIONS = {".opus", ".ogg", ".m4a", ".flac", ".wav", ".mp3", ".aac", ".wma", ".alac"}
VIDEO_ID = re.compile(r"^[A-Za-z0-9_-]{11}$")
VIDEO_IN_NAME = re.compile(r"\[([A-Za-z0-9_-]{11})\]$")
TERMINAL_OFFICIAL = {
    "unmatched", "no_cover", "ambiguous_release", "release_mismatch",
    "invalid_release_id", "metadata_incomplete",
}


def render(plan, output):
    env = os.environ.copy()
    cli = shutil.which("playwright-cli")
    if cli and not env.get("PLAYWRIGHT_CORE"):
        module = Path(cli).resolve().parent / "node_modules/playwright-core"
        if module.is_dir():
            env["PLAYWRIGHT_CORE"] = str(module)
    if not env.get("CHROMIUM_EXECUTABLE"):
        browsers = (Path.home() / ".cache/ms-playwright").glob("chromium-*/chrome-linux64/chrome")
        installed = sorted(browsers, key=lambda path: int(path.parents[1].name.split("-")[1]))
        if installed:
            env["CHROMIUM_EXECUTABLE"] = str(installed[-1])
    subprocess.run(["node", str(SCRIPTS / "music-cover-design.mjs"), str(plan), str(output)],
                   env=env, check=True, timeout=180)


def _empty_result(status, official_limit, **extra):
    return {"status": status, "albums": {}, "held": {}, "official_lookups": 0,
            "official_remaining": official_limit, **extra}


def _read_json(path):
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _safe_name(value):
    return import_module("music-publish").safe_name(value)


def _artist_rank(name):
    match = re.search(r"(\d+)", name)
    return int(match[1]) if match else 999


def _metadata_row(row):
    if not isinstance(row, dict):
        return {"error": "needs_verified_metadata"}
    album = str(row.get("Album Title") or "").strip()
    title = str(row.get("Song Title") or "").strip()
    artists = []
    for field in sorted((str(name) for name in row if str(name).startswith("Artist Name")),
                        key=_artist_rank):
        value = row.get(field)
        if isinstance(value, str) and value.strip() and value.strip() not in artists:
            artists.append(value.strip())
    release_id, error = artwork.metadata_release_id([row])
    if error:
        return {"album": album, "error": error}
    if not title or not album or not artists:
        return {"album": album, "error": "needs_verified_metadata"}
    if album.casefold() == "needs metadata review" or title.casefold().startswith("youtube - "):
        return {"album": album, "error": "needs_verified_metadata"}
    return {"complete": True, "album": album, "title": title, "artists": artists,
            "artist": artists[0], "album_artist": str(row.get("Album Artist") or "").strip(),
            "release_id": release_id}


def _plan_release_groups(metadata, pending):
    groups = {}
    held = {}
    for video in pending:
        video = str(video)
        if not VIDEO_ID.fullmatch(video):
            held[video] = "invalid_video_id"
            continue
        parsed = _metadata_row(metadata.get(video))
        album = parsed.get("album") or ""
        if not album:
            held[video] = parsed.get("error", "needs_verified_metadata")
            continue
        folder = _safe_name(album)
        group = groups.setdefault(folder, {
            "folder": folder, "album": album, "videos": [], "valid": [], "invalid": {},
            "albums": set(),
        })
        group["videos"].append(video)
        group["albums"].add(text_key(album))
        if parsed.get("complete"):
            group["valid"].append((video, parsed))
        else:
            group["invalid"][video] = parsed.get("error", "needs_verified_metadata")
    by_casefold = defaultdict(list)
    for folder in groups:
        by_casefold[folder.casefold()].append(folder)
    for folder, group in groups.items():
        group["case_conflict"] = len(by_casefold[folder.casefold()]) > 1
        group["album_conflict"] = len(group["albums"]) > 1
        artists = {}
        release_ids = set()
        for _, row in group["valid"]:
            value = row["album_artist"] or row["artist"]
            artists.setdefault(text_key(value), value)
            if row["release_id"]:
                release_ids.add(row["release_id"])
        group["artists"] = artists
        group["artist_conflict"] = len(artists) > 1
        group["release_ids"] = release_ids
        group["release_id_conflict"] = len(release_ids) > 1
        group["release_artist"] = next(iter(artists.values())) if len(artists) == 1 else ""
        group["release_id"] = next(iter(release_ids)) if len(release_ids) == 1 else None
    return groups, held


def _inspect_album(library, folder_name, generated, indexed):
    path = library / folder_name
    info = {"path": path, "exists": False, "art": None, "reason": None, "front": None,
            "audio_videos": set(), "audio_files": 0, "unknown_audio": 0}
    if path.is_symlink():
        info.update(art="unsafe", reason="album_folder_symlink")
        return info
    try:
        resolved = path.resolve(strict=False)
    except (OSError, RuntimeError):
        info.update(art="unsafe", reason="album_folder_symlink")
        return info
    if resolved != path:
        info.update(art="unsafe", reason="album_folder_symlink")
        return info
    files = []
    if path.exists():
        if not path.is_dir():
            info.update(art="unsafe", reason="album_path_not_directory")
            return info
        info["exists"] = True
        try:
            files = list(path.iterdir())
        except OSError as error:
            info.update(art="unsafe", reason=type(error).__name__)
            return info
    for file in files:
        if file.suffix.casefold() not in AUDIO_EXTENSIONS:
            continue
        if file.is_symlink() or not file.is_file():
            info["unknown_audio"] += 1
            continue
        match = VIDEO_IN_NAME.search(file.stem)
        if match:
            info["audio_videos"].add(match[1])
        else:
            info["unknown_audio"] += 1
        info["audio_files"] += 1
    fronts = []
    other = False
    for file in files:
        if file.suffix.casefold() not in PUBLISHABLE_IMAGES:
            continue
        if file.stem.casefold() not in FRONT_STEMS:
            other = True
            continue
        if file.is_symlink():
            info.update(art="unsafe", reason="artwork_symlink")
            return info
        if not file.is_file() or file.stat().st_size <= 0:
            info.update(art="unsafe", reason="invalid_artwork")
            return info
        fronts.append(file)
    if "/media/music/" + folder_name in indexed:
        info["art"] = "indexed"
        return info
    if fronts:
        fallback = artwork.generated_cover(path, generated.get(folder_name, {}))
        manual = [file for file in fronts if file != fallback]
        info["front"] = sorted(manual or fronts, key=lambda item: item.name.casefold())[0]
        info["art"] = "local" if manual else "generated"
    elif other:
        info.update(art="other_images", reason="existing_artwork_not_cover")
    return info


def _group_rows(group, info, metadata):
    by_video = {video: row for video, row in group["valid"]}
    problems = []
    if info["unknown_audio"]:
        problems.append("existing_audio_unverified")
    for video in sorted(info["audio_videos"]):
        if video in by_video:
            continue
        parsed = _metadata_row(metadata.get(video))
        if not parsed.get("complete"):
            problems.append("existing_audio_unverified")
            continue
        by_video[video] = parsed
    rows = list(by_video.items())
    albums = {}
    artists = {}
    release_ids = set()
    for _, row in rows:
        albums.setdefault(text_key(row["album"]), row["album"])
        value = row["album_artist"] or row["artist"]
        artists.setdefault(text_key(value), value)
        if row["release_id"]:
            release_ids.add(row["release_id"])
    if len(albums) > 1:
        problems.append("album_label_conflict")
    if len(artists) > 1:
        problems.append("album_artist_conflict")
    if len(release_ids) > 1:
        problems.append("conflicting_release_ids")
    if not rows:
        problems.append("needs_verified_metadata")
    return {"rows": rows, "album": next(iter(albums.values()), group["album"]),
            "artist": next(iter(artists.values()), ""),
            "release_id": next(iter(release_ids)) if len(release_ids) == 1 else None,
            "tracks": [(row["title"], row["artist"]) for _, row in rows],
            "problems": list(dict.fromkeys(problems))}


def _evidence(album, artist, tracks, release_id):
    return {"album": text_key(album), "artist": text_key(artist),
            "tracks": sorted([text_key(title), text_key(name)] for title, name in tracks),
            "release_id": release_id or ""}


def _cache_entry(cache, folder_name, evidence):
    entry = cache.get(folder_name)
    return entry if isinstance(entry, dict) and entry.get("evidence") == evidence else {}


def _save_entry(cache, path, folder_name, entry):
    cache[folder_name] = entry
    write_json(path, cache)


def _digest(path):
    return sha256(path.read_bytes()).hexdigest()


def _ensure_album_folder(info):
    path = info["path"]
    if path.is_symlink():
        raise ValueError("Album folder must not be a symlink")
    path.mkdir(parents=True, mode=0o775, exist_ok=True)
    if (path.is_symlink() or not path.is_dir()
            or path.resolve(strict=True) != path):
        raise ValueError("Album folder must be a real directory")


def _install_generated(info, data):
    if not (data.startswith(b"\xff\xd8\xff") and data.endswith(b"\xff\xd9")):
        raise ValueError("Renderer returned an invalid JPEG")
    _ensure_album_folder(info)
    destination = info["path"] / "folder.jpg"
    if destination.exists() or destination.is_symlink():
        return None
    with tempfile.NamedTemporaryFile(prefix=".music-artwork-", suffix=".tmp",
                                     dir=info["path"]) as output:
        output.write(data)
        output.flush()
        os.fchmod(output.fileno(), 0o664)
        os.link(output.name, destination)
    return destination


def _install_official(folder_name, info, release_id, generated, generated_path):
    _ensure_album_folder(info)
    path = artwork.install_cover(info["path"], artwork.cover_url(release_id),
                                 pacer=artwork.PACER)
    digest = _digest(path)
    fallback = artwork.generated_cover(info["path"], generated.get(folder_name, {}))
    if fallback is not None:
        try:
            fallback.unlink()
        except FileNotFoundError:
            pass
        except OSError:
            return path, digest
        else:
            generated.pop(folder_name, None)
            write_json(generated_path, generated)
    return path, digest


def _provider_status(error):
    retry_after = (error.headers.get("Retry-After", "") if error.headers else "")
    if error.code in {403, 429} or (retry_after and not retry_after.isdecimal()):
        return "provider_stopped"
    if retry_after and error.code >= 500:
        return "provider_stopped"
    return "provider_error"


def _render_fallback(plans, state, library, generated, generated_path, cache, cache_path):
    """Render and install marked fallback covers for complete, conflict-free releases."""
    with tempfile.TemporaryDirectory(prefix="music-cover-", dir=state) as staging:
        work = Path(staging)
        rows = [{"key": plan["folder"], "title": plan["album"][:200],
                 "artist": plan["artist"][:200], "review": False} for plan in plans]
        write_json(work / "plan.json", rows)
        render(work / "plan.json", work / "rendered")
        for index, plan in enumerate(plans):
            folder_name = plan["folder"]
            record = {"album": plan["album"], "videos": sorted(plan["videos"]),
                      "status": "held", "reason": None}
            data = (work / "rendered" / f"{index}.jpg").read_bytes()
            info = _inspect_album(library, folder_name, generated, {})
            if info["art"] in {"local", "indexed"}:
                record.update(status="existing_local" if info["art"] == "local"
                              else "existing_indexed")
                if info["front"]:
                    record["cover"] = info["front"].name
                    record["sha256"] = _digest(info["front"])
                plan["result"] = record
                continue
            if info["art"] == "generated" and info["front"] is not None:
                record.update(status="existing_generated", cover=info["front"].name,
                              sha256=_digest(info["front"]))
                plan["result"] = record
                continue
            if info["art"] is not None:
                record["reason"] = info["reason"] or "existing_artwork_not_cover"
                plan["result"] = record
                continue
            try:
                path = _install_generated(info, data)
            except (OSError, RuntimeError, ValueError) as error:
                record["reason"] = type(error).__name__
                plan["result"] = record
                continue
            if path is None:
                info = _inspect_album(library, folder_name, generated, {})
                if info["art"] in {"local", "generated"} and info["front"] is not None:
                    record.update(status="existing_local" if info["art"] == "local"
                                  else "existing_generated",
                                  cover=info["front"].name, sha256=_digest(info["front"]))
                else:
                    record["reason"] = info["reason"] or "folder_artwork_conflict"
                plan["result"] = record
                continue
            digest = _digest(path)
            generated[folder_name] = {"file": "folder.jpg", "sha256": digest}
            write_json(generated_path, generated)
            record.update(status="installed_generated", cover="folder.jpg", sha256=digest)
            plan["result"] = record
            _save_entry(cache, cache_path, folder_name, {
                "evidence": plan["evidence"], "status": "generated",
                "official": plan["official"], "release_id": plan["release_id"],
                "release_group": plan["release_group"], "file": "folder.jpg",
                "sha256": digest,
            })
    return plans


def prepare_release_artwork(state, media, metadata, pending, official_limit, indexed_covers=()):
    """Prepare exact-release covers for staged music before publication.

    Only staged videos with a title, album and credited artist are planned. An
    explicit MusicBrainz release ID, or one unique release verified by album,
    credited artist and complete tracklist, is required before official art is
    installed. Otherwise an existing reviewed cover is retained and a marked
    generated cover is used. Call this without holding state/publish.lock; a
    concurrent run returns status "busy" instead of waiting.
    """
    try:
        limit = max(0, int(official_limit or 0))
    except (TypeError, ValueError):
        return {"status": "error", "error": "official_limit must be an integer",
                "albums": {}, "held": {}, "official_lookups": 0, "official_remaining": 0}
    state = Path(state)
    media = Path(media)
    try:
        state.mkdir(parents=True, mode=0o700, exist_ok=True)
        with (state / "publish.lock").open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return _empty_result("busy", limit)
            return _prepare_locked(state, media, metadata, pending, limit, indexed_covers)
    except (OSError, RuntimeError, ValueError) as error:
        return _empty_result("error", limit, error=str(error))


def _prepare_locked(state, media, metadata, pending, limit, indexed_covers):
    metadata = metadata or {}
    media = media.resolve(strict=True)
    library_path = media / "music"
    if library_path.is_symlink() or not library_path.is_dir():
        raise ValueError("The Music directory must be a real directory")
    library = library_path.resolve(strict=True)
    if library != library_path:
        raise ValueError("The Music directory must not be a symlink")
    indexed = {str(path).replace("\\", "/").rstrip("/")
               for path in indexed_covers or ()
               if str(path).startswith("/media/music/")}
    pending = list(dict.fromkeys(str(video) for video in pending or ()))
    groups, held = _plan_release_groups(metadata, pending)
    existing_names = {}
    for entry in library.iterdir():
        existing_names.setdefault(entry.name.casefold(), entry.name)
    for folder_name, group in groups.items():
        existing = existing_names.get(folder_name.casefold())
        if existing is not None and existing != folder_name:
            group["case_conflict"] = True
    cache_path = state / "release-artwork.json"
    generated_path = state / "generated-artwork.json"
    cache = _read_json(cache_path)
    generated = _read_json(generated_path)
    albums = {}
    plans = []
    lookups = 0
    remaining = limit
    stopped = False
    failures = 0

    def lookup_priority(folder_name):
        entry = cache.get(folder_name)
        retry = (isinstance(entry, dict)
                 and entry.get("official") in {"deferred", "provider_stopped",
                                               "provider_error", "cover_error"})
        return (1 if retry else 0, folder_name)

    for folder_name in sorted(groups, key=lookup_priority):
        group = groups[folder_name]
        record = {"album": group["album"], "videos": sorted(group["videos"]),
                  "status": "held"}
        info = _inspect_album(library, folder_name, generated, indexed)
        structural = None
        if group["case_conflict"]:
            structural = "album_folder_case_conflict"
        elif info["art"] == "unsafe":
            structural = info["reason"] or "unsafe_album_path"
        elif group["album_conflict"]:
            structural = "album_label_conflict"
        elif group["artist_conflict"]:
            structural = "album_artist_conflict"
        elif group["release_id_conflict"]:
            structural = "conflicting_release_ids"
        elif not group["valid"]:
            structural = next(iter(group["invalid"].values()), "needs_verified_metadata")
        elif info["art"] == "other_images":
            structural = "existing_artwork_not_cover"
        if structural:
            held.update(dict.fromkeys(group["videos"], structural))
            record["reason"] = structural
            albums[folder_name] = record
            continue

        combined = _group_rows(group, info, metadata)
        conflict = next((problem for problem in combined["problems"]
                         if problem in {"album_label_conflict", "album_artist_conflict",
                                        "conflicting_release_ids"}), None)
        if conflict:
            held.update(dict.fromkeys(group["videos"], conflict))
            record["reason"] = conflict
            albums[folder_name] = record
            continue
        if info["art"] in {"local", "indexed"}:
            record["status"] = "existing_local" if info["art"] == "local" else "existing_indexed"
            if info["front"]:
                record["cover"] = info["front"].name
                record["sha256"] = _digest(info["front"])
            held.update(group["invalid"])
            albums[folder_name] = record
            continue

        invalid = group["invalid"]
        unverified = "existing_audio_unverified" in combined["problems"]
        if info["art"] == "generated":
            if invalid or unverified:
                held.update(group["invalid"])
                if unverified:
                    held.update(dict.fromkeys([v for v, _ in group["valid"]],
                                              "existing_audio_unverified"))
                record.update(status="existing_generated", cover=info["front"].name,
                              sha256=_digest(info["front"]))
                if not (invalid or unverified):
                    record["reason"] = None
                albums[folder_name] = record
                continue
        if info["art"] is None and (invalid or unverified):
            held.update(group["invalid"])
            reason = "existing_audio_unverified" if unverified else "incomplete_album_metadata"
            held.update(dict.fromkeys([v for v, _ in group["valid"]], reason))
            record["reason"] = reason
            albums[folder_name] = record
            continue

        tracks = combined["tracks"]
        release_artist = combined["artist"]
        release_id = combined["release_id"]
        evidence = _evidence(combined["album"], release_artist, tracks, release_id)
        cached = _cache_entry(cache, folder_name, evidence)
        official = cached.get("official")
        release_group = cached.get("release_group")
        lookup = True
        if official in TERMINAL_OFFICIAL:
            lookup = False
        elif stopped:
            official = "provider_stopped"
            lookup = False
        elif remaining <= 0:
            official = "deferred"
            lookup = False
        if lookup:
            remaining -= 1
            lookups += 1
            try:
                resolved = artwork.resolve_release(
                    combined["album"], tracks, artist=release_artist or None,
                    release_id=release_id or None, pacer=artwork.PACER,
                )
            except HTTPError as error:
                if error.code == 404:
                    official = "release_mismatch" if release_id else "unmatched"
                else:
                    official = _provider_status(error)
                stopped = stopped or official == "provider_stopped"
                failures += 1
            except (OSError, ValueError, HTTPException,
                    subprocess.SubprocessError) as error:
                official = "provider_error"
                failures += 1
            else:
                official = resolved.get("status", "provider_error")
                release_id = resolved.get("release_id", release_id)
                release_group = resolved.get("release_group", release_group)
                if official == "matched":
                    try:
                        path, digest = _install_official(
                            folder_name, info, release_id, generated, generated_path)
                    except FileExistsError:
                        info = _inspect_album(library, folder_name, generated, indexed)
                        if info["art"] in {"local", "generated"} and info["front"] is not None:
                            record.update(
                                status="existing_local" if info["art"] == "local"
                                else "existing_generated",
                                cover=info["front"].name, sha256=_digest(info["front"]))
                            albums[folder_name] = record
                            continue
                        if info["art"] == "indexed":
                            record["status"] = "existing_indexed"
                            albums[folder_name] = record
                            continue
                        official = "cover_error"
                        failures += 1
                    except HTTPError as error:
                        official = "no_cover" if error.code == 404 \
                            else _provider_status(error)
                        stopped = stopped or official == "provider_stopped"
                        failures += 1
                    except (OSError, RuntimeError, ValueError, HTTPException,
                            subprocess.SubprocessError) as error:
                        official = "cover_error"
                        failures += 1
                    else:
                        record.update(status="installed_official", cover=path.name,
                                      sha256=digest, release_id=release_id,
                                      release_group=release_group)
                        _save_entry(cache, cache_path, folder_name, {
                            "evidence": evidence, "status": "installed",
                            "official": "matched", "release_id": release_id,
                            "release_group": release_group, "file": path.name,
                            "sha256": digest,
                        })
                        albums[folder_name] = record
                        failures = 0
                        continue
                elif official in TERMINAL_OFFICIAL:
                    failures = 0
                else:
                    failures += 1
            if failures >= 3:
                stopped = True
        explicit_mismatch = (official in {"release_mismatch", "invalid_release_id"}
                             and bool(release_id))
        if explicit_mismatch and info["art"] is None:
            held.update(dict.fromkeys([v for v, _ in group["valid"]], official))
            held.update(group["invalid"])
            record["reason"] = official
            _save_entry(cache, cache_path, folder_name, {
                "evidence": evidence, "status": "held", "official": official,
                "release_id": release_id, "release_group": release_group,
                "file": None, "sha256": None,
            })
            albums[folder_name] = record
            continue
        if info["art"] == "generated":
            record.update(status="existing_generated", cover=info["front"].name,
                          sha256=_digest(info["front"]))
            held.update(group["invalid"])
            _save_entry(cache, cache_path, folder_name, {
                "evidence": evidence, "status": "generated", "official": official,
                "release_id": release_id, "release_group": release_group,
                "file": "folder.jpg", "sha256": record["sha256"],
            })
            albums[folder_name] = record
            continue
        plans.append({
            "folder": folder_name, "album": combined["album"], "artist": release_artist,
            "videos": group["videos"], "evidence": evidence, "official": official,
            "release_id": release_id, "release_group": release_group, "result": None,
        })

    if plans:
        try:
            _render_fallback(plans, state, library, generated, generated_path,
                             cache, cache_path)
        except (OSError, RuntimeError, ValueError, HTTPException,
                subprocess.SubprocessError) as error:
            for plan in plans:
                if plan["result"] is None:
                    plan["result"] = {
                        "album": plan["album"], "videos": sorted(plan["videos"]),
                        "status": "held", "reason": type(error).__name__,
                    }
        for plan in plans:
            result = plan["result"] or {
                "album": plan["album"], "videos": sorted(plan["videos"]),
                "status": "held", "reason": "artwork_render_failed",
            }
            result["release_id"] = plan["release_id"]
            result["release_group"] = plan["release_group"]
            if result["status"] == "held":
                held.update(dict.fromkeys(plan["videos"], result["reason"]))
            albums[plan["folder"]] = result

    for record in albums.values():
        record.setdefault("release_id", None)
        record.setdefault("release_group", None)
    return {"status": "ok", "albums": albums, "held": held, "official_lookups": lookups,
            "official_remaining": remaining}


def fill_artwork(api, state, media, tracks, wanted, metadata, official_limit):
    result = {"installed": 0, "verified": 0}
    albums = {track["AlbumId"] for track in tracks if track.get("Path") in wanted and track.get("AlbumId")}
    if not albums:
        return result
    library = (media / "music").resolve(strict=True)
    def missing_albums():
        return [row for row in api.music("MusicAlbum") if row["Id"] in albums
                and row.get("Path", "").startswith("/media/music/") and not row.get("ImageTags", {}).get("Primary")]

    with tempfile.TemporaryDirectory(prefix="music-cover-", dir=state) as staging:
        work = Path(staging)
        missing = missing_albums()
        if missing and official_limit:
            meta = work / "metadata.json"
            write_json(meta, metadata)
            folders = [arg for row in missing for arg in ("--folder", row["Path"].removeprefix("/media/music/"))]
            task = subprocess.run([sys.executable, str(SCRIPTS / "music-artwork.py"), "--metadata-json", str(meta),
                                   "--state", str(state), "--media", str(media), "--limit", str(official_limit),
                                   *folders], check=False)
            result["catalog_exit"] = task.returncode
        record = state / "generated-artwork.json"
        with (state / "publish.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            provenance = json.loads(record.read_text()) if record.exists() else {}
            group = defaultdict(set)
            for track in tracks:
                if track.get("AlbumId") in albums:
                    group[track["AlbumId"]].add(((track.get("Artists") or [""])[0]).split(";")[0].strip())
            plan = []
            targets = {}
            generated_cover = import_module("music-artwork").generated_cover
            for row in missing_albums():
                name = row["Path"].removeprefix("/media/music/")
                folder = (library / name).resolve(strict=True)
                if folder != library / name or library not in folder.parents:
                    raise ValueError("Album folder is outside Music")
                images = [file for file in folder.iterdir() if file.suffix.casefold() in IMAGE_EXTENSIONS]
                if images:
                    path = folder / "cover.jpg"
                    local = path if path.is_file() else generated_cover(folder, provenance.get(name, {}))
                    if local:
                        targets[row["Id"]] = sha256(local.read_bytes()).hexdigest()
                    continue
                review = name == "Needs metadata review"
                credits = group[row["Id"]]
                artist = next(iter(credits)) if len(credits) == 1 else ""
                plan.append({"key": name, "title": "Tracks in review" if review else row["Name"],
                             "artist": "RELEASE DETAILS PENDING" if review else artist, "review": review, "id": row["Id"]})
            if plan:
                write_json(work / "plan.json", plan)
                render(work / "plan.json", work / "rendered")
                for index, row in enumerate(plan):
                    data = (work / "rendered" / f"{index}.jpg").read_bytes()
                    if not (data.startswith(b"\xff\xd8\xff") and data.endswith(b"\xff\xd9")):
                        raise ValueError("Renderer returned an invalid JPEG")
                    folder = library / row["key"]
                    if any(file.suffix.casefold() in IMAGE_EXTENSIONS for file in folder.iterdir()):
                        continue
                    digest = sha256(data).hexdigest()
                    provenance[row["key"]] = {"file": "folder.jpg", "sha256": digest}
                    write_json(record, provenance)
                    with tempfile.NamedTemporaryFile(dir=folder, suffix=".tmp") as output:
                        output.write(data)
                        output.flush()
                        os.fchmod(output.fileno(), 0o664)
                        os.link(output.name, folder / "folder.jpg")
                    targets[row["id"]] = digest
                    result["installed"] += 1
        for id in targets:
            api.request(f"/Items/{id}/Refresh", "POST", metadataRefreshMode="None", imageRefreshMode="FullRefresh")
        for _ in range(12):
            for id in list(targets):
                try:
                    image = api.request(f"/Items/{id}/Images/Primary")
                except HTTPError as error:
                    if error.code != 404:
                        raise
                    continue
                if sha256(image).hexdigest() == targets[id]:
                    result["verified"] += 1
                    del targets[id]
            if not targets:
                break
            time.sleep(5)
        result["pending_refresh"] = len(targets)
    return result
