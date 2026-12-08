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
PREMIUM_ONLY = re.compile(r"only available to Music Premium members", re.IGNORECASE)
FALLBACK_REJECT = re.compile(
    r"\b(?:remix|live|cover|instrumental|karaoke|nightcore|sped[\s-]*up|slowed|8d|"
    r"reaction|mashup|tutorial|extended|edit|bootleg|acoustic|demo)\b",
    re.IGNORECASE,
)
FALLBACK_REJECT_CHANNEL = re.compile(
    r"\b(?:karaoke|cover|instrumental|nightcore|sped[\s-]*up|slowed|8d|"
    r"reaction|mashup|tutorial|bootleg)\b",
    re.IGNORECASE,
)
FALLBACK_MIN_SCORE = 9
FALLBACK_DURATION_TOLERANCE = 3.0
FFPROBE = ["docker", "exec", "-i", "jellyfin", "/usr/lib/jellyfin-ffmpeg/ffprobe", "-v", "error"]
WATCH_USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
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


def cleaned(value):
    """Lowercase words separated by spaces, for keyword and channel checks."""
    return " ".join(re.findall(r"[^\W_]+", unicodedata.normalize("NFKC", value or "").casefold()))


def seconds(value):
    if value in (None, ""):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def takeout_credit(song):
    title = (song.get("Song Title") or "").strip()
    artists = []
    for key in (key for key in song if key.startswith("Artist Name")):
        value = (song.get(key) or "").strip()
        if value and value not in artists:
            artists.append(value)
    return title, artists


def is_topic(channel):
    return bool(re.search(r"-\s*topic$", (channel or "").strip(), re.IGNORECASE))


def rejected_keyword(title, candidate_title, artists=()):
    """Return a rejected edit keyword outside the original title and credits."""
    candidate = cleaned(candidate_title)
    for phrase in (cleaned(title), *(cleaned(artist) for artist in artists)):
        if phrase and phrase in candidate:
            candidate = candidate.replace(phrase, " ", 1)
    found = FALLBACK_REJECT.search(candidate)
    return found.group(0) if found else None


def channel_rank(channel, artists):
    """Prefer the credited artist, official/VEVO channels, and Topic last."""
    channel_key = normalize(channel)
    if not channel_key:
        return 0
    if "vevo" in channel_key or re.search(r"\bofficial\b", cleaned(channel)):
        return 3
    if any(normalize(artist) and normalize(artist) == channel_key for artist in artists):
        return 3
    if is_topic(channel):
        return 1
    return 0


def artist_matches(value, artist):
    key = normalize(artist)
    if not key:
        return False
    if len(key) > 1:
        return key in normalize(value)
    return bool(re.search(rf"\b{re.escape(cleaned(artist))}\b", cleaned(value)))


def candidate_score(candidate, title, artists, duration=None):
    """Score an alternate upload; hard rejects keep a wrong recording out."""
    candidate_title = str(candidate.get("title") or "").strip()
    channel = str(candidate.get("uploader") or candidate.get("channel") or "").strip()
    candidate_duration = seconds(candidate.get("duration"))
    title_key = normalize(title)
    title_text = normalize(candidate_title)
    topic = is_topic(channel) or is_topic(str(candidate.get("channel") or ""))
    result = {"score": 0, "eligible": False, "reason": None, "topic": topic,
              "duration_gap": None}
    if channel and (match := FALLBACK_REJECT_CHANNEL.search(cleaned(channel))):
        result["reason"] = "rejected_channel"
        result["keyword"] = match.group(0)
        return result
    if not title_key or title_key not in title_text:
        result["reason"] = "title_mismatch"
        return result
    if keyword := rejected_keyword(title, candidate_title, artists):
        result["reason"] = "rejected_keyword"
        result["keyword"] = keyword
        return result
    if not artists:
        result["reason"] = "artist_missing"
        return result
    artist_title = any(artist_matches(candidate_title, artist) for artist in artists)
    artist_channel = any(artist_matches(channel, artist) for artist in artists)
    if not (artist_title or artist_channel):
        result["reason"] = "artist_mismatch"
        return result
    score = 3
    if title_text == title_key:
        score += 1
    if artist_title:
        score += 1
    if artist_channel:
        score += 2
    score += channel_rank(channel, artists)
    if candidate.get("channel_is_verified") is True:
        score += 2
    if duration is not None and candidate_duration is not None:
        gap = abs(candidate_duration - duration)
        result["duration_gap"] = gap
        if gap > FALLBACK_DURATION_TOLERANCE:
            result["reason"] = "duration_mismatch"
            return result
        score += 3
    if re.search(r"\bofficial\b", cleaned(candidate_title)):
        score += 2
    result["score"] = score
    result["eligible"] = score >= FALLBACK_MIN_SCORE
    if not result["eligible"]:
        result["reason"] = "low_score"
    return result


