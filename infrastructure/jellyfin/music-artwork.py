#!/usr/bin/env python3
"""Install verified MusicBrainz release-group covers for published Takeout music."""

import argparse
from collections import defaultdict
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
from urllib.parse import urlencode
from urllib.request import Request, urlopen

USER_AGENT = "HomelabMusicCatalog/1.0 (https://l3b.cc.cd)"


def key(value):
    return "".join(c for c in unicodedata.normalize("NFKC", value).casefold() if c.isalnum())


def soundtrack_title(value):
    return re.sub(r"\s*[\[(]original (motion picture )?soundtrack[\])]\s*$", "", value, flags=re.I)


def phrase(value):
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def fetch(url, limit):
    with urlopen(Request(url, headers={"User-Agent": USER_AGENT}), timeout=18) as response:
        data = response.read(limit + 1)
        if len(data) > limit:
            raise ValueError("Response exceeds size limit")
        return data


def release_group(album, tracks):
    query = "release:" + phrase(soundtrack_title(album)) + " AND (" + " OR ".join(
        "(recording:" + phrase(title) + " AND artist:" + phrase(artist) + ")"
        for title, artist in sorted(tracks)
    ) + ")"
    params = urlencode({"query": query, "limit": min(40, max(8, 3 * len(tracks))), "fmt": "json"})
    results = json.loads(fetch("https://musicbrainz.org/ws/2/recording?" + params, 8_000_000))
    groups = defaultdict(set)
    for recording in results["recordings"]:
        title = key(recording["title"])
        artists = {
            key(name)
            for credit in recording.get("artist-credit", [])
            for name in (credit["name"], credit["artist"]["name"])
        }
        matches = {(song, artist) for song, artist in tracks if key(song) == title and key(artist) in artists}
        if matches:
            for release in recording.get("releases", []):
                group = release.get("release-group")
                if group and key(soundtrack_title(album)) in {
                    key(soundtrack_title(release["title"])), key(soundtrack_title(group["title"]))
                }:
                    groups[group["id"]].update(matches)
    complete = [group for group, matches in groups.items() if matches == tracks]
    return complete[0] if len(complete) == 1 and len(groups) == 1 else None


def install_cover(folder, url):
    data = fetch(url, 8_000_000)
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
        last_query = 0.0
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
            evidence = {"album": album, "tracks": sorted(map(list, tracks))}
            if (not args.retry_unmatched and cache.get(name, {}).get("evidence") == evidence
                    and cache[name]["status"] in {"unmatched", "no_cover"}):
                continue
            if args.limit is not None and queried >= args.limit:
                break
            queried += 1
            status = "unmatched"
            group = None
            try:
                time.sleep(max(0, last_query + 2 - time.monotonic()))
                last_query = time.monotonic()
                group = release_group(album, tracks)
                if group:
                    try:
                        install_cover(folder, "https://coverartarchive.org/release-group/" + group + "/front-500")
                    except HTTPError as error:
                        if error.code != 404:
                            raise
                        status = "no_cover"
                    else:
                        if fallback and generated_cover(folder, provenance) == fallback:
                            fallback.unlink()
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
            cache[name] = {"evidence": evidence, "status": status, "release_group": group}
            temp = cache_path.with_suffix(".tmp")
            temp.write_text(json.dumps(cache, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            temp.replace(cache_path)
            print(f"{queried}: {name}: {status}", flush=True)
            if failures >= 4:
                raise SystemExit("Stopped after four consecutive artwork provider or validation errors")
        print(f"Queried {queried} album folders", flush=True)


if __name__ == "__main__":
    main()
