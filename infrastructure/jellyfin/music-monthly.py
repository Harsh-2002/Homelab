#!/usr/bin/env python3
"""Plan or apply a repeatable YouTube Music/Spotify import into Jellyfin."""

import argparse
from collections import Counter, defaultdict
from contextlib import ExitStack
import fcntl
from importlib import import_module
import json
from pathlib import Path
import re
import subprocess
import sys
import time
from urllib.error import HTTPError

from music_inputs import merge, read_spotify, text_key
from music_jellyfin import local_jellyfin, reconcile_playlist, write_json
from music_pipeline_art import fill_artwork
from music_ssh_proxy import add_proxy_args, proxy_options, ssh_proxy


youtube = import_module("music-sync")
publisher = import_module("music-publish")
VIDEO_IN_FILE = re.compile(r"\[([A-Za-z0-9_-]{11})\]$")


def read_exports(args):
    songs, youtube_lists, spotify_lists, invalid = {}, {}, {}, {}
    for path in args.takeout:
        library, lists, unresolved = youtube.read_takeout(path, allow_empty=True)
        merge(songs, library)
        merge(youtube_lists, lists)
        if unresolved:
            invalid[path.name] = unresolved
    if args.takeout and not (songs or youtube_lists):
        raise ValueError("No music library or playlist CSVs in the supplied Takeout archive(s)")
    for path in args.spotify:
        merge(spotify_lists, read_spotify(path))
    selected = set(args.music_playlist)
    if selected - youtube_lists.keys():
        raise ValueError("Additional YouTube playlist not found: " + ", ".join(sorted(selected - youtube_lists.keys())))
    known = youtube.MUSIC_PLAYLISTS | selected
    playlists = {("YouTube", name): [f"youtube:{video}" if video else None for video in ids]
                 for name, ids in youtube_lists.items() if name in known}
    spotify = {}
    for name, entries in spotify_lists.items():
        playlists["Spotify", name] = [row["id"] for row in entries]
        for row in entries:
            if row["id"]:
                # A JSON export can supplement a CSV, but cannot silently choose between releases.
                previous = spotify.get(row["id"], {})
                if any(previous.get(field) and row.get(field) and text_key(previous[field]) != text_key(row[field])
                       for field in ("title", "album", "artist")):
                    raise ValueError(f"Conflicting Spotify track metadata: {row['id']}")
                spotify[row["id"]] = row | previous | {k: v for k, v in row.items() if v}
    videos = set(songs)
    videos.update(source.split(":", 1)[1] for (platform, _), rows in playlists.items()
                  if platform == "YouTube" for source in rows if source)
    unnamed = {video for video in videos if not songs.get(video, {}).get("Song Title")}
    histories = defaultdict(set)
    recover = import_module("music-recover-titles")
    for path in args.takeout:
        for video, match in recover.history_candidates(path, unnamed).items():
            histories[video].add(match)
    for video, matches in histories.items():
        if len(matches) == 1:
            (title, artist), = matches
            songs[video] = {"Song Title": title, "Artist Name 1": artist} | {
                key: value for key, value in songs.get(video, {}).items() if value
            }
    return songs, playlists, spotify, videos, sorted(set(youtube_lists) - known), invalid