def choose_candidate(entries, title, artists, duration=None):
    """Pick the best eligible alternate, with Topic-only uploads as last resort."""
    scored = []
    for entry in entries:
        if not isinstance(entry, dict) or not VIDEO_ID.fullmatch(str(entry.get("id") or "")):
            continue
        video_id = str(entry["id"])
        result = candidate_score(entry, title, artists, duration)
        result.update({
            "id": video_id,
            "title": str(entry.get("title") or "").strip(),
            "channel": str(entry.get("channel") or entry.get("uploader") or "").strip(),
            "url": "https://www.youtube.com/watch?v=" + video_id,
            "duration": seconds(entry.get("duration")),
        })
        scored.append(result)
    eligible = [result for result in scored if result["eligible"]]
    pool = [result for result in eligible if not result["topic"]]
    if not pool:
        pool = [result for result in eligible if result["topic"]]

    def preference(result):
        gap = result["duration_gap"]
        return result["score"], gap is not None, -(gap or 0)

    if not pool:
        return None, max(scored, key=lambda result: result["score"], default=None), scored
    chosen = max(pool, key=preference)
    return chosen, chosen, scored


def parse_watch_details(body):
    if not body:
        return None
    text = body.decode("utf-8", errors="replace") if isinstance(body, bytes) else body
    marker = text.find("ytInitialPlayerResponse")
    if marker < 0:
        return None
    start = text.find("{", marker)
    if start < 0:
        return None
    try:
        payload, _ = json.JSONDecoder().raw_decode(text[start:])
    except ValueError:
        return None
    details = payload.get("videoDetails") if isinstance(payload, dict) else None
    if not isinstance(details, dict):
        return None
    return {"title": str(details.get("title") or ""), "author": str(details.get("author") or ""),
            "lengthSeconds": seconds(details.get("lengthSeconds"))}


def watch_details(video, cookies=None, proxy=None, env=None):
    """Read the original watch page for its duration; cookie values are never read."""
    command = [
        "curl", "--silent", "--show-error", "--fail", "--location", "--compressed",
        "--max-time", "20", "--user-agent", WATCH_USER_AGENT,
        *(["--proxy", proxy] if proxy else []),
        *(["--cookie", str(cookies)] if cookies else []),
        "--", "https://www.youtube.com/watch?v=" + video,
    ]
    try:
        response = subprocess.run(command, capture_output=True, timeout=25, env=env)
    except (OSError, subprocess.SubprocessError):
        return None
    if response.returncode:
        return None
    return parse_watch_details(response.stdout)


def probe_duration(path, ffprobe=FFPROBE):
    try:
        with Path(path).open("rb") as stream:
            process = subprocess.run(
                [*ffprobe, "-show_entries", "format=duration",
                 "-of", "default=noprint_wrappers=1:nokey=1", "pipe:0"],
                stdin=stream, capture_output=True, text=True, timeout=60,
            )
    except (OSError, subprocess.SubprocessError):
        return None
    if process.returncode:
        return None
    try:
        return float(process.stdout.strip().splitlines()[-1])
    except (IndexError, ValueError):
        return None


def write_fallback(log, original, alternate=None, url=None, title=None, channel=None,
                   duration=None, score=0, status="needs_review", reason=None):
    row = {"original": original, "alternate": alternate, "url": url, "title": title,
           "channel": channel, "duration": duration, "score": score, "status": status}
    if reason:
        row["reason"] = reason
    log.write(json.dumps(row, ensure_ascii=False) + "\n")


def fallback_statuses(state):
    latest = {}
    path = state / "fallbacks.jsonl"
    if not path.exists():
        return latest
    with path.open(encoding="utf-8") as entries:
        for line in entries:
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue  # Interrupted writes can leave a partial last record.
            if isinstance(row, dict) and row.get("original") and row.get("status"):
                latest[row["original"]] = row["status"]
    return latest


def fallback_reviews(state):
    return {video for video, status in fallback_statuses(state).items() if status == "needs_review"}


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
    return {video for video, status in latest.items()
            if status in {"video_unavailable", "premium_only"}}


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


