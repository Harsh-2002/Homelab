#!/usr/bin/env python3
"""Plan and stage YouTube Music downloads from a Google Takeout archive."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import csv
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import fcntl
import io
import json
from pathlib import Path
import re
import subprocess
import tarfile
import threading
import time
import unicodedata
import zipfile

from music_ssh_proxy import add_proxy_args, proxy_options, ssh_proxy


MUSIC_PLAYLISTS = {
    "100 Greatest Movie Songs", "BEST OF EDM by EC HD", "Best Indian Lofi Hits",
    "Dance Top Hits", "F1 - Official Movie Soundtrack Playlist", "Favorite Songs",
    "Favourite Songs", "Gaming by Spinnin_ Records", "Hindi songs (best of 2000-2026)",
    "Liked from Radio",
}
AUDIO = {".aac", ".flac", ".m4a", ".mp3", ".ogg", ".opus", ".wav", ".webm"}
VIDEO_ID = re.compile(r"[A-Za-z0-9_-]{11}")
BACKOFF = re.compile(
    r"\b429\b|\b403\b|rate.limit|too many requests|not a bot|captcha|sign in to confirm",
    re.IGNORECASE,
)


def archive_members(path, select):
    """Yield only requested regular archive members, without extracting to disk."""
    if zipfile.is_zipfile(path):
        with zipfile.ZipFile(path) as archive:
            for entry in archive.infolist():
                if not entry.is_dir() and select(entry.filename):
                    with archive.open(entry) as stream:
                        yield entry.filename, stream
        return
    with tarfile.open(path, "r|*") as archive:
        for entry in archive:
            if entry.isfile() and select(entry.name):
                with archive.extractfile(entry) as stream:
                    yield entry.name, stream


def read_takeout(path, allow_empty=False):
    songs = {}
    playlists = {}
    unresolved = {}
    def wanted(name):
        return (name.endswith("/music library songs.csv")
                or ("/playlists/" in name and name.endswith("-videos.csv")))

    for name, file in archive_members(path, wanted):
        filename = Path(name).name
        reader = csv.DictReader(io.StringIO(file.read().decode("utf-8-sig"), newline=""))
        if "Video ID" not in (reader.fieldnames or ()):
            raise ValueError(f"{filename} has no Video ID column")
        rows = [row for row in reader if any(row.values())]
        ids = [row["Video ID"] if VIDEO_ID.fullmatch(row.get("Video ID") or "") else None for row in rows]
        if missing := ids.count(None):
            unresolved[filename] = missing
        if filename == "music library songs.csv":
            for video, row in zip(ids, rows):
                if video:
                    songs[video] = row
        else:
            title = filename.removesuffix("-videos.csv")
            if title in playlists and playlists[title] != ids:
                raise ValueError(f"Conflicting Takeout playlist: {title}")
            playlists[title] = ids
    if not songs and not playlists and not allow_empty:
        raise ValueError("No YouTube Music library or playlists found in this archive")
    return songs, playlists, unresolved


def normalize(value):
    return "".join(ch for ch in unicodedata.normalize("NFKC", value).casefold() if ch.isalnum())


def unavailable_videos(state):
    log = state / "downloads.jsonl"
    if not log.exists():
        return set()
    latest = {}
    with log.open(encoding="utf-8") as entries:
        for line in entries:
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue  # Interrupted writes can leave a partial last record.
            if isinstance(row, dict) and row.get("id") and row.get("status"):
                latest[row["id"]] = row["status"]
    return {video for video, status in latest.items() if status == "video_unavailable"}


def inventory(songs, playlists, library, state, included):
    cached = {file.stem for file in (state / "audio").iterdir() if file.suffix in {".webm", ".m4a"}}
    manifest = state / "published.json"
    published = set()
    if manifest.is_file():
        resolved_library = library.resolve()
        for video, row in json.loads(manifest.read_text()).items():
            path = Path(row["path"])
            if path.is_relative_to("/media/music"):
                local = (resolved_library / path.relative_to("/media/music")).resolve()
                if local.is_relative_to(resolved_library) and local.is_file():
                    published.add(video)
    owned = {
        (normalize(file.parent.name), normalize(re.sub(r"^\d+\s*[-.]\s*", "", file.stem)))
        for file in library.rglob("*") if file.is_file() and file.suffix.lower() in AUDIO
    }
    music_ids = dict.fromkeys(songs)
    for name, entries in playlists.items():
        if name in MUSIC_PLAYLISTS or name in included:
            music_ids.update(dict.fromkeys(video for video in entries if video))
    candidates = set(songs) | {video for entries in playlists.values() for video in entries if video}
    tracks = {}
    for video in sorted(candidates):
        song = songs.get(video, {})
        title = song.get("Song Title") or ""
        album = song.get("Album Title") or ""
        album_key = normalize(album.removesuffix(" (Original Motion Picture Soundtrack)"))
        if video in cached:
            status = "staged"
        elif video in published:
            status = "published"
        elif (album_key, normalize(title)) in owned:
            status = "local_album_title_match"
        elif video in music_ids:
            status = "queued"
        else:
            status = "classification_needed"
        tracks[video] = {"title": title, "album": album, "status": status}
    return {"playlists": playlists, "tracks": tracks}


def pause_youtube(state, stderr):
    retry_after = re.search(r"retry-after\s*:\s*([^\r\n]+)", stderr, re.I)
    deadline = time.time()
    if retry_after:
        value = retry_after[1].strip()
        try:
            deadline = time.time() + int(value) if value.isdecimal() else parsedate_to_datetime(value).timestamp()
        except (ValueError, TypeError, OverflowError):
            deadline = time.time()
    pause = state / "youtube-paused"
    existing = float(pause.read_text().strip() or 0) if pause.exists() else 0
    tmp = pause.with_suffix(".tmp")
    tmp.write_text(str(max(existing, deadline)) + "\n")
    tmp.replace(pause)


def download(videos, state, jobs, yt_dlp, proxy=None, cookies=None, js_runtimes="node"):
    blocked = threading.Event()
    pause_lock = threading.Lock()
    network_args, network_env = proxy_options(proxy)

    def run(video):
        if blocked.is_set():
            return "paused"
        command = [
            yt_dlp, "--ignore-config", *network_args, "--no-playlist", "--no-progress", "--no-overwrites",
            *(["--cookies", str(cookies)] if cookies else []),
            *(["--js-runtimes", js_runtimes] if js_runtimes else []),
            "--format", "bestaudio[ext~='^(webm|m4a)$']",
            "--socket-timeout", "20", "--retries", "0", "--extractor-retries", "0",
            "--fragment-retries", "0", "--abort-on-unavailable-fragments",
            "--sleep-requests", "1", "--sleep-interval", "5", "--max-sleep-interval", "10",
            "--paths", str(state / "audio"), "--output", "%(id)s.%(ext)s",
            "--print", "after_move:filepath", "--",
            "https://www.youtube.com/watch?v=" + video,
        ]
        try:
            process = subprocess.run(command, capture_output=True, text=True, timeout=600, env=network_env)
        except subprocess.TimeoutExpired:
            return "timeout"
        if BACKOFF.search(process.stderr):
            blocked.set()
            with pause_lock:
                pause_youtube(state, process.stderr)
            return "source_blocked"
        if process.returncode == 0 and any(
            (state / "audio" / (video + suffix)).is_file() for suffix in (".webm", ".m4a")
        ):
            return "staged"
        if "requested format is not available" in process.stderr.casefold():
            return "audio_format_unavailable"
        if re.search(r"video unavailable|private video|has been removed", process.stderr, re.IGNORECASE):
            return "video_unavailable"
        return "failed"

    with ThreadPoolExecutor(max_workers=jobs) as pool:
        for video, result in zip(videos, pool.map(run, videos)):
            if result != "paused":
                print(f"{video}: {result}", flush=True)
                yield video, result


def acquire(videos, state, jobs, yt_dlp, resume=False, ssh_host=None, known_hosts=None,
            cookies=None, js_runtimes="node"):
    """Return download outcomes, respecting any persistent block across invocations."""
    pause = state / "youtube-paused"
    if pause.exists():
        if not resume:
            return {}
        if jobs != 1 or len(videos) > 1:
            raise ValueError("A paused source can only be probed with one worker and one track")
        retry_at = float(pause.read_text().strip() or 0)
        if time.time() < retry_at:
            raise ValueError(f"YouTube Retry-After has not elapsed: {datetime.fromtimestamp(retry_at, timezone.utc)}")
    outcomes = {}
    if not videos:
        return outcomes
    with ssh_proxy(ssh_host, known_hosts) as proxy, (state / "downloads.jsonl").open(
        "a", encoding="utf-8", buffering=1,
    ) as log:
        for video, status in download(videos, state, jobs, yt_dlp, proxy, cookies, js_runtimes):
            outcomes[video] = status
            log.write(json.dumps({"id": video, "status": status}) + "\n")
    if resume and "staged" in outcomes.values():
        pause.unlink(missing_ok=True)
    return outcomes


def save(state, report):
    temporary = state / "inventory.json.tmp"
    temporary.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(state / "inventory.json")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("takeout", type=Path)
    parser.add_argument("--state", type=Path, default=Path("/data/apps/music"))
    parser.add_argument("--library", type=Path, default=Path("/data/apps/smb/music"))
    parser.add_argument("--download", action="store_true", help="Acquire queued music; otherwise only inventory.")
    parser.add_argument("--jobs", type=int, choices=(1, 2), default=2)
    parser.add_argument("--limit", type=int, help="Optional maximum number of queued videos for a trial.")
    parser.add_argument("--music-playlist", action="append", default=[],
                        help="Include an additional confirmed music playlist by its Takeout name.")
    parser.add_argument("--resume", action="store_true", help="Probe a paused source with one track, then stop.")
    parser.add_argument("--retry-unavailable", action="store_true", help="Recheck previously unavailable video IDs.")
    parser.add_argument("--yt-dlp", default="yt-dlp")
    parser.add_argument("--cookies", type=Path,
                        help="Netscape cookie file for yt-dlp; its contents are never read by this script")
    parser.add_argument("--js-runtimes", default="node",
                        help="yt-dlp JavaScript runtime for YouTube challenges; empty omits the flag")
    add_proxy_args(parser)
    args = parser.parse_args()
    if args.limit is not None and args.limit < 1:
        parser.error("--limit must be positive")
    if args.resume and (not args.download or args.jobs != 1 or args.limit != 1):
        parser.error("--resume requires --download --jobs 1 --limit 1")
    if args.ssh_known_hosts and not args.ssh_proxy:
        parser.error("--ssh-known-hosts requires --ssh-proxy")
    if args.download and args.cookies and not args.cookies.is_file():
        parser.error("--cookies must point to an existing file")
    state = args.state.resolve()
    state.mkdir(mode=0o700, parents=True, exist_ok=True)
    (state / "audio").mkdir(mode=0o700, exist_ok=True)
    pause = state / "youtube-paused"
    with (state / "run.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        songs, playlists, unresolved = read_takeout(args.takeout)
        unknown = set(args.music_playlist) - playlists.keys()
        if unknown:
            parser.error("Playlists not found: " + ", ".join(sorted(unknown)))
        report = inventory(songs, playlists, args.library, state, args.music_playlist)
        if not args.retry_unavailable:
            for video in unavailable_videos(state):
                if report["tracks"].get(video, {}).get("status") == "queued":
                    report["tracks"][video]["status"] = "video_unavailable"
        report["unresolved_id_rows"] = unresolved
        save(state, report)
        tracks = report["tracks"]
        counts = {status: sum(item["status"] == status for item in tracks.values())
                  for status in sorted({item["status"] for item in tracks.values()})}
        print(f"{len(playlists)} playlists; {len(tracks)} unique video IDs; {counts}", flush=True)
        if not args.download:
            return
        if pause.exists() and not args.resume:
            raise SystemExit("YouTube is paused. Resume only after the source block clears.")
        videos = [video for video in songs if tracks[video]["status"] == "queued"]
        videos.extend(video for video, item in tracks.items()
                      if video not in songs and item["status"] == "queued")
        try:
            outcomes = acquire(videos[:args.limit], state, args.jobs, args.yt_dlp, args.resume,
                               args.ssh_proxy, args.ssh_known_hosts, args.cookies, args.js_runtimes)
        except (ValueError, OSError, subprocess.SubprocessError) as error:
            raise SystemExit(str(error)) from None
        for video, status in outcomes.items():
            tracks[video]["status"] = status
        save(state, report)
        if pause.exists():
            if "source_blocked" in outcomes.values():
                raise SystemExit("YouTube restricted the request; the queue paused.")
            raise SystemExit("The probe staged no audio; the existing YouTube pause remains.")


if __name__ == "__main__":
    main()
