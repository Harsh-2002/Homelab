#!/usr/bin/env python3
"""Publish staged Takeout audio to the existing Jellyfin Music filesystem."""

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import fcntl
from importlib import import_module
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from urllib.parse import urlsplit


VIDEO_ID = re.compile(r"[A-Za-z0-9_-]{11}")
MUSICBRAINZ_RELEASE_ID = re.compile(
    r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
)
DURATION_TOLERANCE_SECONDS = 4.0
COVER_STEMS = {"cover", "folder", "front"}
IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp"}
READY_STATES = {
    "ready", "ok", "verified", "prepared", "available", "covered", "installed", "complete",
    "existing_local", "existing_indexed", "existing_generated",
    "installed_official", "installed_generated",
}


def music_metadata(path):
    return import_module("music-sync").read_takeout(path)[0]


def safe_name(name):
    cleaned = re.sub(r'[\x00-\x1f/\\:*?"<>|]', "-", name).strip(" .")
    return cleaned.encode("utf-8")[:200].decode("utf-8", errors="ignore").rstrip(" .") or "Unknown"


def audio_hash(ffmpeg, input_path, stream=None):
    return subprocess.check_output(
        [*ffmpeg, "-i", input_path, "-map", "0:a:0", "-c", "copy", "-f", "hash", "-"],
        stdin=stream, timeout=30,
    )


def parse_progress_duration(payload):
    """Return the largest completed output time reported by ffmpeg -progress."""
    if not payload:
        return None
    if isinstance(payload, bytes):
        payload = payload.decode("utf-8", errors="replace")
    seconds = None
    for line in payload.splitlines():
        key, separator, value = line.partition("=")
        if not separator:
            continue
        key = key.strip()
        value = value.strip()
        try:
            if key in {"out_time_us", "out_time_ms"}:
                # FFmpeg reports out_time_ms in microseconds for compatibility.
                candidate = int(value) / 1_000_000
            elif key == "out_time":
                hours, minutes, remainder = value.split(":")
                candidate = int(hours) * 3600 + int(minutes) * 60 + float(remainder)
            else:
                continue
        except (TypeError, ValueError):
            continue
        if candidate >= 0 and (seconds is None or candidate > seconds):
            seconds = candidate
    return seconds


def audio_hash_with_duration(ffmpeg, input_path, stream, media, work):
    """Hash one stream and capture its duration in the same FFmpeg pass."""
    handle = tempfile.NamedTemporaryFile(prefix=".hash-", suffix=".tmp", dir=work, delete=False)
    hash_host = Path(handle.name)
    handle.close()
    try:
        hash_host.unlink()
    except OSError:
        pass
    hash_container = "/media/" + hash_host.relative_to(media).as_posix()
    command = [
        *ffmpeg, "-y", "-progress", "pipe:1", "-i", input_path,
        "-map", "0:a:0", "-c", "copy", "-f", "hash", hash_container,
        "-map", "0:a:0", "-c", "copy", "-f", "null", "/dev/null",
    ]
    try:
        result = subprocess.run(command, stdin=stream, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, check=True, timeout=30)
        duration = parse_progress_duration(result.stdout)
        if duration is None:
            raise ValueError("needs_duration_review")
        try:
            digest = hash_host.read_bytes()
        except OSError as error:
            raise ValueError("needs_duration_review") from error
        return digest, duration
    finally:
        try:
            hash_host.unlink()
        except OSError:
            pass


def release_folder(media, metadata):
    if not isinstance(metadata, dict):
        return None
    album = str(metadata.get("Album Title") or "").strip()
    return media / "music" / safe_name(album) if album else None


def album_container_path(media, folder):
    return "/media/" + folder.relative_to(media).as_posix()


def has_local_cover(folder):
    if folder is None or folder.is_symlink() or not folder.is_dir():
        return False
    try:
        files = list(folder.iterdir())
    except OSError:
        return False
    for file in files:
        try:
            if (file.stem.casefold() in COVER_STEMS
                    and file.suffix.casefold() in IMAGE_SUFFIXES
                    and not file.is_symlink() and file.is_file()
                    and file.stat().st_size > 0):
                return True
        except OSError:
            continue
    return False