def download_command(yt_dlp, network_args, state, output, video, cookies=None, js_runtimes="node"):
    return [
        yt_dlp, "--ignore-config", *network_args, "--no-playlist", "--no-progress", "--no-overwrites",
        *(["--cookies", str(cookies)] if cookies else []),
        *(["--js-runtimes", js_runtimes] if js_runtimes else []),
        "--format", "bestaudio[ext~='^(webm|m4a)$']",
        "--socket-timeout", "20", "--retries", "0", "--extractor-retries", "0",
        "--fragment-retries", "0", "--abort-on-unavailable-fragments",
        "--sleep-requests", "1", "--sleep-interval", "5", "--max-sleep-interval", "10",
        "--paths", str(state / "audio"), "--output", output,
        "--print", "after_move:filepath", "--",
        "https://www.youtube.com/watch?v=" + video,
    ]


def download(videos, state, jobs, yt_dlp, proxy=None, cookies=None, js_runtimes="node"):
    blocked = threading.Event()
    pause_lock = threading.Lock()
    network_args, network_env = proxy_options(proxy)

    def run(video):
        if blocked.is_set():
            return "paused"
        command = download_command(yt_dlp, network_args, state, "%(id)s.%(ext)s", video,
                                   cookies, js_runtimes)
        try:
            process = subprocess.run(command, capture_output=True, text=True, timeout=600, env=network_env)
        except subprocess.TimeoutExpired:
            return "timeout"
        if BACKOFF.search(process.stderr):
            blocked.set()
            with pause_lock:
                pause_youtube(state, process.stderr)
            return "source_blocked"
        if PREMIUM_ONLY.search(process.stderr):
            return "premium_only"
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


def fallback_download(candidate, original, state, yt_dlp, network_args, network_env,
                      cookies=None, js_runtimes="node", ffprobe=FFPROBE,
                      original_duration=None):
    """Download one alternate to a hidden temp file, verify it, and rename by original ID."""
    audio = state / "audio"
    prefix = ".fallback-" + candidate["id"]
    for stale in audio.glob(prefix + ".*"):
        if stale.is_file():
            stale.unlink(missing_ok=True)
    command = download_command(yt_dlp, network_args, state, prefix + ".%(ext)s",
                               candidate["id"], cookies, js_runtimes)
    try:
        process = subprocess.run(command, capture_output=True, text=True, timeout=600, env=network_env)
    except subprocess.TimeoutExpired:
        return "download_timeout", None
    except (OSError, subprocess.SubprocessError):
        return "download_failed", None
    if BACKOFF.search(process.stderr):
        pause_youtube(state, process.stderr)
        return "source_blocked", None
    if PREMIUM_ONLY.search(process.stderr):
        return "premium_only", None
    if process.returncode:
        return "download_failed", None
    temporary = next((path for path in (audio / (prefix + ".webm"), audio / (prefix + ".m4a"))
                      if path.is_file()), None)
    if temporary is None:
        return "format_mismatch", None
    probed = probe_duration(temporary, ffprobe)
    if probed is None:
        temporary.unlink(missing_ok=True)
        return "probe_failed", None
    if original_duration is not None and abs(probed - original_duration) > FALLBACK_DURATION_TOLERANCE:
        temporary.unlink(missing_ok=True)
        return "duration_mismatch", probed
    destination = audio / (original + temporary.suffix)
    if destination.exists():
        temporary.unlink(missing_ok=True)
        return "staged", probed
    try:
        temporary.replace(destination)
    except OSError:
        temporary.unlink(missing_ok=True)
        return "rename_failed", probed
    return "staged", probed


