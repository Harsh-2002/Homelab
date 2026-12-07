#!/usr/bin/env python3
"""Install verified MusicBrainz release covers for published Takeout music."""

import argparse
from collections import Counter, defaultdict
import fcntl
from hashlib import sha256
from http.client import HTTPException
from importlib import import_module
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import time
import unicodedata
from urllib.error import HTTPError
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen

USER_AGENT = "HomelabMusicCatalog/1.0 (https://l3b.cc.cd)"
RELEASE_ID = re.compile(
    r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
)
RELEASE_ID_KEYS = {"musicbrainzreleaseid", "musicbrainzalbumid"}
MAX_RELEASE_CANDIDATES = 6
NEGATIVE_STATUS = {
    "unmatched", "no_cover", "ambiguous_release", "release_mismatch",
    "invalid_release_id", "conflicting_release_ids", "metadata_incomplete",
}


class Pacer:
    """Pace MusicBrainz and Cover Art Archive requests from one process."""

    def __init__(self, interval=1.1):
        self.interval = interval
        self.last = 0.0

    def wait(self):
        delay = self.last + self.interval - time.monotonic()
        if delay > 0:
            time.sleep(delay)
        self.last = time.monotonic()


PACER = Pacer()


def key(value):
    return "".join(c for c in unicodedata.normalize("NFKC", value).casefold() if c.isalnum())


def soundtrack_title(value):
    return re.sub(r"\s*[\[(]original (motion picture )?soundtrack[\])]\s*$", "", value, flags=re.I)


def phrase(value):
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def fetch(url, limit, pacer=None):
    if pacer:
        pacer.wait()
    with urlopen(Request(url, headers={"User-Agent": USER_AGENT}), timeout=18) as response:
        data = response.read(limit + 1)
        if len(data) > limit:
            raise ValueError("Response exceeds size limit")
        return data


def credit_keys(credit):
    names = set()
    for item in credit or []:
        if item.get("name"):
            names.add(key(item["name"]))
        artist = item.get("artist") or {}
        if artist.get("name"):
            names.add(key(artist["name"]))
    return names


def metadata_release_id(rows):
    """Return one explicit MusicBrainz release ID, never a release-group ID."""
    found = set()
    for row in rows:
        if not isinstance(row, dict):
            continue
        for name, value in row.items():
            if (isinstance(name, str) and key(name) in RELEASE_ID_KEYS
                    and isinstance(value, str) and value.strip()):
                found.add(value.strip().casefold())
    if not found:
        return None, None
    if len(found) > 1:
        return None, "conflicting_release_ids"
    release = found.pop()
    if not RELEASE_ID.fullmatch(release):
        return None, "invalid_release_id"
    return release, None


def normalize_tracks(tracks):
    normalized = []
    for title, artist in tracks:
        title_key, artist_key = key(title or ""), key(artist or "")
        if not title_key or not artist_key:
            return None
        normalized.append((title_key, artist_key))
    return normalized or None


def title_matches(album, release_title, group_title):
    wanted = key(soundtrack_title(album or ""))
    if not wanted:
        return False
    if key(soundtrack_title(release_title or "")) != wanted:
        return False
    return not group_title or key(soundtrack_title(group_title)) == wanted


def fetch_release(release_id, pacer=None):
    url = ("https://musicbrainz.org/ws/2/release/" + quote(release_id)
           + "?inc=recordings+artist-credits+release-groups&fmt=json")
    return json.loads(fetch(url, 20_000_000, pacer or PACER))


def search_release_candidates(album, tracks, pacer=None):
    unique = list(dict.fromkeys(tracks))
    query = "release:" + phrase(soundtrack_title(album)) + " AND (" + " OR ".join(
        "(recording:" + phrase(title) + " AND artist:" + phrase(artist) + ")"
        for title, artist in unique
    ) + ")"
    params = urlencode({"query": query, "limit": min(40, max(8, 3 * len(unique))), "fmt": "json"})
    results = json.loads(fetch("https://musicbrainz.org/ws/2/recording?" + params,
                               8_000_000, pacer or PACER))
    candidates = {}
    for recording in results.get("recordings", []):
        title = key(recording.get("title") or "")
        artists = credit_keys(recording.get("artist-credit"))
        matches = {pair for pair in unique if pair[0] == title and pair[1] in artists}
        if not matches:
            continue
        for release in recording.get("releases", []):
            group = release.get("release-group") or {}
            if not title_matches(album, release.get("title"), group.get("title")):
                continue
            release_id = (release.get("id") or "").casefold()
            if not RELEASE_ID.fullmatch(release_id):
                continue
            row = candidates.setdefault(release_id, {"group": group.get("id"), "matches": set()})
            row["matches"].update(matches)
            if group.get("id"):
                row["group"] = group["id"]
    wanted = set(unique)
    return {release_id: row["group"] for release_id, row in candidates.items()
            if row["matches"] == wanted}


