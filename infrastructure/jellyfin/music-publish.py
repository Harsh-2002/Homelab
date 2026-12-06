#!/usr/bin/env python3
"""Publish staged Takeout audio to the existing Jellyfin Music filesystem."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import csv
import fcntl
import io
import json
import os
from pathlib import Path
import re
import subprocess
import tarfile
import tempfile


def music_metadata(path):
    with tarfile.open(path, "r|gz") as archive:
        for member in archive:
            if not member.isfile() or not member.name.endswith("/music library songs.csv"):
                continue
            with archive.extractfile(member) as file:
                rows = csv.DictReader(io.StringIO(file.read().decode("utf-8-sig")))
                return {row["Video ID"]: row for row in rows}
    raise ValueError("Takeout music library CSV not found")


def safe_name(name):
    cleaned = re.sub(r'[\x00-\x1f/\\:*?"<>|]', "-", name).strip(" .")
    return cleaned.encode("utf-8")[:200].decode("utf-8", errors="ignore").rstrip(" .") or "Unknown"


def audio_hash(ffmpeg, input_path, stream=None):
    return subprocess.check_output(
        [*ffmpeg, "-i", input_path, "-map", "0:a:0", "-c", "copy", "-f", "hash", "-"],
        stdin=stream, timeout=30,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("takeout", type=Path)
    parser.add_argument("--state", type=Path, default=Path("/data/apps/music"))
    parser.add_argument("--media", type=Path, default=Path("/data/apps/smb"))
    args = parser.parse_args()
    media = args.media.resolve(strict=True)
    library = media / "music"
    if not library.is_dir():
        parser.error("The Music directory must already exist")
    state = args.state
    report = json.loads((state / "inventory.json").read_text())
    metadata = music_metadata(args.takeout)
    sources = sorted(
        path for path in (state / "audio").iterdir()
        if path.suffix in {".webm", ".m4a"} and report["tracks"].get(path.stem, {}).get("status") == "staged"
    )
    if not sources:
        parser.error("No completed WebM or M4A downloads found")
    ffmpeg = ["docker", "exec", "-i", "jellyfin", "/usr/lib/jellyfin-ffmpeg/ffmpeg",
              "-nostdin", "-hide_banner", "-loglevel", "error", "-xerror"]

    with (state / "publish.lock").open("a") as lock, tempfile.TemporaryDirectory(
        prefix=".music-publish-", dir=media
    ) as temporary:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        work = Path(temporary)
        work.chmod(0o2775)
        manifest = state / "published.json"
        previous = json.loads(manifest.read_text()) if manifest.exists() else {}

        def prepare(source):
            video = source.stem
            with source.open("rb") as stream:
                original_hash = audio_hash(ffmpeg, "pipe:0", stream)
            if video in previous:
                row = previous[video]
                path = (media / Path(row["path"]).relative_to("/media")).resolve(strict=True)
                if library not in path.parents or audio_hash(ffmpeg, row["path"]) != original_hash:
                    raise ValueError(f"Published path or audio does not match staging: {video}")
                return video, path, None, row["needs_metadata_review"]
            meta = metadata.get(video, {})
            title = (meta.get("Song Title") or "").strip()
            album = (meta.get("Album Title") or "").strip()
            artists = [value.strip() for key, value in meta.items() if key.startswith("Artist Name") and value and value.strip()]
            needs_review = not (title and album)
            title = title or f"YouTube - {video}"
            album = album or "Needs metadata review"
            folder = library / safe_name(album)
            suffix = ".opus" if source.suffix == ".webm" else ".m4a"
            destination = folder / (safe_name(title) + f" [{video}]" + suffix)
            candidate = work / (video + suffix)
            if destination.exists():
                if original_hash != audio_hash(ffmpeg, "/media/" + str(destination.relative_to(media))):
                    raise ValueError(f"Existing file has different audio: {video}")
                return video, destination, None, needs_review
            container_path = "/media/" + str(candidate.relative_to(media))
            tags = ["-metadata", f"title={title}", "-metadata", f"album={album}"]
            if artists:
                tags.extend(["-metadata", "artist=" + "; ".join(artists)])
            with source.open("rb") as stream:
                subprocess.run(
                    [*ffmpeg, "-i", "pipe:0", "-map", "0:a:0", "-map_metadata", "-1",
                     "-c:a", "copy", *tags, "-n", container_path],
                    stdin=stream, check=True, timeout=45,
                )
            if audio_hash(ffmpeg, container_path) != original_hash:
                raise ValueError(f"Audio hash mismatch: {video}")
            candidate.chmod(0o664)
            return video, destination, candidate, needs_review

        # Verify every file before making it visible to Jellyfin.
        with ThreadPoolExecutor(max_workers=4) as pool:
            prepared = list(pool.map(prepare, sources))
        published = previous.copy()
        for video, destination, candidate, needs_review in prepared:
            if candidate:
                destination.parent.mkdir(mode=0o775, exist_ok=True)
                os.link(candidate, destination)
            published.setdefault(video, {"path": "/media/" + str(destination.relative_to(media)),
                                         "needs_metadata_review": needs_review})
        tmp = state / "published.json.tmp"
        tmp.write_text(json.dumps(published, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        tmp.replace(manifest)
        print(f"Published {len(published)} verified files; "
              f"{sum(row['needs_metadata_review'] for row in published.values())} need metadata review")


if __name__ == "__main__":
    main()