def has_release_cover(media, folder, indexed_covers):
    return has_local_cover(folder) or (
        folder is not None and album_container_path(media, folder) in indexed_covers
    )


def release_metadata_ready(metadata):
    if not isinstance(metadata, dict):
        return False
    title = str(metadata.get("Song Title") or "").strip()
    album = str(metadata.get("Album Title") or "").strip()
    artists = [value for key, value in metadata.items()
               if key.startswith("Artist Name") and isinstance(value, str) and value.strip()]
    return bool(title and album and artists) and not title.casefold().startswith("youtube - ") \
        and album.casefold() != "needs metadata review"


def reviewed_duration(metadata):
    """Return a reviewed duration if present, or None for an unchanged call."""
    if not isinstance(metadata, dict) or "Expected Duration Seconds" not in metadata:
        return None
    value = metadata["Expected Duration Seconds"]
    if isinstance(value, bool):
        raise ValueError("needs_duration_review")
    try:
        duration = float(value)
    except (TypeError, ValueError, OverflowError) as error:
        raise ValueError("needs_duration_review") from error
    if not math.isfinite(duration) or not 1 <= duration <= 14400:
        raise ValueError("needs_duration_review")
    return duration


def duration_mismatch(expected, actual):
    return actual is None or not math.isfinite(actual) \
        or abs(actual - expected) > DURATION_TOLERANCE_SECONDS


def stable_reason(value, default):
    if not isinstance(value, str):
        return default
    slug = re.sub(r"[^a-z0-9]+", "_", value.casefold()).strip("_")
    return slug[:64] if slug else default