def verify_release(payload, album, tracks, artist):
    group = payload.get("release-group") or {}
    if not title_matches(album, payload.get("title"), group.get("title")):
        return False
    wanted_artist = key(artist or "")
    if not wanted_artist or wanted_artist not in credit_keys(payload.get("artist-credit")):
        return False
    remaining = Counter(tracks)
    for medium in payload.get("media") or []:
        for track in medium.get("tracks") or []:
            recording = track.get("recording") or {}
            titles = {key(track.get("title") or ""), key(recording.get("title") or "")}
            artists = credit_keys(track.get("artist-credit")) | credit_keys(
                recording.get("artist-credit"))
            matches = [pair for pair in remaining if pair[0] in titles and pair[1] in artists]
            if not matches:
                return False
            remaining[matches[0]] -= 1
            if remaining[matches[0]] <= 0:
                del remaining[matches[0]]
    return not remaining


def resolve_release(album, tracks, artist=None, release_id=None, pacer=None):
    """Resolve one exact MusicBrainz release using title, credits and tracklist."""
    normalized = normalize_tracks(tracks)
    if not normalized:
        return {"status": "metadata_incomplete"}
    artists = {pair[1] for pair in normalized}
    release_artist = (artist or "").strip()
    if not release_artist:
        if len(artists) != 1:
            return {"status": "metadata_incomplete"}
        release_artist = next(iter(artists))
    if release_id:
        release_id = release_id.strip().casefold()
        if not RELEASE_ID.fullmatch(release_id):
            return {"status": "invalid_release_id"}
        payload = fetch_release(release_id, pacer)
        if not verify_release(payload, album, normalized, release_artist):
            return {"status": "release_mismatch", "release_id": release_id}
        return {"status": "matched", "release_id": release_id,
                "release_group": (payload.get("release-group") or {}).get("id"),
                "release": payload.get("title")}
    candidates = search_release_candidates(album, normalized, pacer)
    if not candidates:
        return {"status": "unmatched"}
    if len(candidates) > MAX_RELEASE_CANDIDATES:
        return {"status": "ambiguous_release", "candidates": sorted(candidates)}
    verified = []
    for candidate in sorted(candidates):
        try:
            payload = fetch_release(candidate, pacer)
        except HTTPError as error:
            if error.code == 404:
                continue
            raise
        if verify_release(payload, album, normalized, release_artist):
            verified.append((candidate, (payload.get("release-group") or {}).get("id"),
                             payload.get("title")))
    if len(verified) == 1:
        release_id, group, release = verified[0]
        return {"status": "matched", "release_id": release_id, "release_group": group,
                "release": release}
    if verified:
        return {"status": "ambiguous_release", "release_ids": [row[0] for row in verified]}
    return {"status": "release_mismatch"}


def release_group(album, tracks):
    """Compatibility helper: return the group only for one verified release."""
    result = resolve_release(album, tracks)
    return result.get("release_group") if result.get("status") == "matched" else None


def cover_url(release_id):
    return "https://coverartarchive.org/release/" + quote(release_id) + "/front-500"


def install_cover(folder, url, pacer=None):
    data = fetch(url, 8_000_000, pacer or PACER)
    if not data.startswith(b"\xff\xd8\xff"):
        raise ValueError("Front image is not JPEG")
    subprocess.run(
        ["docker", "exec", "-i", "jellyfin", "/usr/lib/jellyfin-ffmpeg/ffmpeg", "-nostdin",
         "-hide_banner", "-loglevel", "error", "-xerror", "-i", "pipe:0", "-frames:v", "1",
         "-f", "null", "-"],
        input=data, check=True, timeout=20,
    )
    # A hidden temporary file is never indexed as artwork. Link without overwriting.
    with tempfile.NamedTemporaryFile(prefix=".music-artwork-", suffix=".tmp", dir=folder) as output:
        output.write(data)
        output.flush()
        os.fchmod(output.fileno(), 0o664)
        os.link(output.name, folder / "cover.jpg")
    return folder / "cover.jpg"