def plan_music(tracks, songs, spotify, videos, approved, manifest, staged, unavailable=()):
    paths = {row["Path"]: row for row in tracks if row.get("Path", "").startswith("/media/music/")}
    published = defaultdict(set)
    for video, row in manifest.items():
        if row["path"] in paths:
            published[video].add(row["path"])
    candidates = defaultdict(list)
    for path, row in paths.items():
        file_video = VIDEO_IN_FILE.search(Path(path).stem)
        if file_video:
            published[file_video[1]].add(path)
        candidates[text_key(row.get("Name"))].append(row)

    metadata = dict(songs)
    choices = {}
    for source, entry in approved.items():
        if source not in spotify and not (source.startswith("youtube:") and source[8:] in videos):
            continue
        if set(entry) == {"path"} and isinstance(entry["path"], str) and entry["path"].startswith("/media/music/"):
            choices[source] = entry["path"]
            continue
        if set(entry) != {"video"} or source not in spotify or not youtube.VIDEO_ID.fullmatch(entry["video"]):
            raise ValueError(f"Invalid approved match: {source}")
        video = entry["video"]
        row = spotify[source]
        artists = [credit.strip() for credit in row["artist"].split(";") if credit.strip()]
        mapped = {"Song Title": row["title"], "Album Title": row["album"],
                  "Album Artist": row.get("album_artist", ""), "ISRC": row.get("isrc", ""),
                  "Track Number": row.get("track", ""), "Disc Number": row.get("disc", "")}
        mapped.update({f"Artist Name {i}": artist for i, artist in enumerate(artists, 1)})
        if video in metadata and video not in songs and metadata[video] != mapped:
            raise ValueError(f"Different Spotify releases are approved for the same YouTube video: {video}")
        metadata[video] = mapped | {key: value for key, value in songs.get(video, {}).items() if value}
        choices[source] = f"youtube:{video}"

    universe = videos | {value[8:] for value in choices.values() if value.startswith("youtube:")}
    decisions = {}
    for video in sorted(universe):
        source = f"youtube:{video}"
        pin = choices.get(source)
        known = published[video]
        if pin is not None:
            row = paths.get(pin)
            decisions[source] = {"status": "matched" if row else "approved_path_not_indexed", "path": pin}
        elif len(known) == 1:
            decisions[source] = {"status": "matched", "path": next(iter(known))}
        elif len(known) > 1:
            decisions[source] = {"status": "multiple_local_copies", "candidates": sorted(known)}
        elif video in manifest:
            decisions[source] = {"status": "published_path_not_indexed", "path": manifest[video]["path"]}
        elif video in staged:
            decisions[source] = {"status": "staged", "video": video}
        else:
            meta = metadata.get(video, {})
            title, album = text_key(meta.get("Song Title")), text_key(meta.get("Album Title"))
            artist = text_key(meta.get("Artist Name 1"))
            possible = [row["Path"] for row in candidates[title] if album and (
                text_key(row.get("Album")) == album
                or (artist and artist in artist_keys(row))
            )]
            status = "video_unavailable" if video in unavailable else "queued"
            if possible:
                status = "local_review"
            decisions[source] = {"status": status,
                                 "video": video, "candidates": possible}
    for source, row in spotify.items():
        pin = choices.get(source)
        if pin and pin.startswith("youtube:"):
            decisions[source] = decisions[pin] | {"verified_source": pin}
        elif pin:
            decisions[source] = {"status": "matched" if pin in paths else "approved_path_not_indexed", "path": pin}
        else:
            artist = text_key(row["artist"].split(";")[0])
            album = text_key(row["album"])
            possibilities = [item for item in candidates[text_key(row["title"])] if artist and artist in artist_keys(item)]
            exact = [item for item in possibilities if text_key(item.get("Album")) == album
                     and close_duration(row, item) and row.get("isrc") and
                     any(text_key(k) == "isrc" and text_key(v) == text_key(row["isrc"])
                         for k, v in (item.get("ProviderIds") or {}).items())]
            lossless = [item for item in exact if Path(item["Path"]).suffix.lower() in {".flac", ".wav", ".alac"}]
            preferred = lossless or exact
            if len(preferred) == 1:
                decisions[source] = {"status": "matched", "path": preferred[0]["Path"]}
                continue
            possible_youtube = [video for video, meta in songs.items()
                                if text_key(meta.get("Song Title")) == text_key(row["title"])
                                and artist and artist == text_key(meta.get("Artist Name 1"))]
            decisions[source] = {"status": "local_review" if possibilities or possible_youtube else "missing_source",
                                 "candidates": [item["Path"] for item in possibilities],
                                 "youtube_candidates": possible_youtube, "title": row["title"],
                                 "album": row["album"], "artist": row["artist"]}
    return paths, decisions, metadata


def artist_keys(row):
    return {text_key(part) for credit in row.get("Artists") or [] for part in credit.split(";") if part.strip()}


def close_duration(export, item):
    return bool(export.get("duration_ms") and item.get("RunTimeTicks")
                and abs(export["duration_ms"] - item["RunTimeTicks"] / 10_000) <= 2000)


def indexed_after_publish(api, published, tracks):
    present = {row.get("Path") for row in tracks}
    missing = sorted(set(published) - present)
    if not missing:
        return tracks
    api.request("/Library/Media/Updated", "POST", {
        "Updates": [{"Path": path, "UpdateType": "Created"} for path in missing],
    })
    for _ in range(12):
        tracks = api.music("Audio")
        if set(missing) <= {row.get("Path") for row in tracks}:
            break
        time.sleep(5)
    return tracks