def fallback_search(videos, songs, state, yt_dlp, limit=5, ssh_host=None, known_hosts=None,
                    cookies=None, js_runtimes="node", ffprobe=FFPROBE):
    """Search alternates for unavailable IDs, staging only strict official matches."""
    outcomes = {}
    pause = state / "youtube-paused"
    if not videos or limit < 1 or pause.exists():
        return outcomes
    with ssh_proxy(ssh_host, known_hosts) as proxy:
        network_args, network_env = proxy_options(proxy)
        with (state / "fallbacks.jsonl").open("a", encoding="utf-8", buffering=1) as log:
            for video in list(videos)[:limit]:
                if pause.exists():
                    break
                title, artists = takeout_credit(songs.get(video, {}))
                if not title or not artists:
                    write_fallback(log, video, status="needs_review", reason="metadata_missing")
                    outcomes[video] = "needs_review"
                    continue
                details = watch_details(video, cookies, proxy, network_env)
                original_duration = details.get("lengthSeconds") if details else None
                query = " ".join(f"{title} {artists[0]} official audio".split())
                command = [
                    yt_dlp, "--ignore-config", *network_args, "--flat-playlist",
                    "--dump-single-json", "--skip-download", "--socket-timeout", "20",
                    "--retries", "0", "--extractor-retries", "0", "--sleep-requests", "2",
                    *(["--cookies", str(cookies)] if cookies else []),
                    *(["--js-runtimes", js_runtimes] if js_runtimes else []),
                    "--", "ytsearch10:" + query,
                ]
                try:
                    response = subprocess.run(command, capture_output=True, text=True,
                                              timeout=90, env=network_env)
                except subprocess.TimeoutExpired:
                    write_fallback(log, video, status="search_timeout")
                    outcomes[video] = "video_unavailable"
                    continue
                except (OSError, subprocess.SubprocessError):
                    write_fallback(log, video, status="search_failed")
                    outcomes[video] = "video_unavailable"
                    continue
                if BACKOFF.search(response.stderr):
                    pause_youtube(state, response.stderr)
                    write_fallback(log, video, status="source_blocked")
                    outcomes[video] = "source_blocked"
                    break
                if response.returncode:
                    write_fallback(log, video, status="search_failed")
                    outcomes[video] = "video_unavailable"
                    continue
                try:
                    entries = json.loads(response.stdout).get("entries") or []
                except (ValueError, AttributeError):
                    write_fallback(log, video, status="search_failed")
                    outcomes[video] = "video_unavailable"
                    continue
                chosen, top, _ = choose_candidate(entries, title, artists, original_duration)
                if chosen is None:
                    top = top or {}
                    write_fallback(
                        log, video, alternate=top.get("id"), url=top.get("url"),
                        title=top.get("title"), channel=top.get("channel"),
                        duration=top.get("duration"), score=top.get("score", 0),
                        status="needs_review", reason=top.get("reason") or "no_candidates",
                    )
                    outcomes[video] = "needs_review"
                    continue
                status, probed = fallback_download(
                    chosen, video, state, yt_dlp, network_args, network_env,
                    cookies, js_runtimes, ffprobe, original_duration,
                )
                write_fallback(
                    log, video, alternate=chosen["id"], url=chosen["url"],
                    title=chosen["title"], channel=chosen["channel"],
                    duration=probed if probed is not None else chosen["duration"],
                    score=chosen["score"], status=status,
                )
                if status == "source_blocked":
                    outcomes[video] = "source_blocked"
                    break
                outcomes[video] = "staged" if status == "staged" else "video_unavailable"
    return outcomes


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
    if resume and any(status in {"staged", "premium_only", "video_unavailable"}
                      for status in outcomes.values()):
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
    parser.add_argument("--fallback-search", action="store_true",
                        help="Search alternate official uploads for video_unavailable tracks")
    parser.add_argument("--fallback-limit", type=int, default=5,
                        help="Maximum unavailable IDs to search per run (default 5)")
    parser.add_argument("--yt-dlp", default="yt-dlp")
    parser.add_argument("--cookies", type=Path,
                        help="Netscape cookie file for yt-dlp and the fallback watch page; "
                             "its contents are never read by this script")
    parser.add_argument("--js-runtimes", default="node",
                        help="yt-dlp JavaScript runtime for YouTube challenges; empty omits the flag")
    add_proxy_args(parser)
    args = parser.parse_args()
    if args.limit is not None and args.limit < 1:
        parser.error("--limit must be positive")
    if args.fallback_limit < 1:
        parser.error("--fallback-limit must be positive")
    if args.fallback_search and not args.download:
        parser.error("--fallback-search requires --download")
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
            unavailable = unavailable_videos(state)
            review = fallback_reviews(state)
            for video, item in report["tracks"].items():
                if item["status"] != "queued":
                    continue
                if video in review:
                    item["status"] = "needs_review"
                elif video in unavailable:
                    item["status"] = "video_unavailable"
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
            if args.fallback_search and not pause.exists():
                unavailable = [video for video, status in outcomes.items()
                               if status == "video_unavailable"]
                if unavailable:
                    fallbacks = fallback_search(
                        unavailable, songs, state, args.yt_dlp, args.fallback_limit,
                        args.ssh_proxy, args.ssh_known_hosts, args.cookies, args.js_runtimes,
                    )
                    outcomes.update(fallbacks)
                    fallback_counts = {}
                    for status in fallbacks.values():
                        fallback_counts[status] = fallback_counts.get(status, 0) + 1
                    print(f"Fallback: {len(fallbacks)} searched; {fallback_counts}", flush=True)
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