def generated_cover(folder, recorded):
    path = folder / "folder.jpg"
    if (recorded.get("file") == path.name and path.is_file() and not path.is_symlink()
            and sha256(path.read_bytes()).hexdigest() == recorded.get("sha256")):
        return path
    return None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("takeout", nargs="?", type=Path)
    parser.add_argument("--metadata-json", type=Path, help="Merged video metadata from the monthly import")
    parser.add_argument("--folder", action="append", default=[], help="Limit lookup to this Music-relative folder")
    parser.add_argument("--state", type=Path, default=Path("/data/apps/music"))
    parser.add_argument("--media", type=Path, default=Path("/data/apps/smb"))
    parser.add_argument("--limit", type=int, help="Maximum number of album folders to query this run")
    parser.add_argument("--retry-unmatched", action="store_true", help="Recheck folders without a verified cover")
    args = parser.parse_args()
    if args.limit is not None and args.limit < 1:
        parser.error("--limit must be positive")
    if bool(args.takeout) == bool(args.metadata_json):
        parser.error("Supply either a Takeout archive or --metadata-json")
    metadata = (json.loads(args.metadata_json.read_text()) if args.metadata_json
                else import_module("music-publish").music_metadata(args.takeout))
    media = args.media.resolve(strict=True)
    library = (media / "music").resolve(strict=True)

    with (args.state / "publish.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        manifest = json.loads((args.state / "published.json").read_text())
        folders = defaultdict(list)
        for video, row in manifest.items():
            relative = Path(row["path"]).relative_to("/media")
            path = (media / relative).resolve(strict=True)
            if library not in path.parents:
                raise ValueError("Published audio is outside Music")
            folders[path.parent].append((path, metadata.get(video, {})))
        cache_path = args.state / "artwork.json"
        cache = json.loads(cache_path.read_text()) if cache_path.exists() else {}
        generated_path = args.state / "generated-artwork.json"
        generated = json.loads(generated_path.read_text()) if generated_path.exists() else {}
        queried = 0
        failures = 0
        for folder, entries in sorted(folders.items(), key=lambda item: (-len(item[1]), item[0])):
            name = str(folder.relative_to(library))
            if args.folder and name not in args.folder:
                continue
            files = list(folder.iterdir())
            provenance = generated.get(name, {})
            fallback = generated_cover(folder, provenance)
            if any(p != fallback and p.stem.casefold() in {"cover", "folder", "front", "poster", "default", "jacket"}
                   and p.suffix.casefold() in {".jpg", ".jpeg", ".png", ".webp"} for p in files):
                continue
            paths = {path for path, _ in entries}
            audio_suffixes = {".opus", ".ogg", ".m4a", ".flac", ".wav", ".mp3", ".aac", ".wma"}
            if any(p.suffix.casefold() in audio_suffixes and p not in paths for p in files):
                continue
            rows = [row for _, row in entries]
            albums = {(row.get("Album Title") or "").strip() for row in rows}
            tracks = {
                ((row.get("Song Title") or "").strip(),
                 next((v.strip() for k, v in row.items() if k.startswith("Artist Name") and v and v.strip()), ""))
                for row in rows
            }
            if len(albums) != 1 or not next(iter(albums)) or any(not all(track) for track in tracks):
                continue
            album, = albums
            artists = {artist for _, artist in tracks}
            artist = next(iter(artists)) if len(artists) == 1 else ""
            explicit, id_error = metadata_release_id(rows)
            evidence = {"album": album, "artist": artist,
                        "tracks": sorted(map(list, tracks)), "release_id": explicit or ""}
            if (not args.retry_unmatched and cache.get(name, {}).get("evidence") == evidence
                    and cache[name]["status"] in NEGATIVE_STATUS):
                continue
            if args.limit is not None and queried >= args.limit:
                break
            queried += 1
            status = "unmatched"
            release_id = None
            group = None
            try:
                if id_error:
                    status = id_error
                else:
                    resolved = resolve_release(album, tracks, artist=artist or None,
                                               release_id=explicit, pacer=PACER)
                    status = resolved["status"]
                    release_id = resolved.get("release_id")
                    group = resolved.get("release_group")
                if status == "matched":
                    try:
                        install_cover(folder, cover_url(release_id), pacer=PACER)
                    except HTTPError as error:
                        if error.code != 404:
                            raise
                        status = "no_cover"
                    else:
                        if fallback and generated_cover(folder, provenance) == fallback:
                            fallback.unlink()
                            generated.pop(name, None)
                            generated_path.write_text(
                                json.dumps(generated, ensure_ascii=False, indent=2) + "\n",
                                encoding="utf-8")
                        status = "matched"
                failures = 0
            except HTTPError as error:
                retry_after = error.headers.get("Retry-After", "")
                if error.code in {403, 429} or (retry_after and not retry_after.isdecimal()):
                    raise SystemExit(f"Artwork provider asked us to stop: HTTP {error.code}; "
                                     f"Retry-After: {retry_after or 'unspecified'}") from None
                status = f"HTTP {error.code}"
                failures += 1
                time.sleep(max(10, int(retry_after or 0)))
            except (ValueError, OSError, HTTPException, subprocess.SubprocessError) as error:
                status = type(error).__name__
                failures += 1
            cache[name] = {"evidence": evidence, "status": status, "release_id": release_id,
                           "release_group": group}
            temp = cache_path.with_suffix(".tmp")
            temp.write_text(json.dumps(cache, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            temp.replace(cache_path)
            print(f"{queried}: {name}: {status}", flush=True)
            if failures >= 4:
                raise SystemExit("Stopped after four consecutive artwork provider or validation errors")
        print(f"Queried {queried} album folders", flush=True)


if __name__ == "__main__":
    main()