def playlist_report(api, args, playlists, paths, decisions):
    results = []
    for (platform, name), rows in playlists.items():
        entries = [decisions.get(source, {"status": "invalid_or_unavailable_row"}) for source in rows]
        ids = [paths[entry["path"]]["Id"] for entry in entries if entry["status"] == "matched"]
        pending = {str(i): entry["status"] for i, entry in enumerate(entries, 1) if entry["status"] != "matched"}
        status = "planned"
        if args.apply:
            if pending and (not args.allow_partial or not ids):
                status = "waiting_for_tracks"
            else:
                key = f"{platform}:{name}"
                try:
                    status = reconcile_playlist(api, args.state / "managed-playlists.json", key, f"{name} · {platform}", ids)
                except HTTPError as error:
                    status = f"jellyfin_http_{error.code}"
        results.append({"source": platform, "playlist": name, "total": len(rows), "ready": len(ids),
                        "pending_positions": pending, "status": status})
    return results


def research_spotify(args, decisions):
    with ExitStack() as tunnel:
        collect_spotify_candidates(args, decisions, tunnel)


def collect_spotify_candidates(args, decisions, tunnel):
    cache_file = args.state / "spotify-research.json"
    cache = json.loads(cache_file.read_text()) if cache_file.exists() else {}
    pause = args.state / "youtube-paused"
    remaining = args.research_limit
    network = None
    for source, row in decisions.items():
        if (not source.startswith("spotify:") or row.get("verified_source")
                or row["status"] not in {"missing_source", "local_review"}):
            continue
        if source in cache:
            row["online_candidates"] = cache[source]
            continue
        if not remaining or pause.exists() or not row["title"] or not row["artist"]:
            continue
        if network is None:
            network = proxy_options(tunnel.enter_context(ssh_proxy(args.ssh_proxy, args.ssh_known_hosts)))
        network_args, network_env = network
        remaining -= 1
        query = f'{row["title"]} {row["artist"]} {row["album"]} official audio'
        command = [
            args.yt_dlp, "--ignore-config", *network_args, "--flat-playlist", "--dump-single-json", "--skip-download",
            "--socket-timeout", "20", "--retries", "0", "--extractor-retries", "0",
            "--sleep-requests", "2",
            *(["--cookies", str(args.cookies)] if args.cookies else []),
            *(["--js-runtimes", args.js_runtimes] if args.js_runtimes else []),
            "--", f"ytsearch3:{query}",
        ]
        try:
            response = subprocess.run(command, capture_output=True, text=True, timeout=50, env=network_env)
        except subprocess.TimeoutExpired:
            continue
        if youtube.BACKOFF.search(response.stderr):
            youtube.pause_youtube(args.state, response.stderr)
            break
        if response.returncode:
            continue
        try:
            items = json.loads(response.stdout).get("entries") or []
        except ValueError:
            continue
        candidates = [
            {key: entry.get(key) for key in ("id", "title", "uploader", "duration")}
            for entry in items
            if entry and youtube.VIDEO_ID.fullmatch(entry.get("id") or "")
        ]
        cache[source] = row["online_candidates"] = candidates
        write_json(cache_file, cache)
        time.sleep(2)


def merge_review_report(target, source):
    for video in source["applied"]:
        if video not in target["applied"]:
            target["applied"].append(video)
        target["skipped"].pop(video, None)
    target["skipped"].update(source["skipped"])
    target["sources"].update(source["sources"])


