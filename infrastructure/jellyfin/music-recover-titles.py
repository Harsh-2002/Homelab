#!/usr/bin/env python3
"""Recover missing song titles and Topic artists from Takeout watch history."""

import argparse
from collections import defaultdict
import fcntl
from html import unescape
from importlib import import_module
import json
from pathlib import Path
import re
import stat
import subprocess
import tarfile
import tempfile


TOPIC_ENTRY = re.compile(
    r'<a href="https://(?:www\.|music\.)?youtube\.com/watch\?v=([A-Za-z0-9_-]{11})'
    r'(?:&[^"\s]*)?">([^<]+)</a><br><a href="https://(?:www\.|music\.)?youtube\.com/channel/'
    r'[^"]+">([^<]+) - Topic</a>'
)
FFMPEG = ["docker", "exec", "-i", "jellyfin", "/usr/lib/jellyfin-ffmpeg/ffmpeg",
          "-nostdin", "-hide_banner", "-loglevel", "error", "-xerror"]
FFPROBE = ["docker", "exec", "jellyfin", "/usr/lib/jellyfin-ffmpeg/ffprobe", "-v", "error"]


def history_candidates(takeout, videos):
    matches = defaultdict(set)
    with tarfile.open(takeout, "r|gz") as archive:
        for member in archive:
            if not member.isfile() or not member.name.endswith("/watch-history.html"):
                continue
            with archive.extractfile(member) as history:
                for line in history:
                    for video, title, artist in TOPIC_ENTRY.findall(line.decode("utf-8")):
                        title, artist = unescape(title).strip(), unescape(artist).strip()
                        if video in videos and title and title != video and artist:
                            matches[video].add((title, artist))
    return {video: next(iter(values)) for video, values in matches.items() if len(values) == 1}


def tags(container_path):
    probe = json.loads(subprocess.check_output(
        [*FFPROBE, "-show_entries", "format_tags:stream_tags", "-of", "json", container_path], timeout=25
    ))
    values = dict(probe.get("format", {}).get("tags", {}))
    for stream in probe.get("streams", []):
        values.update(stream.get("tags", {}))
    return {name.lower(): value for name, value in values.items()}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("takeout", type=Path)
    args = parser.parse_args()
    state = Path("/data/apps/music")
    media = Path("/data/apps/smb").resolve(strict=True)
    review = (media / "music/Needs metadata review").resolve(strict=True)
    audio_hash = import_module("music-publish").audio_hash
    recovered = {}
    with (state / "publish.lock").open("a") as lock, tempfile.TemporaryDirectory(
        prefix=".music-history-", dir=media
    ) as temporary:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        Path(temporary).chmod(0o750)
        manifest = json.loads((state / "published.json").read_text())
        matches = history_candidates(args.takeout, {
            video for video, row in manifest.items() if row["needs_metadata_review"] or row.get("album_source")
        })
        for video, (title, artist) in sorted(matches.items()):
            row = manifest[video]
            path = (media / Path(row["path"]).relative_to("/media")).resolve(strict=True)
            if not path.is_relative_to(media / "music"):
                raise ValueError("Published audio is outside Music")
            if not row.get("album_source") and path.parent != review:
                continue
            current_path = "/media/" + str(path.relative_to(media))
            current_tags = tags(current_path)
            if current_tags.get("album") != "Needs metadata review":
                if row.get("album_source") and current_tags.get("title") == title:
                    recovered[video] = {"title": title, "topic_artist": artist}
                continue
            updates = {"title": title} if current_tags.get("title") == f"YouTube - {video}" else {}
            if not current_tags.get("artist") and current_tags.get("title") in {f"YouTube - {video}", title}:
                updates["artist"] = artist
            if updates:
                updated = Path(temporary) / (video + path.suffix)
                updated_path = "/media/" + str(updated.relative_to(media))
                expected = current_tags | updates
                options = [
                    arg for name, value in expected.items()
                    if name not in {"encoder", "major_brand", "minor_version", "compatible_brands"}
                    for arg in ("-metadata", f"{name}={value}")
                ]
                subprocess.run(
                    [*FFMPEG, "-i", current_path, "-map", "0:a:0", "-map_metadata", "-1",
                     "-c:a", "copy", *options, "-n", updated_path],
                    check=True, timeout=40,
                )
                actual = tags(updated_path)
                if any(actual.get(name) != expected.get(name) for name in ("album", "title", "artist")):
                    raise ValueError(f"Tag validation failed: {video}")
                if audio_hash(FFMPEG, updated_path) != audio_hash(FFMPEG, current_path):
                    raise ValueError(f"Audio hash mismatch: {video}")
                updated.chmod(stat.S_IMODE(path.stat().st_mode))
                updated.replace(path)
            if tags(current_path).get("title") == title:
                recovered[video] = {"title": title, "topic_artist": artist}
        report = state / "recovered-titles.json"
        temp = report.with_suffix(".tmp")
        temp.write_text(json.dumps(recovered, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        temp.replace(report)
    print(f"Verified {len(recovered)} watch-history titles; album assignments are unchanged")


if __name__ == "__main__":
    main()
