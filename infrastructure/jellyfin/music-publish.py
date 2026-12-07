#!/usr/bin/env python3
"""Publish staged Takeout audio to the existing Jellyfin Music filesystem."""

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import fcntl
from importlib import import_module
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile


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


def publish(state, media, metadata, selected, jobs=4, failures=None, indexed_covers=()):
    media = media.resolve(strict=True)
    library = media / "music"
    if not library.is_dir():
        raise ValueError("The Music directory must already exist")
    sources = sorted(
        path for path in (state / "audio").iterdir()
        if path.suffix in {".webm", ".m4a"} and path.stem in selected
    )
    ambiguous = {video for video, count in Counter(path.stem for path in sources).items() if count > 1}
    if ambiguous:
        if failures is None:
            raise ValueError("More than one staged format for a selected video; choose one original")
        failures.update(dict.fromkeys(ambiguous, "multiple_staged_formats"))
        sources = [path for path in sources if path.stem not in ambiguous]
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

        def signature(video):
            row = metadata.get(video, {})
            return tuple((row.get(key) or "").strip() for key in ("Album Title", "Song Title", "Artist Name 1"))

        def prepare(source):
            video = source.stem
            if not import_module("music-sync").VIDEO_ID.fullmatch(video):
                raise ValueError(f"Invalid staged video ID: {video}")
            if video in previous:
                row = previous[video]
                path = (media / Path(row["path"]).relative_to("/media")).resolve(strict=True)
                with source.open("rb") as stream:
                    original_hash = audio_hash(ffmpeg, "pipe:0", stream)
                if library not in path.parents or audio_hash(ffmpeg, row["path"]) != original_hash:
                    raise ValueError(f"Published path or audio does not match staging: {video}")
                return video, path, None, row["needs_metadata_review"], original_hash
            meta = metadata.get(video, {})
            title = (meta.get("Song Title") or "").strip()
            album = (meta.get("Album Title") or "").strip()
            artists = [value.strip() for key, value in meta.items() if key.startswith("Artist Name") and value and value.strip()]
            if not (title and album and artists) or title.casefold().startswith("youtube - ") \
                    or album.casefold() == "needs metadata review":
                raise ValueError("needs_verified_metadata")
            folder = library / safe_name(album)
            if folder.resolve() != folder:
                raise ValueError("Album folder must not be a symlink")
            has_local_cover = folder.is_dir() and any(
                file.stem.casefold() in {"cover", "folder", "front"}
                and file.suffix.casefold() in {".jpg", ".jpeg", ".png", ".webp"}
                and not file.is_symlink() and file.is_file() and file.stat().st_size > 0
                for file in folder.iterdir()
            )
            if not has_local_cover and "/media/" + folder.relative_to(media).as_posix() not in indexed_covers:
                raise ValueError("needs_album_artwork")
            with source.open("rb") as stream:
                original_hash = audio_hash(ffmpeg, "pipe:0", stream)
            suffix = ".opus" if source.suffix == ".webm" else ".m4a"
            destination = folder / (safe_name(title) + f" [{video}]" + suffix)
            candidate = work / (video + suffix)
            if destination.exists():
                if original_hash != audio_hash(ffmpeg, "/media/" + str(destination.relative_to(media))):
                    raise ValueError(f"Existing file has different audio: {video}")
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
            if audio_hash(ffmpeg, container_path) != original_hash:
                raise ValueError(f"Audio hash mismatch: {video}")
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
                        "needs_verified_metadata", "needs_album_artwork"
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
    args = parser.parse_args()
    report = json.loads((args.state / "inventory.json").read_text())
    selected = {video for video, row in report["tracks"].items() if row["status"] == "staged"}
    failures = {}
    published = publish(args.state, args.media, music_metadata(args.takeout), selected, failures=failures)
    print(f"Manifest contains {len(published)} verified video IDs; "
          f"{sum(row['needs_metadata_review'] for row in published.values())} need metadata review")
    if failures:
        print(f"Held in staging: {dict(Counter(failures.values()))}")


if __name__ == "__main__":
    main()