def json_safe(value):
    if isinstance(value, dict):
        return {str(key): json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [json_safe(item) for item in value]
    if isinstance(value, Path):
        return str(value)
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return str(value)


def artwork_status(value, default="needs_album_artwork"):
    if isinstance(value, bool):
        return (True, None) if value else (False, default)
    if isinstance(value, str):
        slug = stable_reason(value, "")
        if slug in READY_STATES:
            return True, None
        return False, slug or default
    if isinstance(value, dict):
        reason = value.get("reason") or value.get("hold") or value.get("error")
        for field in ("ready", "verified", "covered"):
            if isinstance(value.get(field), bool):
                if value[field]:
                    return True, None
                return False, stable_reason(reason, default)
        status = value.get("status") or value.get("state")
        if isinstance(status, str):
            slug = stable_reason(status, "")
            if slug in READY_STATES:
                return True, None
            if slug:
                return False, stable_reason(reason or status, default)
        if reason:
            return False, stable_reason(reason, default)
    return None


def album_keys(value):
    text = str(value).strip().replace("\\", "/")
    if not text:
        return set()
    stripped = text.removeprefix("/media/").removeprefix("media/").removeprefix("./")
    keys = {text.casefold().strip("/"), stripped.casefold().strip("/")}
    name = Path(stripped).name
    if name:
        keys.add(name.casefold())
    if stripped.startswith("music/"):
        keys.add(stripped[6:].casefold())
    return {key for key in keys if key}


def video_album_keys(media, metadata):
    folder = release_folder(media, metadata)
    if folder is None:
        return []
    relative = folder.relative_to(media).as_posix()
    return [
        folder.name.casefold(),
        relative.casefold(),
        ("/media/" + relative).casefold(),
        ("music/" + folder.name).casefold(),
    ]


def normalise_artwork_outcome(outcome, candidates, media, metadata, covered):
    """Map a flexible helper result onto ready videos and stable hold reasons."""
    if not isinstance(outcome, dict):
        raise ValueError("Artwork helper outcome is not an object")
    candidates = set(candidates)
    video_ready, video_hold = set(), {}
    album_ready, album_hold = set(), {}

    def record(key, value):
        decision = artwork_status(value)
        if decision is None:
            return
        ready, reason = decision
        if key in candidates:
            if ready:
                video_ready.add(key)
            else:
                video_hold[key] = reason
            return
        for album in album_keys(key):
            if ready:
                album_ready.add(album)
            else:
                album_hold[album] = reason

    def record_hold(key, value):
        if isinstance(value, dict):
            value = (value.get("reason") or value.get("hold") or value.get("error")
                     or value.get("status"))
        slug = stable_reason(value, "")
        reason = "artwork_held" if slug in READY_STATES else (slug or "needs_album_artwork")
        if key in candidates:
            video_hold[key] = reason
            return
        for album in album_keys(key):
            album_hold[album] = reason

    albums = outcome.get("albums")
    if isinstance(albums, dict):
        for key, value in albums.items():
            if isinstance(value, dict):
                videos = value.get("videos")
                if isinstance(videos, (list, tuple, set, frozenset)):
                    for video in videos:
                        if video in candidates:
                            record(video, value)
            record(key, value)
    for field in ("videos", "releases", "tracks"):
        mapping = outcome.get(field)
        if isinstance(mapping, dict):
            for key, value in mapping.items():
                record(key, value)
    for field in ("ready", "ready_videos", "publishable", "prepared"):
        value = outcome.get(field)
        if isinstance(value, dict):
            for key, item in value.items():
                record(key, True if item is None else item)
        elif isinstance(value, (list, tuple, set, frozenset)):
            for item in value:
                record(item, True)
    for field in ("holds", "hold", "held", "blocked", "failures"):
        mapping = outcome.get(field)
        if isinstance(mapping, dict):
            for key, reason in mapping.items():
                record_hold(key, reason)

    for video in candidates:
        if video in video_hold:
            continue
        for key in video_album_keys(media, metadata.get(video, {})):
            if key in album_hold:
                video_hold[video] = album_hold[key]
                break
            if key in album_ready:
                video_ready.add(video)
                break

    status = stable_reason(outcome.get("status") or outcome.get("state") or "", "")
    fatal = bool(outcome.get("error") or outcome.get("fatal")) or status in {
        "failed", "error", "blocked", "unavailable", "busy",
    }
    fallback = "artwork_preflight_busy" if status == "busy" else (
        "artwork_preflight_failed" if fatal else "needs_album_artwork"
    )
    ready, holds = set(), {}
    for video in candidates:
        if video in video_hold:
            holds[video] = video_hold[video]
        elif video in video_ready:
            if covered(video):
                ready.add(video)
            else:
                holds[video] = "artwork_not_verified"
        elif covered(video):
            ready.add(video)
        else:
            holds[video] = fallback
    details = {"status": "failed" if fatal else "prepared"}
    if status:
        details["helper_status"] = status
    if status == "busy":
        details["error"] = "artwork preflight is busy"
    for key in ("installed", "verified", "pending_refresh",
                "official_lookups", "official_remaining"):
        if isinstance(outcome.get(key), int) and not isinstance(outcome.get(key), bool):
            details[key] = outcome[key]
    if isinstance(outcome.get("albums"), dict):
        details["albums"] = json_safe(outcome["albums"])
    if outcome.get("error"):
        details["error"] = str(outcome["error"])[:500]
    holds = {video: holds[video] for video in sorted(holds)}
    return ready, holds, details


def preflight_artwork(state, media, metadata, candidates, official_limit,
                      indexed_covers=(), skip_artwork=False):
    """Prepare release artwork before any staged audio becomes visible.

    The helper receives only videos whose album has neither a local cover nor an
    indexed Jellyfin Primary image. A video is publishable only when a local
    cover (cover/folder/front) or an indexed album path is actually present.
    """
    candidates = set(candidates)
    indexed_covers = {str(path).rstrip("/") for path in indexed_covers}

    def covered(video):
        folder = release_folder(media, metadata.get(video, {}))
        return has_release_cover(media, folder, indexed_covers)

    already = {video for video in candidates if covered(video)}
    report = {
        "candidates": sorted(candidates),
        "already_covered": sorted(already),
        "requested": sorted(candidates),
        "ready": sorted(already),
        "holds": {},
        "official_limit": official_limit,
    }
    if not candidates:
        report["status"] = "nothing_pending"
        return set(), {}, report
    if skip_artwork:
        report["status"] = "skipped"
        report["reason"] = "--skip-artwork"
        report["requested"] = sorted(candidates - already)
        holds = {video: "needs_album_artwork" for video in sorted(candidates - already)}
        report["holds"] = holds
        return already, holds, report

    module = import_module("music_pipeline_art")
    prepare = getattr(module, "prepare_release_artwork", None)
    if prepare is None:
        holds = {video: "needs_album_artwork" for video in sorted(candidates - already)}
        report.update({"status": "failed", "holds": holds,
                       "error": "prepare_release_artwork is not available"})
        return already, holds, report
    try:
        outcome = prepare(state, media, metadata, sorted(candidates), official_limit,
                          indexed_covers=indexed_covers)
        ready, holds, details = normalise_artwork_outcome(
            outcome, candidates, media, metadata, covered)
    except Exception as error:
        recovered = {video for video in candidates if covered(video)}
        holds = {video: "artwork_preflight_failed" for video in sorted(candidates - recovered)}
        report.update({"status": "failed", "holds": holds,
                       "ready": sorted(recovered),
                       "error": f"{type(error).__name__}: {error}"[:500]})
        return recovered, holds, report
    report.update(details)
    report["ready"] = sorted(ready)
    report["holds"] = holds
    return ready, holds, report


def _no_duplicate_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON key {key!r}")
        result[key] = value
    return result


def _reviewed_text(value, field, video, limit=300, number=False):
    if number and isinstance(value, int) and not isinstance(value, bool):
        value = str(value)
    if not isinstance(value, str):
        raise ValueError(f"{video}: {field} must be text")
    text = value.strip()
    if not text:
        raise ValueError(f"{video}: {field} must not be empty")
    if len(text) > limit:
        raise ValueError(f"{video}: {field} is too long")
    if any(ord(char) < 32 or ord(char) == 127 for char in text):
        raise ValueError(f"{video}: {field} contains control characters")
    if number and (not text.isdigit() or int(text) < 1):
        raise ValueError(f"{video}: {field} must be a positive integer")
    return text


def load_reviewed_metadata(path):
    """Validate a scoped evidence file of authoritative release metadata."""
    path = Path(path)
    try:
        if path.stat().st_size > 1_000_000:
            raise ValueError("Reviewed metadata file is too large")
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as error:
        raise ValueError(f"Could not read reviewed metadata: {error}") from error
    try:
        payload = json.loads(text, object_pairs_hook=_no_duplicate_keys)
    except json.JSONDecodeError as error:
        raise ValueError(f"Reviewed metadata is not valid JSON: {error}") from error
    except ValueError as error:
        raise ValueError(f"Reviewed metadata is not valid: {error}") from error
    if not isinstance(payload, dict) or not payload:
        raise ValueError("Reviewed metadata must be a non-empty object keyed by video ID")
    entries = {}
    for video, entry in payload.items():
        if not isinstance(video, str) or not VIDEO_ID.fullmatch(video):
            raise ValueError(f"Invalid video ID in reviewed metadata: {video!r}")
        if not isinstance(entry, dict) or set(entry) != {"source", "metadata"}:
            raise ValueError(f"{video}: expected exactly source and metadata")
        source = entry["source"]
        if not isinstance(source, str) or len(source) > 2048:
            raise ValueError(f"{video}: source must be an HTTPS URL")
        try:
            parts = urlsplit(source)
            hostname = parts.hostname
        except ValueError as error:
            raise ValueError(f"{video}: invalid source URL") from error
        if parts.scheme.lower() != "https" or not hostname \
                or parts.username is not None or parts.password is not None:
            raise ValueError(f"{video}: source must be an authoritative HTTPS URL")
        raw = entry["metadata"]
        if not isinstance(raw, dict) or not raw:
            raise ValueError(f"{video}: metadata must be a non-empty object")
        artist_fields = {}
        for key in raw:
            if key.startswith("Artist Name "):
                suffix = key[len("Artist Name "):]
                if not suffix.isdigit() or not 1 <= int(suffix) <= 20 \
                        or key != f"Artist Name {int(suffix)}":
                    raise ValueError(f"{video}: invalid artist field {key}")
                artist_fields[int(suffix)] = key
        known = {"Song Title", "Album Title", "Album Artist", "ISRC",
                 "Track Number", "Disc Number", "MusicBrainz Release ID",
                 "Expected Duration Seconds"}
        unknown = sorted(set(raw) - known - set(artist_fields.values()))
        if unknown:
            raise ValueError(f"{video}: unsupported metadata fields: {', '.join(unknown)}")
        if sorted(artist_fields) != list(range(1, len(artist_fields) + 1)):
            raise ValueError(f"{video}: artist credits must be numbered contiguously from 1")
        if not artist_fields:
            raise ValueError(f"{video}: metadata needs an artist credit")
        cleaned = {}
        for field in ("Song Title", "Album Title"):
            if field not in raw:
                raise ValueError(f"{video}: metadata needs {field}")
            cleaned[field] = _reviewed_text(raw[field], field, video)
        if "Album Artist" in raw:
            cleaned["Album Artist"] = _reviewed_text(raw["Album Artist"], "Album Artist", video)
        if "ISRC" in raw:
            cleaned["ISRC"] = _reviewed_text(raw["ISRC"], "ISRC", video, 32)
        if "MusicBrainz Release ID" in raw:
            release_id = _reviewed_text(
                raw["MusicBrainz Release ID"], "MusicBrainz Release ID", video, 36)
            if not MUSICBRAINZ_RELEASE_ID.fullmatch(release_id):
                raise ValueError(
                    f"{video}: MusicBrainz Release ID must be a canonical UUID")
            cleaned["MusicBrainz Release ID"] = release_id.casefold()
        if "Expected Duration Seconds" in raw:
            value = raw["Expected Duration Seconds"]
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ValueError(f"{video}: Expected Duration Seconds must be numeric")
            try:
                duration = float(value)
            except (TypeError, ValueError, OverflowError) as error:
                raise ValueError(
                    f"{video}: Expected Duration Seconds must be between 1 and 14400"
                ) from error
            if not math.isfinite(duration) or not 1 <= duration <= 14400:
                raise ValueError(
                    f"{video}: Expected Duration Seconds must be between 1 and 14400")
            cleaned["Expected Duration Seconds"] = duration
        for field in ("Track Number", "Disc Number"):
            if field in raw:
                cleaned[field] = _reviewed_text(raw[field], field, video, 3, number=True)
        for index in sorted(artist_fields):
            field = artist_fields[index]
            cleaned[field] = _reviewed_text(raw[field], field, video)
        if cleaned["Song Title"].casefold().startswith("youtube - ") \
                or cleaned["Album Title"].casefold() == "needs metadata review":
            raise ValueError(f"{video}: metadata still needs release review")
        entries[video] = {"source": source, "metadata": cleaned}
    return entries


def apply_reviewed_metadata(metadata, entries, staged, published=(), known=None):
    """Merge reviewed metadata only into staged, not-yet-published tracks."""
    staged = set(staged)
    published = set(published)
    known = set(known) if known is not None else None
    report = {"entries": len(entries), "applied": [], "skipped": {}, "sources": {}}
    for video in sorted(entries):
        entry = entries[video]
        if video in published:
            report["skipped"][video] = "already_published_unchanged"
            continue
        if known is not None and video not in known:
            report["skipped"][video] = "not_in_import"
            continue
        if video not in staged:
            report["skipped"][video] = "not_staged"
            continue
        base = metadata.get(video) or {}
        reviewed = entry["metadata"]
        merged = dict(base)
        artists = [key for key in reviewed if key.startswith("Artist Name ")]
        if "MusicBrainz Release ID" in reviewed:
            for key in list(merged):
                normalized = re.sub(r"[^a-z0-9]", "", str(key).casefold())
                if normalized in {"musicbrainzreleaseid", "musicbrainzalbumid"}:
                    del merged[key]
        for key, value in reviewed.items():
            if not key.startswith("Artist Name "):
                merged[key] = value
        if artists:
            for key in list(merged):
                if key.startswith("Artist Name "):
                    del merged[key]
            for key in artists:
                merged[key] = reviewed[key]
        metadata[video] = merged
        report["applied"].append(video)
        report["sources"][video] = entry["source"]
    return report


def publish(state, media, metadata, selected, jobs=4, failures=None, indexed_covers=(),
            official_limit=8, skip_artwork=False, artwork_report=None):
    media = media.resolve(strict=True)
    library = media / "music"
    if not library.is_dir():
        raise ValueError("The Music directory must already exist")
    if isinstance(official_limit, bool) or not isinstance(official_limit, int) \
            or not 0 <= official_limit <= 25:
        raise ValueError("official_limit must be between 0 and 25")
    indexed_covers = {str(path).rstrip("/") for path in indexed_covers}
    sources = sorted(
        path for path in (state / "audio").iterdir()
        if path.suffix in {".webm", ".m4a"} and path.stem in selected
    )
    ambiguous = {video for video, count in Counter(path.stem for path in sources).items() if count > 1}
    if ambiguous:
        if failures is None:
            raise ValueError("More than one staged format for a selected video; choose one original")
        failures.update(dict.fromkeys(sorted(ambiguous), "multiple_staged_formats"))
        sources = [path for path in sources if path.stem not in ambiguous]
    ffmpeg = ["docker", "exec", "-i", "jellyfin", "/usr/lib/jellyfin-ffmpeg/ffmpeg",
              "-nostdin", "-hide_banner", "-loglevel", "error", "-xerror"]

    manifest = state / "published.json"
    early_previous = json.loads(manifest.read_text()) if manifest.exists() else {}
    new_videos = {source.stem for source in sources if source.stem not in early_previous}
    metadata_ready = {video for video in new_videos
                      if release_metadata_ready(metadata.get(video, {}))}
    invalid_metadata = new_videos - metadata_ready
    if invalid_metadata:
        if failures is None:
            raise ValueError("needs_verified_metadata")
        failures.update({video: "needs_verified_metadata" for video in sorted(invalid_metadata)})
        sources = [source for source in sources if source.stem not in invalid_metadata]
    ready, holds, preflight = preflight_artwork(
        state, media, metadata, metadata_ready, official_limit, indexed_covers, skip_artwork)
    if holds:
        if failures is None:
            raise ValueError(next(iter(holds.values())))
        failures.update(holds)
        sources = [source for source in sources if source.stem not in holds]
    if artwork_report is not None:
        artwork_report.clear()
        artwork_report.update(preflight)
    if preflight.get("helper_status") == "busy":
        if failures is None:
            raise ValueError("artwork_preflight_busy")
        busy = {video: "artwork_preflight_busy" for video in sorted(metadata_ready)}
        failures.update(busy)
        if artwork_report is not None:
            artwork_report["holds"] = busy
            artwork_report["ready"] = []
        return early_previous

    with (state / "publish.lock").open("a") as lock, tempfile.TemporaryDirectory(
        prefix=".music-publish-", dir=media
    ) as temporary:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        work = Path(temporary)
        work.chmod(0o2775)
        previous = json.loads(manifest.read_text()) if manifest.exists() else {}

        def signature(video):
            row = metadata.get(video, {})
            return tuple((row.get(key) or "").strip() for key in ("Album Title", "Song Title", "Artist Name 1"))

        def prepare(source):
            video = source.stem
            if not import_module("music-sync").VIDEO_ID.fullmatch(video):
                raise ValueError(f"Invalid staged video ID: {video}")
            expected = reviewed_duration(metadata.get(video, {}))

            def probe(input_path, stream=None):
                if expected is None:
                    return audio_hash(ffmpeg, input_path, stream), None
                return audio_hash_with_duration(ffmpeg, input_path, stream, media, work)

            if video in previous:
                row = previous[video]
                path = (media / Path(row["path"]).relative_to("/media")).resolve(strict=True)
                with source.open("rb") as stream:
                    original_hash, source_duration = probe("pipe:0", stream)
                if library not in path.parents:
                    raise ValueError(f"Published path or audio does not match staging: {video}")
                existing_hash, existing_duration = probe(row["path"])
                if existing_hash != original_hash:
                    raise ValueError(f"Published path or audio does not match staging: {video}")
                if expected is not None and (
                        duration_mismatch(expected, source_duration)
                        or duration_mismatch(expected, existing_duration)):
                    raise ValueError("needs_duration_review")
                return video, path, None, row["needs_metadata_review"], original_hash
            meta = metadata.get(video, {})
            title = (meta.get("Song Title") or "").strip()
            album = (meta.get("Album Title") or "").strip()
            artists = [value.strip() for key, value in meta.items() if key.startswith("Artist Name") and value and value.strip()]
            if not (title and album and artists) or title.casefold().startswith("youtube - ") \
                    or album.casefold() == "needs metadata review":
                raise ValueError("needs_verified_metadata")
            folder = release_folder(media, meta)
            if folder is None:
                raise ValueError("needs_verified_metadata")
            if folder.resolve() != folder:
                raise ValueError("Album folder must not be a symlink")
            if not has_release_cover(media, folder, indexed_covers):
                raise ValueError("needs_album_artwork")
            with source.open("rb") as stream:
                original_hash, source_duration = probe("pipe:0", stream)
            if expected is not None and duration_mismatch(expected, source_duration):
                raise ValueError("needs_duration_review")
            suffix = ".opus" if source.suffix == ".webm" else ".m4a"
            destination = folder / (safe_name(title) + f" [{video}]" + suffix)
            candidate = work / (video + suffix)
            if destination.exists():
                destination_hash, destination_duration = probe(
                    "/media/" + str(destination.relative_to(media)))
                if original_hash != destination_hash:
                    raise ValueError(f"Existing file has different audio: {video}")
                if expected is not None and duration_mismatch(expected, destination_duration):
                    raise ValueError("needs_duration_review")
                return video, destination, None, False, original_hash
            container_path = "/media/" + str(candidate.relative_to(media))
            tags = ["-metadata", f"title={title}", "-metadata", f"album={album}"]
            if artists:
                tags.extend(["-metadata", "artist=" + "; ".join(artists)])
            for key, field in (("Album Artist", "album_artist"), ("ISRC", "ISRC"),
                               ("Track Number", "track"), ("Disc Number", "disc")):
                if meta.get(key):
                    tags.extend(["-metadata", f"{field}={meta[key]}"])
            with source.open("rb") as stream:
                subprocess.run(
                    [*ffmpeg, "-i", "pipe:0", "-map", "0:a:0", "-map_metadata", "-1",
                     "-c:a", "copy", *tags, "-n", container_path],
                    stdin=stream, check=True, timeout=45,
                )
            candidate_hash, candidate_duration = probe(container_path)
            if candidate_hash != original_hash:
                raise ValueError(f"Audio hash mismatch: {video}")
            if expected is not None and duration_mismatch(expected, candidate_duration):
                raise ValueError("needs_duration_review")
            candidate.chmod(0o664)
            return video, destination, candidate, False, original_hash

        # Verify every file before making it visible to Jellyfin.
        with ThreadPoolExecutor(max_workers=jobs) as pool:
            tasks = [(source, pool.submit(prepare, source)) for source in sources]
            prepared = []
            for source, task in tasks:
                try:
                    prepared.append(task.result())
                except (OSError, ValueError, subprocess.SubprocessError) as error:
                    if failures is None:
                        raise
                    reason = str(error)
                    failures[source.stem] = reason if reason in {
                        "needs_verified_metadata", "needs_album_artwork",
                        "needs_duration_review",
                    } else type(error).__name__
        published = previous.copy()
        known = {}
        signatures = {signature(video) for video, *_ in prepared if video not in previous}
        for video, row in previous.items():
            match = signature(video)
            if all(match) and match in signatures and not row["needs_metadata_review"]:
                path = (media / Path(row["path"]).relative_to("/media")).resolve(strict=True)
                if library not in path.parents:
                    raise ValueError("Previously published audio is outside Music")
                known[match, path.suffix, audio_hash(ffmpeg, row["path"])] = path
        for video, destination, candidate, needs_review, checksum in prepared:
            key = (signature(video), destination.suffix, checksum)
            if candidate:
                if not needs_review and key in known:
                    destination = known[key]
                else:
                    destination.parent.mkdir(mode=0o775, exist_ok=True)
                    os.link(candidate, destination)
            if not needs_review:
                known[key] = destination
            published.setdefault(video, {"path": "/media/" + str(destination.relative_to(media)),
                                         "needs_metadata_review": needs_review})
        tmp = state / "published.json.tmp"
        tmp.write_text(json.dumps(published, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        tmp.replace(manifest)
        return published


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("takeout", type=Path)
    parser.add_argument("--state", type=Path, default=Path("/data/apps/music"))
    parser.add_argument("--media", type=Path, default=Path("/data/apps/smb"))
    parser.add_argument("--skip-artwork", action="store_true", help="Do not prepare covers this run")
    parser.add_argument("--official-limit", type=int, default=8,
                        help="Maximum official artwork lookups on touched blank albums")
    parser.add_argument("--reviewed-metadata", type=Path,
                        help="Optional JSON evidence file: per-video HTTPS source and verified release metadata")
    args = parser.parse_args()
    if not 0 <= args.official_limit <= 25:
        parser.error("--official-limit must be 0–25")
    try:
        report = json.loads((args.state / "inventory.json").read_text())
        selected = {video for video, row in report["tracks"].items() if row["status"] == "staged"}
        metadata = music_metadata(args.takeout)
        manifest_file = args.state / "published.json"
        manifest = json.loads(manifest_file.read_text()) if manifest_file.exists() else {}
        reviewed = load_reviewed_metadata(args.reviewed_metadata) if args.reviewed_metadata else {}
        reviewed_report = apply_reviewed_metadata(
            metadata, reviewed, selected, set(manifest), known=set(metadata) | selected)
        failures = {}
        artwork = {}
        published = publish(args.state, args.media, metadata, selected, failures=failures,
                            official_limit=args.official_limit,
                            skip_artwork=args.skip_artwork, artwork_report=artwork)
    except (ValueError, OSError, subprocess.SubprocessError) as error:
        sys.exit(str(error))
    print(f"Manifest contains {len(published)} verified video IDs; "
          f"{sum(row['needs_metadata_review'] for row in published.values())} need metadata review")
    if reviewed:
        print(f"Reviewed metadata: {len(reviewed_report['applied'])} applied; "
              f"{len(reviewed_report['skipped'])} not applied")
        for video, status in sorted(reviewed_report["skipped"].items()):
            print(f"  {video}: {status}")
    print(f"Artwork preflight: {artwork.get('status')}; "
          f"{len(artwork.get('ready', []))} ready, {len(artwork.get('holds', {}))} held")
    if artwork.get("error"):
        print(f"  {artwork['error']}")
    if failures:
        print(f"Held in staging: {dict(Counter(failures.values()))}")
        for video, reason in sorted(failures.items()):
            print(f"  {video}: {reason}")


if __name__ == "__main__":
    main()
