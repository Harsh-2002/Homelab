#!/usr/bin/env python3
"""Plan and stage YouTube Music downloads from a Google Takeout archive."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import csv
import fcntl
import io
import json
from pathlib import Path
import re
import subprocess
import tarfile
import threading
import unicodedata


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


def read_takeout(path):
    songs = {}
    playlists = {}
    unresolved = {}
    with tarfile.open(path, "r|gz") as archive:
        for member in archive:
            filename = Path(member.name).name
            is_library = member.name.endswith("/music (library and uploads)/music library songs.csv")
            is_playlist = "/playlists/" in member.name and filename.endswith("-videos.csv")
            if not member.isfile() or not (is_library or is_playlist):
                continue
            with archive.extractfile(member) as file:
                reader = csv.DictReader(io.StringIO(file.read().decode("utf-8-sig"), newline=""))
                rows = [row for row in reader if any(row.values())]
            records = [row for row in rows if VIDEO_ID.fullmatch(row.get("Video ID") or "")]
            if len(records) != len(rows):
                unresolved[filename] = len(rows) - len(records)
            if is_library:
                songs.update((row["Video ID"], row) for row in records)
            else:
                playlists[filename.removesuffix("-videos.csv")] = [row["Video ID"] for row in records]
    if not songs and not playlists:
        raise ValueError("No YouTube Music library or playlists found in this archive")
    return songs, playlists, unresolved


def normalize(value):
    return "".join(ch for ch in unicodedata.normalize("NFKC", value).casefold() if ch.isalnum())


def inventory(songs, playlists, library, state, included):
    cached = {file.stem for file in (state / "audio").iterdir() if file.suffix in AUDIO}
    owned = {
        (normalize(file.parent.name), normalize(re.sub(r"^\d+\s*[-.]\s*", "", file.stem)))
        for file in library.rglob("*") if file.is_file() and file.suffix.lower() in AUDIO
    }
    music_ids = dict.fromkeys(songs)
    for name, entries in playlists.items():
        if name in MUSIC_PLAYLISTS or name in included:
            music_ids.update(dict.fromkeys(entries))
    candidates = set(songs) | {video for entries in playlists.values() for video in entries}
    tracks = {}
    for video in sorted(candidates):
        song = songs.get(video, {})
        title = song.get("Song Title") or ""
        album = song.get("Album Title") or ""
        album_key = normalize(album.removesuffix(" (Original Motion Picture Soundtrack)"))
        if (album_key, normalize(title)) in owned:
            status = "local_album_title_match"
        elif video in cached:
            status = "staged"
        elif video in music_ids:
            status = "queued"
        else:
            status = "classification_needed"
        tracks[video] = {"title": title, "album": album, "status": status}
    return {"playlists": playlists, "tracks": tracks}


def download(videos, state, jobs, yt_dlp):
    blocked = threading.Event()

    def run(video):
        if blocked.is_set():
            return "paused"
        command = [
            yt_dlp, "--ignore-config", "--no-playlist", "--no-progress", "--no-overwrites",
            "--js-runtimes", "node", "--format", "bestaudio",
            "--socket-timeout", "20", "--retries", "0", "--extractor-retries", "0",
            "--fragment-retries", "0", "--abort-on-unavailable-fragments",
            "--sleep-requests", "1", "--sleep-interval", "5", "--max-sleep-interval", "10",
            "--paths", str(state / "audio"), "--output", "%(id)s.%(ext)s",
            "--print", "after_move:filepath", "--",
            "https://www.youtube.com/watch?v=" + video,
        ]
        try:
            process = subprocess.run(command, capture_output=True, text=True, timeout=600)
        except subprocess.TimeoutExpired:
            return "timeout"
        if BACKOFF.search(process.stderr):
            blocked.set()
            (state / "youtube-paused").touch()
            return "source_blocked"
        if process.returncode == 0 and any(
            (state / "audio" / (video + suffix)).is_file() for suffix in AUDIO
        ):
            return "staged"
        return "failed"

    with ThreadPoolExecutor(max_workers=jobs) as pool:
        for video, result in zip(videos, pool.map(run, videos)):
            if result != "paused":
                print(f"{video}: {result}", flush=True)
                yield video, result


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
    parser.add_argument("--resume", action="store_true", help="Clear the source pause before a new run.")
    parser.add_argument("--yt-dlp", default="yt-dlp")
    args = parser.parse_args()
    if args.limit is not None and args.limit < 1:
        parser.error("--limit must be positive")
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
        report["unresolved_id_rows"] = unresolved
        save(state, report)
        tracks = report["tracks"]
        counts = {status: sum(item["status"] == status for item in tracks.values())
                  for status in sorted({item["status"] for item in tracks.values()})}
        print(f"{len(playlists)} playlists; {len(tracks)} unique video IDs; {counts}", flush=True)
        if not args.download:
            return
        if args.resume:
            pause.unlink(missing_ok=True)
        if pause.exists():
            raise SystemExit("YouTube is paused. Resume only after the source block clears.")
        videos = [video for video in songs if tracks[video]["status"] == "queued"]
        videos.extend(video for video, item in tracks.items()
                      if video not in songs and item["status"] == "queued")
        with (state / "downloads.jsonl").open("a", encoding="utf-8", buffering=1) as log:
            for video, status in download(videos[:args.limit], state, args.jobs, args.yt_dlp):
                tracks[video]["status"] = status
                log.write(json.dumps({"id": video, "status": status}) + "\n")
        save(state, report)
        if pause.exists():
            raise SystemExit("YouTube restricted the request; the queue paused.")


if __name__ == "__main__":
    main()