def run(args, api):
    songs, playlists, spotify, videos, unclassified, invalid = read_exports(args)
    approved = json.loads(args.matches.read_text()) if args.matches else {}
    manifest_file = args.state / "published.json"
    manifest = json.loads(manifest_file.read_text()) if manifest_file.exists() else {}
    audio = args.state / "audio"
    staged = {file.stem for file in audio.glob("*") if file.is_file() and file.suffix in {".webm", ".m4a"}}
    reviewed_file = getattr(args, "reviewed_metadata", None)
    reviewed = publisher.load_reviewed_metadata(reviewed_file) if reviewed_file else {}
    reviewed_report = {"file": str(reviewed_file) if reviewed_file else None,
                       "entries": len(reviewed), "applied": [], "skipped": {}, "sources": {}}
    if reviewed:
        merge_review_report(reviewed_report, publisher.apply_reviewed_metadata(
            songs, reviewed, staged, set(manifest), known=videos | set(songs)))
    tracks = api.music("Audio")
    unavailable = set() if args.retry_unavailable else youtube.unavailable_videos(args.state)
    paths, decisions, metadata = plan_music(tracks, songs, spotify, videos, approved, manifest, staged, unavailable)
    outcomes = {}
    if args.download:
        wanted = [source[8:] for source, row in decisions.items()
                  if source.startswith("youtube:") and row["status"] == "queued"]
        wanted.sort(key=lambda video: (video not in songs, video))
        outcomes = youtube.acquire(wanted[:args.limit], args.state, args.jobs, args.yt_dlp, args.resume,
                                   args.ssh_proxy, args.ssh_known_hosts, args.cookies, args.js_runtimes)
    changed_paths = set()
    publish_errors = {}
    artwork_report = {"status": "not_run", "reason": "dry_run", "ready": [], "holds": {}}
    if args.apply:
        pending = {row["video"] for source, row in decisions.items()
                   if source.startswith("youtube:") and row["status"] == "staged"}
        pending |= {video for video, status in outcomes.items() if status == "staged"}
        if reviewed:
            eligible = staged | pending
            known = videos | set(songs)
            publisher.apply_reviewed_metadata(songs, reviewed, eligible, set(manifest), known=known)
            merge_review_report(reviewed_report, publisher.apply_reviewed_metadata(
                metadata, reviewed, eligible, set(manifest), known=known))
        if pending:
            indexed_covers = {album["Path"] for album in api.music("MusicAlbum")
                              if album.get("Path") and album.get("ImageTags", {}).get("Primary")}
            updated = publisher.publish(args.state, args.media, metadata, pending, args.local_jobs,
                                        publish_errors, indexed_covers=indexed_covers,
                                        official_limit=args.official_limit,
                                        skip_artwork=args.skip_artwork,
                                        artwork_report=artwork_report)
            changed_paths = {row["path"] for video, row in updated.items() if video not in manifest}
            manifest = updated
        else:
            artwork_report = {"status": "nothing_pending", "ready": [], "holds": {}}
        wanted_paths = {manifest[video]["path"] for video in videos | set(metadata) if video in manifest}
        tracks = indexed_after_publish(api, wanted_paths, tracks)
        staged.update(video for video, status in outcomes.items() if status == "staged")
        unavailable.update(video for video, status in outcomes.items() if status == "video_unavailable")
        paths, decisions, metadata = plan_music(tracks, songs, spotify, videos, approved, manifest, staged, unavailable)
    research_spotify(args, decisions)
    lists = playlist_report(api, args, playlists, paths, decisions)
    counts = dict(Counter(row["status"] for row in decisions.values()))
    reviewed_report["applied"] = sorted(set(reviewed_report["applied"]))
    report = {"mode": "apply" if args.apply else "plan", "tracks": decisions, "playlists": lists,
              "unclassified_youtube_playlists": unclassified, "invalid_takeout_rows": invalid,
              "download_outcomes": outcomes, "youtube_paused": (args.state / "youtube-paused").exists(),
              "published_paths_this_run": sorted(changed_paths), "publish_errors": publish_errors,
              "artwork": artwork_report, "reviewed_metadata": reviewed_report}
    write_json(args.state / "monthly-report.json", report)
    if args.apply:
        if args.skip_artwork:
            report["library_artwork"] = {"status": "skipped", "reason": "--skip-artwork"}
        else:
            touched = {row["path"] for row in decisions.values() if row["status"] == "matched"}
            if artwork_report.get("status") == "failed":
                remaining = 0
            else:
                remaining = artwork_report.get("official_remaining")
                if not isinstance(remaining, int) or isinstance(remaining, bool):
                    used = artwork_report.get("official_lookups")
                    used = used if isinstance(used, int) and not isinstance(used, bool) else 0
                    remaining = max(0, args.official_limit - used)
            try:
                artwork_metadata = {
                    video: {key: value for key, value in row.items()
                            if key != "Expected Duration Seconds"}
                    for video, row in metadata.items()
                }
                report["library_artwork"] = fill_artwork(
                    api, args.state, args.media, tracks, touched,
                    artwork_metadata, max(0, remaining))
            except (OSError, ValueError, subprocess.SubprocessError) as error:
                report["library_artwork"] = {"error": str(error)}
        write_json(args.state / "monthly-report.json", report)
    print(f"{len(lists)} playlists; {counts}; YouTube {'paused' if report['youtube_paused'] else 'not paused'}")
    if reviewed:
        print(f"Reviewed metadata: {len(reviewed_report['applied'])} applied; "
              f"{len(reviewed_report['skipped'])} not applied")
    print(f"Artwork: {artwork_report.get('status')}; "
          f"{len(artwork_report.get('ready', []))} ready, "
          f"{len(artwork_report.get('holds', {}))} held")
    print(f"Report: {args.state / 'monthly-report.json'}")
    return tracks, metadata, report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--takeout", type=Path, action="append", default=[])
    parser.add_argument("--spotify", type=Path, action="append", default=[])
    parser.add_argument("--matches", type=Path, help="JSON of explicitly approved local paths or source video IDs")
    parser.add_argument("--reviewed-metadata", type=Path,
                        help="Optional JSON evidence file: per-video HTTPS source and verified release metadata")
    parser.add_argument("--music-playlist", action="append", default=[], help="Also include this named YouTube playlist")
    parser.add_argument("--apply", action="store_true", help="Publish staged files and update managed playlists")
    parser.add_argument("--allow-partial", action="store_true", help="Explicitly allow an ordered playable subset")
    parser.add_argument("--download", action="store_true", help="Acquire up to --limit pending approved source tracks")
    parser.add_argument("--resume", action="store_true", help="Probe a paused source with one track, then stop")
    parser.add_argument("--retry-unavailable", action="store_true", help="Recheck previously unavailable video IDs")
    parser.add_argument("--jobs", type=int, choices=(1, 2), default=2, help="Source download concurrency")
    parser.add_argument("--limit", type=int, default=25, help="Maximum source downloads this run")
    parser.add_argument("--local-jobs", type=int, choices=(1, 2, 3, 4), default=4, help="Local verification concurrency")
    parser.add_argument("--research-limit", type=int, default=0, help="Optional bounded online Spotify candidate lookup")
    parser.add_argument("--official-limit", type=int, default=8, help="Maximum official artwork lookups on touched blank albums")
    parser.add_argument("--skip-artwork", action="store_true", help="Do not process covers this run")
    parser.add_argument("--state", type=Path, default=Path("/data/apps/music"))
    parser.add_argument("--media", type=Path, default=Path("/data/apps/smb"))
    parser.add_argument("--yt-dlp", default="yt-dlp")
    parser.add_argument("--cookies", type=Path,
                        help="Netscape cookie file for yt-dlp; its contents are never read by this script")
    parser.add_argument("--js-runtimes", default="node",
                        help="yt-dlp JavaScript runtime for YouTube challenges; empty omits the flag")
    add_proxy_args(parser)
    args = parser.parse_args()
    if not (args.takeout or args.spotify) or args.limit < 1:
        parser.error("Supply at least one export and a positive --limit")
    if not 0 <= args.research_limit <= 10 or not 0 <= args.official_limit <= 25:
        parser.error("--research-limit must be 0–10 and --official-limit 0–25")
    if (args.download or args.allow_partial) and not args.apply:
        parser.error("--download and --allow-partial require --apply")
    if args.resume and not (args.download and args.jobs == args.limit == 1):
        parser.error("--resume requires --apply --download --jobs 1 --limit 1")
    if args.resume and args.research_limit:
        parser.error("A paused-source probe cannot also run candidate searches")
    if args.ssh_known_hosts and not args.ssh_proxy:
        parser.error("--ssh-known-hosts requires --ssh-proxy")
    if args.cookies and (args.download or args.research_limit) and not args.cookies.is_file():
        parser.error("--cookies must point to an existing file")
    args.state.mkdir(parents=True, mode=0o700, exist_ok=True)
    (args.state / "audio").mkdir(mode=0o700, exist_ok=True)
    try:
        with (args.state / "run.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with local_jellyfin() as api:
                run(args, api)
    except (ValueError, OSError, subprocess.SubprocessError) as error:
        sys.exit(str(error))


if __name__ == "__main__":
    main()
