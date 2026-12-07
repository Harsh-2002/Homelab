#!/usr/bin/env python3
"""Audit the Jellyfin music catalog and install reviewed, exact-release repairs.

The default mode is a read-only audit. Nothing is written to the Music library,
the Jellyfin database, or the private journal unless ``--apply --approved`` is
given. Cover repairs are limited to albums whose only current image is a
generated fallback recorded with a matching SHA-256 in
``generated-artwork.json``. The generated file is backed up privately before it
is replaced, and Jellyfin must serve the new Primary image for the operation to
be called verified.

Approved JSON shape::

    {
      "candidates": [
        {
          "path": "/media/music/Album folder",
          "image_url": "https://coverartarchive.org/...jpg",
          "source_url": "https://musicbrainz.org/release/...",
          "album": "Exact album name",
          "artist": "Exact album artist",
          "evidence": {"release_id": "...", "reason": "..."}
        }
      ],
      "corrections": [
        {
          "path": "/media/music/Album folder/Track.flac",
          "field": "title",
          "expected": "Current title",
          "value": "Correct title",
          "source_url": "https://...",
          "evidence": "..."
        },
        {
          "path": "/media/music/Album folder",
          "field": "description",
          "expected": "",
          "value": "Normalized plain-text release description.",
          "source_url": "https://musicbrainz.org/release/...",
          "evidence": {"release_id": "..."}
        }
      ]
    }

``candidates`` is the interoperable cover schema; an optional
``image_sha256`` pins the reviewed image. ``corrections`` is optional and
separately journaled. Track paths support title, album, artist, track, and disc
corrections: Jellyfin and the file's source tags must both still carry the
explicit ``expected`` value. Track/disc ``expected`` may be empty, a positive
number, or ``n/total``; ``value`` is a bounded positive integer. An existing
``n/total`` total is preserved. Album-folder paths with ``field: description``
write a durable ``album.nfo`` ``<review>`` (Jellyfin reads
plot/review/biography into Overview), preserve unrelated NFO nodes, back up any
existing NFO, and require Jellyfin's Overview to read back the normalized plain
text. Other album fields and release IDs are review-only holds.
"""

import argparse
from collections import Counter
from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
from hashlib import sha256
import html
from http.client import HTTPException
from importlib import import_module
from ipaddress import ip_address
import json
import os
from pathlib import Path, PurePosixPath
import re
import socket
import stat
import subprocess
import tempfile
import time
import unicodedata
from urllib.error import HTTPError, URLError
from urllib.parse import urljoin, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
import xml.etree.ElementTree as ET

from music_jellyfin import local_jellyfin


LIBRARY_CONTAINER = "/media/music"
AUDIO_SUFFIXES = {".opus", ".ogg", ".m4a", ".flac", ".wav", ".mp3", ".aac", ".wma"}
IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp", ".avif", ".gif", ".tbn"}
FIELDS = {"title", "album", "artist", "track", "disc"}
POSITION_FIELDS = {"track", "disc"}
POSITION_LIMITS = {"track": 999, "disc": 99}
POSITION_JELLYFIN_KEYS = {"track": "IndexNumber", "disc": "ParentIndexNumber"}
ALBUM_DESCRIPTION_FIELDS = {"description", "overview"}
# Jellyfin official docs: /docs/general/server/metadata/nfo supports
# album.nfo for Music Album and plot/review/biography as Overview. Source:
# MediaBrowser.XbmcMetadata/Providers/AlbumNfoProvider.cs uses album.nfo;
# BaseNfoParser.cs maps those three tags to item.Overview;
# BaseNfoSaver.cs writes <review> for MusicAlbum.
NFO_NAME = "album.nfo"
NFO_MAX_BYTES = 256_000
NFO_DESCRIPTION_TAGS = {"plot", "review", "biography"}
NFO_WRITE_TAGS = NFO_DESCRIPTION_TAGS | {"outline"}
MAX_DESCRIPTION = 20_000
MAX_IMAGE_BYTES = 8_000_000
MIN_IMAGE_BYTES = 1024
MAX_REDIRECTS = 4
MAX_EVIDENCE = 20_000
MAX_URL = 2_048
USER_AGENT = "HomelabMusicCatalogReview/1.0 (https://l3b.cc.cd)"
FFMPEG = ["docker", "exec", "-i", "jellyfin", "/usr/lib/jellyfin-ffmpeg/ffmpeg",
          "-nostdin", "-hide_banner", "-loglevel", "error", "-xerror"]
JOURNAL_VERSION = 1

# Public image origins used by release catalogs and the artists already in this
# library. A redirect is accepted only when every hop remains on this list.
IMAGE_HOSTS = (
    "coverartarchive.org",
    "archive.org",
    "*.archive.org",
    "musicbrainz.org",
    "*.musicbrainz.org",
    "commons.wikimedia.org",
    "upload.wikimedia.org",
    "*.mzstatic.com",
    "i.scdn.co",
    "mosaic.scdn.co",
    "lastfm.freetls.fastly.net",
    "lastfm-img2.akamaized.net",
    "img.discogs.com",
    "i.discogs.com",
    "*.bcbits.com",
    "m.media-amazon.com",
    "images-na.ssl-images-amazon.com",
    "static.wixstatic.com",
    "images.squarespace-cdn.com",
)


class CatalogError(Exception):
    """A review input, safety check, or state transition cannot be trusted."""


class ImagePolicyError(CatalogError):
    """An image URL or payload is outside the reviewed image policy."""


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def digest_bytes(data):
    return sha256(data).hexdigest()


def digest_file(path):
    checksum = sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            checksum.update(block)
    return checksum.hexdigest()


def fsync_directory(path):
    descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def atomic_write(path, data, mode=0o600):
    """Replace a file atomically and flush both the file and its directory."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    descriptor, temporary = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    temporary = Path(temporary)
    try:
        os.fchmod(descriptor, mode)
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        fsync_directory(path.parent)
    finally:
        if temporary.exists():
            temporary.unlink()


def atomic_write_json(path, value, mode=0o600):
    atomic_write(path, (json.dumps(value, indent=2, ensure_ascii=False) + "\n").encode("utf-8"), mode)


def read_json(path, label, default=None):
    path = Path(path)
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        if default is not None:
            return default
        raise CatalogError(f"{label} is missing: {path}") from None
    except (OSError, ValueError) as error:
        raise CatalogError(f"{label} is unreadable or invalid: {path} ({type(error).__name__})") from error


def load_generated(state):
    value = read_json(Path(state) / "generated-artwork.json", "generated-artwork.json", {})
    if not isinstance(value, dict):
        raise CatalogError("generated-artwork.json must contain an object")
    return value


def names(value):
    if isinstance(value, str):
        return [value] if value.strip() else []
    if not isinstance(value, list):
        return []
    output = []
    for item in value:
        if isinstance(item, str) and item.strip():
            output.append(item)
        elif isinstance(item, dict) and isinstance(item.get("Name"), str) and item["Name"].strip():
            output.append(item["Name"])
    return output


def library_parts(value):
    """Return normalized /media/music-relative parts without traversal."""
    if not isinstance(value, str) or not value or len(value) > MAX_URL:
        raise CatalogError("library path must be a non-empty string")
    if "\\" in value or "\x00" in value:
        raise CatalogError("library path contains an unsupported character")
    path = PurePosixPath(value)
    if not path.is_absolute():
        raise CatalogError("library path must be absolute")
    parts = path.parts
    if parts[:3] != ("/", "media", "music") or len(parts) < 4:
        raise CatalogError("library path must be under /media/music")
    relative = parts[3:]
    if any(part in {"", ".", ".."} for part in relative):
        raise CatalogError("library path contains traversal or an empty component")
    return relative, LIBRARY_CONTAINER + "/" + "/".join(relative)


def host_path(media, relative):
    return Path(media).joinpath("music", *relative)


def container_path(media, path):
    return "/media/" + Path(path).relative_to(Path(media)).as_posix()


def image_files(folder):
    regular, unsafe = [], []
    for entry in sorted(Path(folder).iterdir(), key=lambda item: item.name):
        if entry.suffix.casefold() not in IMAGE_SUFFIXES:
            continue
        if entry.is_symlink() or not entry.is_file():
            unsafe.append(entry.name)
        else:
            regular.append(entry)
    return regular, unsafe


def generated_for(folder, generated, media):
    """Return the provenance record and verified generated file for a folder."""
    relative = Path(folder).relative_to(Path(media) / "music").as_posix()
    record = generated.get(relative)
    if record is not None and not isinstance(record, dict):
        return relative, record, None
    fallback = None
    if isinstance(record, dict):
        fallback = import_module("music-artwork").generated_cover(Path(folder), record)
    return relative, record, fallback


def plain_description(value, label="description", maximum=MAX_DESCRIPTION):
    """Normalize reviewed prose to safe, single-spaced plain text."""
    if not isinstance(value, str):
        raise CatalogError(f"{label} must be a string")
    if "\x00" in value:
        raise CatalogError(f"{label} contains a NUL")
    text = html.unescape(value)
    text = re.sub(r"(?i)<br\s*/?>", "\n", text)
    text = re.sub(r"(?i)</p\s*>", "\n\n", text)
    text = re.sub(r"<[^>]*>", "", text)
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\t", " ")
    text = "".join(character for character in text
                   if character == "\n" or unicodedata.category(character)[0] != "C")
    text = re.sub(r"[^\S\n]+", " ", text)
    text = re.sub(r" *\n *", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    if not text:
        raise CatalogError(f"{label} is empty after plain-text normalization")
    if len(text) > maximum:
        raise CatalogError(f"{label} exceeds {maximum} characters")
    return text


def _xml_parser():
    try:
        return ET.XMLParser(target=ET.TreeBuilder(insert_comments=True, insert_pis=True))
    except TypeError:
        return ET.XMLParser(target=ET.TreeBuilder(insert_comments=True))


def read_album_nfo(folder):
    """Read album.nfo locally without changing it.

    Jellyfin reads plot/review/biography into Overview and trims the result.
    The last such tag in document order wins, so that tag defines the current
    effective description.
    """
    path = Path(folder) / NFO_NAME
    state = {
        "path": str(path), "present": False, "sha256": None, "bytes": 0,
        "description": "", "root": None, "locked": False, "locked_fields": [],
        "mode": 0o664,
    }
    if not path.exists():
        return state
    if path.is_symlink() or not path.is_file():
        raise CatalogError("album.nfo_is_not_a_regular_file")
    try:
        data = path.read_bytes()
    except OSError as error:
        raise CatalogError("album.nfo_unreadable") from error
    if len(data) > NFO_MAX_BYTES:
        raise CatalogError("album.nfo_exceeds_size_limit")
    upper = data.upper()
    if b"<!DOCTYPE" in upper or b"<!ENTITY" in upper:
        raise CatalogError("album.nfo_doctype_or_entity_unsupported")
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        raise CatalogError("album.nfo_encoding_unsupported")
    try:
        root = ET.fromstring(data, parser=_xml_parser())
    except ET.ParseError as error:
        raise CatalogError("album.nfo_invalid_xml") from error
    if root.tag != "album":
        raise CatalogError("album.nfo_root_not_album")
    descriptions = []
    locked = False
    locked_fields = set()
    for element in list(root):
        if not isinstance(element.tag, str):
            continue
        if element.tag in NFO_DESCRIPTION_TAGS:
            if len(element):
                raise CatalogError("album.nfo_description_has_child_elements")
            descriptions.append(element)
        elif element.tag == "lockdata" and (element.text or "").strip().casefold() == "true":
            locked = True
        elif element.tag == "lockedfields":
            locked_fields.update(part.strip().casefold()
                                 for part in (element.text or "").split("|") if part.strip())
    description = (descriptions[-1].text or "").strip() if descriptions else ""
    try:
        mode = stat.S_IMODE(path.stat().st_mode)
    except OSError as error:
        raise CatalogError("album.nfo_unreadable") from error
    state.update({
        "present": True, "sha256": digest_bytes(data), "bytes": len(data),
        "description": description, "root": root, "locked": locked,
        "locked_fields": sorted(locked_fields), "mode": mode,
    })
    return state


def nfo_summary(nfo):
    return {
        "present": nfo["present"], "sha256": nfo["sha256"], "bytes": nfo["bytes"],
        "description": nfo["description"], "locked": nfo["locked"],
        "locked_fields": nfo["locked_fields"],
    }


def nfo_bytes_with_description(nfo, value):
    """Merge one description into album.nfo, preserving every other node."""
    if nfo["present"]:
        root = nfo["root"]
    else:
        if Path(nfo["path"]).exists():
            raise CatalogError("album.nfo_appeared_during_write")
        root = ET.Element("album")
    recognized = []
    for element in list(root):
        if not isinstance(element.tag, str) or element.tag not in NFO_WRITE_TAGS:
            continue
        if len(element):
            if element.tag in NFO_DESCRIPTION_TAGS:
                raise CatalogError("album.nfo_description_has_child_elements")
            continue
        element.text = value
        if element.tag in NFO_DESCRIPTION_TAGS:
            recognized.append(element)
    if not recognized:
        ET.SubElement(root, "review").text = value
    data = ET.tostring(root, encoding="utf-8", xml_declaration=True)
    return data if data.endswith(b"\n") else data + b"\n"


def scan_folders(library, issues):
    folders = {}
    for root, directories, files in os.walk(library, followlinks=False):
        root = Path(root)
        if root.is_symlink():
            issues.append({"kind": "symlink_folder", "path": str(root)})
            directories[:] = []
            continue
        kept = []
        for name in directories:
            child = root / name
            if child.is_symlink():
                issues.append({"kind": "symlink_folder", "path": str(child)})
            else:
                kept.append(name)
        directories[:] = kept
        audio = [name for name in files if Path(name).suffix.casefold() in AUDIO_SUFFIXES]
        if audio:
            folders[root] = {"audio": len(audio)}
    return folders


def track_value(row, field):
    if field == "title":
        return row.get("Name")
    if field == "album":
        return row.get("Album")
    if field == "artist":
        value = names(row.get("Artists"))
        return "; ".join(value) if value else None
    if field in POSITION_FIELDS:
        key = POSITION_JELLYFIN_KEYS[field]
        return row.get(key) if key in row else row.get(field)
    raise CatalogError(f"Unsupported field: {field}")


def position_parts(value, label, maximum=None):
    """Parse a positive number or n/total for track/disc metadata."""
    if value is None:
        return None
    if isinstance(value, bool):
        raise CatalogError(f"{label} must be a positive integer")
    if isinstance(value, int):
        text = str(value)
    elif isinstance(value, str):
        text = value.strip()
    else:
        raise CatalogError(f"{label} must be a positive integer")
    if not text:
        return None
    match = re.fullmatch(r"(\d+)\s*(?:/\s*(\d+))?", text)
    if not match:
        raise CatalogError(f"{label} must be a positive integer or n/total")
    number = int(match.group(1))
    total = int(match.group(2)) if match.group(2) else None
    if number == 0 and total is None:
        return None
    if number < 1 or (maximum is not None and number > maximum):
        raise CatalogError(f"{label} is outside the allowed range")
    if total is not None and not 1 <= total <= 999:
        raise CatalogError(f"{label} has an invalid total")
    if total is not None and number > total:
        raise CatalogError(f"{label} exceeds its total")
    return number, total


def position_text(parts):
    if parts is None:
        return ""
    return str(parts[0]) if parts[1] is None else f"{parts[0]}/{parts[1]}"


def position_expected(value, label):
    parts = position_parts(value, label)
    return parts, position_text(parts)


def position_target(value, field, label):
    if isinstance(value, bool):
        raise CatalogError(f"{label} must be a positive integer")
    if isinstance(value, int):
        number = value
    elif isinstance(value, str) and re.fullmatch(r"\d+", value.strip()):
        number = int(value.strip())
    else:
        raise CatalogError(f"{label} must be a positive integer")
    if not 1 <= number <= POSITION_LIMITS[field]:
        raise CatalogError(f"{label} must be between 1 and {POSITION_LIMITS[field]}")
    return number, str(number)


def position_tag_matches(expected, current):
    if expected is None:
        return current is None
    if current is None or current[0] != expected[0]:
        return False
    return expected[1] is None or current[1] == expected[1]


def position_jellyfin_matches(expected, current):
    if expected is None:
        return current is None
    return current is not None and current[0] == expected[0]


def position_target_tag(current, target):
    total = current[1] if current else None
    return f"{target}/{total}" if total is not None else str(target)


def metadata_issue(row):
    problems = []
    if not (row.get("Name") or "").strip():
        problems.append("track_missing_title")
    if not names(row.get("Artists")):
        problems.append("track_missing_artist")
    album = (row.get("Album") or "").strip()
    if not album:
        problems.append("track_missing_album")
    elif album.casefold() == "needs metadata review":
        problems.append("track_review_album")
    return problems


def music_albums(api):
    """Fetch album rows with Overview when the live API supports it."""
    if getattr(api, "music_id", None):
        return api.get("/Items", ParentId=api.music_id, Recursive="true",
                       IncludeItemTypes="MusicAlbum", Fields="Path,ProviderIds,Overview")["Items"]
    return api.music("MusicAlbum")


def audit_library(api, state, media):
    """Build a complete read-only snapshot of the current Music library."""
    state = Path(state)
    media = Path(media).resolve(strict=True)
    library = (media / "music").resolve(strict=True)
    issues = []
    tracks = api.music("Audio")
    albums = music_albums(api)

    generated_error = None
    try:
        generated = load_generated(state)
    except CatalogError as error:
        generated, generated_error = {}, str(error)
        issues.append({"kind": "generated_artwork_invalid", "detail": generated_error})

    published_error = None
    try:
        published = read_json(state / "published.json", "published.json", {})
        if not isinstance(published, dict):
            raise CatalogError("published.json must contain an object")
    except CatalogError as error:
        published, published_error = {}, str(error)
        issues.append({"kind": "published_manifest_invalid", "detail": published_error})

    folders_on_disk = scan_folders(library, issues)
    track_rows = []
    track_counts = Counter()
    missing_metadata = 0
    for row in sorted(tracks, key=lambda item: (item.get("Path") or "", item.get("Id") or "")):
        raw = row.get("Path")
        entry = {
            "id": row.get("Id"),
            "path": None,
            "title": (row.get("Name") or "").strip(),
            "album": (row.get("Album") or "").strip(),
            "album_id": row.get("AlbumId"),
            "artists": names(row.get("Artists")),
            "track": row.get("IndexNumber"),
            "disc": row.get("ParentIndexNumber"),
        }
        problems = metadata_issue(row)
        if problems:
            missing_metadata += 1
            for kind in problems:
                issues.append({"kind": kind, "id": row.get("Id"), "path": raw})
        if raw:
            try:
                relative, normalized = library_parts(raw)
            except CatalogError:
                issues.append({"kind": "track_path_outside_library", "id": row.get("Id"), "path": raw})
            else:
                entry["path"] = normalized
                path = host_path(media, relative)
                track_counts[path.parent] += 1
                if path.is_symlink() or not path.is_file():
                    issues.append({"kind": "track_file_missing_or_symlink", "path": normalized})
        else:
            issues.append({"kind": "track_path_missing", "id": row.get("Id")})
        track_rows.append(entry)

    album_by_path = {}
    album_rows = []
    for row in sorted(albums, key=lambda item: (item.get("Path") or "", item.get("Id") or "")):
        raw = row.get("Path")
        overview = (row.get("Overview") or "").strip()
        entry = {
            "id": row.get("Id"),
            "path": None,
            "name": (row.get("Name") or "").strip(),
            "artists": names(row.get("AlbumArtists")) or names(row.get("Artists")),
            "primary": bool((row.get("ImageTags") or {}).get("Primary")),
            "overview": overview,
            "overview_present": bool(overview),
            "track_count": sum(1 for track in tracks if track.get("AlbumId") == row.get("Id")),
        }
        if raw:
            try:
                relative, normalized = library_parts(raw)
            except CatalogError:
                issues.append({"kind": "album_path_outside_library", "id": row.get("Id"), "path": raw})
            else:
                entry["path"] = normalized
                path = host_path(media, relative)
                if path.is_symlink() or not path.is_dir():
                    issues.append({"kind": "album_folder_missing_or_symlink", "path": normalized})
                elif path not in album_by_path:
                    album_by_path[path] = row
                else:
                    issues.append({"kind": "duplicate_album_folder", "path": normalized})
        else:
            issues.append({"kind": "album_path_missing", "id": row.get("Id")})
        album_rows.append(entry)

    folder_rows = []
    for folder in sorted(set(folders_on_disk) | set(album_by_path), key=lambda item: str(item)):
        if library not in folder.parents and folder != library:
            issues.append({"kind": "folder_outside_library", "path": str(folder)})
            continue
        relative = folder.relative_to(library).as_posix()
        album = album_by_path.get(folder)
        images, unsafe_images = image_files(folder)
        record = generated.get(relative)
        fallback = import_module("music-artwork").generated_cover(folder, record) if isinstance(record, dict) else None
        other_images = [path.name for path in images if path != fallback]
        primary = bool((album.get("ImageTags") or {}).get("Primary")) if album else False
        if unsafe_images:
            issues.append({"kind": "unsafe_image_file", "path": f"{LIBRARY_CONTAINER}/{relative}",
                           "files": unsafe_images})
        if fallback:
            status = "generated_fallback"
        elif isinstance(record, dict):
            status = "generated_provenance_mismatch"
            issues.append({"kind": "generated_fallback_missing_or_changed",
                           "path": f"{LIBRARY_CONTAINER}/{relative}"})
        elif images:
            status = "local_cover"
        elif primary:
            status = "provider_image"
        elif album or folders_on_disk.get(folder, {}).get("audio"):
            status = "unindexed_audio" if not album else "missing_image"
        else:
            status = "empty"
        if album and not folders_on_disk.get(folder, {}).get("audio"):
            issues.append({"kind": "album_without_audio_folder", "path": f"{LIBRARY_CONTAINER}/{relative}"})
        if not album and folders_on_disk.get(folder, {}).get("audio"):
            issues.append({"kind": "audio_folder_not_indexed", "path": f"{LIBRARY_CONTAINER}/{relative}"})
        try:
            nfo = read_album_nfo(folder)
            nfo_state = nfo_summary(nfo)
        except CatalogError as error:
            nfo_state = {"present": (folder / NFO_NAME).exists(), "valid": False, "error": str(error)}
            issues.append({"kind": "album_nfo_unusable", "path": f"{LIBRARY_CONTAINER}/{relative}",
                           "detail": str(error)})
        folder_rows.append({
            "path": f"{LIBRARY_CONTAINER}/{relative}",
            "folder": relative,
            "album": (album.get("Name") or "").strip() if album else None,
            "artist": "; ".join(names(album.get("AlbumArtists")) or names(album.get("Artists"))) if album else "",
            "artist_names": names(album.get("AlbumArtists")) or names(album.get("Artists")) if album else [],
            "album_id": album.get("Id") if album else None,
            "overview": (album.get("Overview") or "") if album else "",
            "tracks": track_counts.get(folder, 0),
            "nfo": nfo_state,
            "primary": primary,
            "images": [path.name for path in images],
            "unsafe_images": unsafe_images,
            "other_images": other_images,
            "generated_record": record if isinstance(record, dict) else None,
            "generated_fallback": {
                "file": fallback.name,
                "sha256": digest_file(fallback),
                "bytes": fallback.stat().st_size,
            } if fallback else None,
            "status": status,
        })

    known_relative = {row["folder"] for row in folder_rows}
    inactive_generated = []
    for relative in sorted(generated):
        if relative in known_relative:
            continue
        try:
            parts, _ = library_parts(f"{LIBRARY_CONTAINER}/{relative}")
            folder = host_path(media, parts)
        except CatalogError:
            folder = None
        record = generated[relative]
        if (folder is not None and folder.is_dir() and folder.resolve() == folder
                and isinstance(record, dict)
                and import_module("music-artwork").generated_cover(folder, record)):
            inactive_generated.append(relative)
        else:
            issues.append({"kind": "generated_entry_without_folder", "folder": relative})

    manifest_missing = 0
    for video, row in sorted(published.items(), key=lambda item: str(item[0])):
        raw = row.get("path") if isinstance(row, dict) else None
        try:
            relative, normalized = library_parts(raw)
        except CatalogError:
            manifest_missing += 1
            issues.append({"kind": "manifest_path_invalid", "video": video})
            continue
        path = host_path(media, relative)
        if path.is_symlink() or not path.is_file():
            manifest_missing += 1
            issues.append({"kind": "manifest_file_missing", "video": video, "path": normalized})

    summary = {
        "tracks": len(track_rows),
        "albums": len(album_rows),
        "tracks_missing_metadata": missing_metadata,
        "albums_with_primary": sum(1 for row in album_rows if row["primary"]),
        "albums_without_primary": sum(1 for row in album_rows if not row["primary"]),
        "albums_missing_overview": sum(1 for row in album_rows if not row["overview_present"]),
        "albums_with_nfo": sum(1 for row in folder_rows if row["album_id"] and row["nfo"]["present"]),
        "albums_with_nfo_description": sum(
            1 for row in folder_rows if row["album_id"] and row["nfo"].get("description")
        ),
        "folders_on_disk": len(folders_on_disk),
        "generated_fallbacks": sum(1 for row in folder_rows if row["status"] == "generated_fallback"),
        "inactive_generated_fallbacks": len(inactive_generated),
        "generated_provenance_mismatch": sum(1 for row in folder_rows if row["status"] == "generated_provenance_mismatch"),
        "local_covers": sum(1 for row in folder_rows if row["status"] == "local_cover"),
        "provider_images": sum(1 for row in folder_rows if row["status"] == "provider_image"),
        "missing_images": sum(1 for row in folder_rows if row["status"] == "missing_image"),
        "unindexed_audio_folders": sum(1 for row in folder_rows if row["status"] == "unindexed_audio"),
        "manifest_missing": manifest_missing,
        "issues": len(issues),
    }
    review_albums = [
        {
            "path": row["path"],
            "album": row["album"],
            "artist": row["artist"],
            "tracks": row["tracks"],
            "album_id": row["album_id"],
            "overview_present": next((album["overview_present"] for album in album_rows
                                      if album["path"] == row["path"]), False),
            "nfo_present": row["nfo"]["present"],
            "nfo_description_present": bool(row["nfo"].get("description")),
            "generated_fallback": row["generated_fallback"],
        }
        for row in folder_rows
        if row["status"] == "generated_fallback" and not row["other_images"] and row["album_id"]
    ]
    return {
        "version": 1,
        "generated_at": now(),
        "library": {"container": LIBRARY_CONTAINER, "host": str(library)},
        "summary": summary,
        "generated_artwork_ok": generated_error is None,
        "published_manifest_ok": published_error is None,
        "issues": issues,
        "folders": folder_rows,
        "albums": album_rows,
        "tracks": track_rows,
        "review_albums": review_albums,
    }


def _text(value, label, maximum=1_000):
    if not isinstance(value, str) or not value.strip():
        raise CatalogError(f"{label} must be a non-empty string")
    if len(value) > maximum or "\x00" in value:
        raise CatalogError(f"{label} is too long or contains a NUL")
    return value.strip()


def _description_expected(value, label):
    if not isinstance(value, str):
        raise CatalogError(f"{label} must be a string; empty is allowed")
    if len(value) > MAX_DESCRIPTION or "\x00" in value:
        raise CatalogError(f"{label} is too long or contains a NUL")
    return value


def _evidence(value):
    if not isinstance(value, (str, list, dict)):
        raise CatalogError("evidence must be a non-empty string, list, or object")
    if not value:
        raise CatalogError("evidence must be present and non-empty")
    try:
        encoded = json.dumps(value, ensure_ascii=False, sort_keys=True)
    except (TypeError, ValueError) as error:
        raise CatalogError("evidence must be JSON-serializable") from error
    if len(encoded) > MAX_EVIDENCE:
        raise CatalogError("evidence is too large")
    return value


def _url(value, label):
    value = _text(value, label, MAX_URL)
    if any(ord(character) < 0x20 or ord(character) == 0x7f or character.isspace()
           for character in value):
        raise CatalogError(f"{label} must not contain whitespace or control characters")
    try:
        parts = urlsplit(value)
    except ValueError as error:
        raise CatalogError(f"{label} is not a valid URL") from error
    if parts.scheme.casefold() != "https" or not parts.hostname:
        raise CatalogError(f"{label} must be HTTPS with a hostname")
    if parts.username is not None or parts.password is not None:
        raise CatalogError(f"{label} must not contain credentials")
    try:
        if parts.port not in (None, 443):
            raise CatalogError(f"{label} must use the default HTTPS port")
    except ValueError as error:
        raise CatalogError(f"{label} has an invalid port") from error
    host = parts.hostname.casefold().rstrip(".")
    if ("." not in host or host == "localhost"
            or host.endswith((".local", ".internal", ".lan", ".home", ".localhost"))):
        raise CatalogError(f"{label} points at a private host")
    try:
        ip_address(host.strip("[]"))
    except ValueError:
        pass
    else:
        raise CatalogError(f"{label} must use a public hostname, not an IP address")
    return value


def host_allowed(host):
    host = host.casefold().rstrip(".")
    for allowed in IMAGE_HOSTS:
        if allowed.startswith("*."):
            suffix = allowed[1:]
            if host.endswith(suffix) and host != suffix[1:]:
                return True
        elif host == allowed:
            return True
    return False


def validate_image_url(value):
    value = _url(value, "image_url")
    host = urlsplit(value).hostname.casefold().rstrip(".")
    if not host_allowed(host):
        raise ImagePolicyError(f"image_url host is not on the reviewed allowlist: {host}")
    return value


def validate_source_url(value):
    return _url(value, "source_url")


def public_addresses(hostname, port=443, resolver=socket.getaddrinfo):
    try:
        answers = resolver(hostname, port, type=socket.SOCK_STREAM)
    except OSError as error:
        raise ImagePolicyError(f"image host could not be resolved: {hostname}") from error
    addresses = []
    for answer in answers:
        address = answer[4][0].split("%", 1)[0]
        try:
            parsed = ip_address(address)
        except ValueError as error:
            raise ImagePolicyError(f"image host resolved to an invalid address: {hostname}") from error
        if not parsed.is_global:
            raise ImagePolicyError(f"image host resolved to a non-public address: {hostname}")
        addresses.append(address)
    if not addresses:
        raise ImagePolicyError(f"image host has no public address: {hostname}")
    return addresses


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_OPENER = build_opener(_NoRedirect)


def open_url(request, timeout=18):
    return _OPENER.open(request, timeout=timeout)


def _jpeg_shape(data):
    if len(data) < MIN_IMAGE_BYTES:
        raise ImagePolicyError("image is smaller than the minimum review size")
    if len(data) > MAX_IMAGE_BYTES:
        raise ImagePolicyError("image exceeds the maximum review size")
    if not data.startswith(b"\xff\xd8\xff") or not data.rstrip(b"\x00").endswith(b"\xff\xd9"):
        raise ImagePolicyError("image is not a complete JPEG")


def decode_jpeg(data):
    _jpeg_shape(data)
    subprocess.run(
        ["docker", "exec", "-i", "jellyfin", "/usr/lib/jellyfin-ffmpeg/ffmpeg", "-nostdin",
         "-hide_banner", "-loglevel", "error", "-xerror", "-i", "pipe:0", "-frames:v", "1",
         "-f", "null", "-"],
        input=data, check=True, timeout=20,
    )


def fetch_image(url, *, opener=open_url, resolver=socket.getaddrinfo, decoder=None):
    """Fetch a bounded JPEG without following an unvalidated redirect."""
    current = url
    for _ in range(MAX_REDIRECTS + 1):
        validate_image_url(current)
        public_addresses(urlsplit(current).hostname.casefold().rstrip("."), resolver=resolver)
        request = Request(current, headers={"User-Agent": USER_AGENT, "Accept": "image/jpeg"})
        try:
            response = opener(request, timeout=18)
        except HTTPError as error:
            location = error.headers.get("Location") if error.headers else None
            error.close()
            if error.code in {301, 302, 303, 307, 308} and location:
                current = urljoin(current, location)
                continue
            raise ImagePolicyError(f"image request failed with HTTP {error.code}") from None
        except (URLError, HTTPException, OSError) as error:
            raise ImagePolicyError(f"image request failed: {type(error).__name__}") from error
        with response:
            if response.status != 200:
                raise ImagePolicyError(f"image request returned HTTP {response.status}")
            content_type = (response.headers.get_content_type() or "").casefold()
            if content_type != "image/jpeg":
                raise ImagePolicyError(f"image response has an unsupported type: {content_type or 'unknown'}")
            length = response.headers.get("Content-Length")
            if length:
                try:
                    declared = int(length)
                except ValueError:
                    raise ImagePolicyError("image response has an invalid Content-Length") from None
                if declared > MAX_IMAGE_BYTES:
                    raise ImagePolicyError("image response declares an oversized payload")
            data = response.read(MAX_IMAGE_BYTES + 1)
        if len(data) > MAX_IMAGE_BYTES:
            raise ImagePolicyError("image response exceeds the maximum review size")
        _jpeg_shape(data)
        (decoder or decode_jpeg)(data)
        return data
    raise ImagePolicyError("image request exceeded the redirect limit")


def load_approved(path):
    payload = read_json(path, "approved JSON")
    if not isinstance(payload, dict):
        raise CatalogError("approved JSON must contain an object")
    if payload.get("version") not in (None, 1):
        raise CatalogError("approved JSON version must be 1 when present")
    candidates = payload.get("candidates", [])
    corrections = payload.get("corrections", [])
    if not isinstance(candidates, list) or not isinstance(corrections, list):
        raise CatalogError("candidates and corrections must be lists")
    if not candidates and not corrections:
        raise CatalogError("approved JSON contains no candidates or corrections")

    seen = {}
    clean_candidates = []
    for index, candidate in enumerate(candidates):
        label = f"candidates[{index}]"
        if not isinstance(candidate, dict):
            raise CatalogError(f"{label} must be an object")
        relative, normalized = library_parts(candidate.get("path"))
        if not relative:
            raise CatalogError(f"{label}.path must name an album folder")
        item = {
            "path": normalized,
            "image_url": validate_image_url(candidate.get("image_url")),
            "source_url": validate_source_url(candidate.get("source_url")),
            "album": _text(candidate.get("album"), f"{label}.album", 500),
            "artist": _text(candidate.get("artist"), f"{label}.artist", 500),
            "evidence": _evidence(candidate.get("evidence")),
        }
        pinned = candidate.get("image_sha256") or candidate.get("sha256")
        if pinned:
            value = _text(pinned, f"{label}.image_sha256", 64).casefold()
            if not re.fullmatch(r"[0-9a-f]{64}", value):
                raise CatalogError(f"{label}.image_sha256 must be a SHA-256 hex digest")
            item["image_sha256"] = value
        fingerprint = (item["path"], item["image_url"], item["album"], item["artist"],
                       item.get("image_sha256"))
        if fingerprint in seen:
            continue
        if item["path"] in {key[0] for key in seen}:
            raise CatalogError(f"more than one cover candidate targets {item['path']}")
        seen[fingerprint] = item
        clean_candidates.append(item)

    seen_corrections = set()
    clean_corrections = []
    for index, correction in enumerate(corrections):
        label = f"corrections[{index}]"
        if not isinstance(correction, dict):
            raise CatalogError(f"{label} must be an object")
        relative, normalized = library_parts(correction.get("path"))
        scope = "track" if Path(normalized).suffix.casefold() in AUDIO_SUFFIXES else "album"
        field = _text(correction.get("field"), f"{label}.field", 40).casefold()
        if not re.fullmatch(r"[a-z0-9_]+", field):
            raise CatalogError(f"{label}.field must be a lowercase field name")
        field = "description" if field in ALBUM_DESCRIPTION_FIELDS else field
        if scope == "track" and field in POSITION_FIELDS:
            expected_parts, expected = position_expected(
                correction.get("expected"), f"{label}.expected")
            target, value = position_target(correction.get("value"), field, f"{label}.value")
            if expected_parts is not None and expected_parts[0] == target:
                raise CatalogError(f"{label} is a no-op correction")
        elif scope == "album" and field == "description":
            expected = _description_expected(correction.get("expected"), f"{label}.expected")
            value = plain_description(correction.get("value"), f"{label}.value")
        else:
            expected = _text(correction.get("expected"), f"{label}.expected", 1_000)
            value = _text(correction.get("value"), f"{label}.value", 1_000)
        if expected == value:
            raise CatalogError(f"{label} is a no-op correction")
        item = {
            "path": normalized,
            "scope": scope,
            "field": field,
            "expected": expected,
            "value": value,
            "source_url": validate_source_url(correction.get("source_url")),
            "evidence": _evidence(correction.get("evidence")),
        }
        identity = (item["path"], item["field"], item["expected"], item["value"])
        if identity in seen_corrections:
            continue
        if (item["path"], item["field"]) in {(key[0], key[1]) for key in seen_corrections}:
            raise CatalogError(f"more than one correction targets {item['path']} field {item['field']}")
        seen_corrections.add(identity)
        clean_corrections.append(item)

    return {"version": 1, "candidates": clean_candidates, "corrections": clean_corrections}


@contextmanager
def library_lock(state, exclusive):
    path = Path(state) / "publish.lock"
    if not exclusive and not path.exists():
        # A read-only audit must not create state merely to take a shared lock.
        yield
        return
    try:
        handle = path.open("a" if exclusive else "r")
    except OSError as error:
        raise CatalogError(f"cannot open the shared publish lock: {path}") from error
    with handle:
        try:
            fcntl.flock(handle, (fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH) | fcntl.LOCK_NB)
        except BlockingIOError:
            raise CatalogError("another music import or artwork operation holds publish.lock") from None
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def load_journal(state):
    path = Path(state) / "catalog-review-journal.json"
    if not path.exists():
        return {"version": JOURNAL_VERSION, "operations": {}}
    value = read_json(path, "catalog review journal")
    if not isinstance(value, dict) or not isinstance(value.get("operations"), dict):
        raise CatalogError("catalog review journal must contain an operations object")
    if any(not isinstance(key, str) or not isinstance(entry, dict)
           for key, entry in value["operations"].items()):
        raise CatalogError("catalog review journal contains an invalid operation")
    value.setdefault("version", JOURNAL_VERSION)
    return value


def journal_update(state, journal, key, entry, status, detail=None, **updates):
    entry.update(updates)
    entry["status"] = status
    entry["updated_at"] = now()
    history = entry.setdefault("history", [])
    history.append({"at": entry["updated_at"], "status": status, "detail": detail})
    del history[:-40]
    journal["operations"][key] = entry
    atomic_write_json(Path(state) / "catalog-review-journal.json", journal)


def cover_key(candidate):
    return "cover:" + digest_bytes((candidate["path"] + "\0" + candidate["image_url"]).encode())[:20]


def correction_key(correction):
    value = "\0".join(str(correction[key]) for key in ("path", "field", "expected", "value"))
    return "correction:" + digest_bytes(value.encode())[:20]


def folder_for(candidate, media):
    relative, _ = library_parts(candidate["path"])
    folder = host_path(media, relative)
    try:
        resolved = folder.resolve(strict=True)
    except OSError as error:
        raise CatalogError(f"album folder is missing: {candidate['path']}") from error
    if resolved != folder or not folder.is_dir():
        raise CatalogError("album folder must be a real directory, not a symlink")
    return folder


def backup_file(state, key, source):
    """Copy a file to private backup storage and verify the copy's digest."""
    source = Path(source)
    state = Path(state)
    root = state / "catalog-review-backups"
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(root, 0o700)
    kind = "cover" if key.startswith("cover:") else "correction"
    directory = root / f"{kind}-{digest_bytes(key.encode())[:20]}"
    if directory.is_symlink():
        raise CatalogError("backup directory must not be a symlink")
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(directory, 0o700)
    destination = directory / (source.name + ".bak")
    source_digest = digest_file(source)
    if destination.exists():
        if destination.is_symlink() or digest_file(destination) != source_digest:
            raise CatalogError("an existing backup conflicts with the verified source")
    else:
        fd, temporary = tempfile.mkstemp(prefix=".backup-", suffix=".tmp", dir=directory)
        temporary = Path(temporary)
        checksum = sha256()
        try:
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, "wb") as output, source.open("rb") as stream:
                for block in iter(lambda: stream.read(1024 * 1024), b""):
                    checksum.update(block)
                    output.write(block)
                output.flush()
                os.fsync(output.fileno())
            if checksum.hexdigest() != source_digest:
                raise CatalogError("source changed while it was being backed up")
            os.replace(temporary, destination)
            fsync_directory(directory)
        finally:
            if temporary.exists():
                temporary.unlink()
    if digest_file(destination) != source_digest:
        raise CatalogError("backup digest verification failed")
    metadata = {
        "source": str(source),
        "sha256": source_digest,
        "bytes": destination.stat().st_size,
        "created_at": now(),
    }
    atomic_write_json(directory / "backup.json", metadata)
    return {"path": str(destination), "sha256": source_digest, "bytes": metadata["bytes"]}


def _install_image(folder, destination, data, replace):
    folder = Path(folder)
    destination = Path(destination)
    descriptor, temporary = tempfile.mkstemp(prefix=".catalog-cover-", suffix=".tmp", dir=folder)
    temporary = Path(temporary)
    try:
        os.fchmod(descriptor, 0o664)
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        if replace:
            os.replace(temporary, destination)
        else:
            try:
                os.link(temporary, destination)
            except FileExistsError:
                raise CatalogError("cover.jpg appeared while the verified image was being installed") from None
        fsync_directory(folder)
    finally:
        if temporary.exists():
            temporary.unlink()
    if digest_file(destination) != digest_bytes(data):
        raise CatalogError("installed cover digest verification failed")


def _remove_generated(folder, fallback, record, expected_digest):
    if not fallback:
        return False
    fallback = Path(fallback)
    if not fallback.exists():
        return False
    current = import_module("music-artwork").generated_cover(Path(folder), record)
    if current != fallback or digest_file(fallback) != expected_digest:
        raise CatalogError("generated fallback changed before it could be removed")
    fallback.unlink()
    fsync_directory(folder)
    return True


def _clear_generated_record(state, relative, record):
    """Remove only the exact provenance record replaced by this operation."""
    if not record:
        return
    try:
        current = load_generated(state)
    except CatalogError:
        return
    if current.get(relative) != record:
        return
    del current[relative]
    atomic_write_json(Path(state) / "generated-artwork.json", current)


def _primary_matches(api, album_id, expected_digest):
    try:
        data = api.request(f"/Items/{album_id}/Images/Primary")
    except HTTPError as error:
        if error.code == 404:
            return False
        raise
    return digest_bytes(data) == expected_digest


def refresh_album(api, album_id, expected_digest, *, sleep=time.sleep, timeout=60, interval=5):
    api.request(f"/Items/{album_id}/Refresh", "POST",
                metadataRefreshMode="None", imageRefreshMode="FullRefresh")
    deadline = time.monotonic() + max(0, timeout)
    while True:
        if _primary_matches(api, album_id, expected_digest):
            return True
        if time.monotonic() >= deadline:
            return False
        sleep(interval)


def album_overview(api, album_id):
    row = api.get(f"/Items/{album_id}", Fields="Overview")
    value = row.get("Overview")
    if value is None:
        return ""
    if not isinstance(value, str):
        raise CatalogError("jellyfin_overview_not_text")
    return value


def refresh_album_description(api, album_id, value, *, expected="", sleep=time.sleep,
                              timeout=60, interval=5):
    # FullRefresh applies a new Overview when the current one is empty. For a
    # non-empty Overview, Jellyfin's Default mode merges existing metadata back
    # into the provider result before replacement, avoiding replaceAllMetadata.
    mode = "Default" if expected else "FullRefresh"
    api.request(f"/Items/{album_id}/Refresh", "POST",
                metadataRefreshMode=mode, imageRefreshMode="None")
    deadline = time.monotonic() + max(0, timeout)
    while True:
        observed = album_overview(api, album_id)
        if observed == value:
            return True, observed
        if time.monotonic() >= deadline:
            return False, observed
        sleep(interval)


def _description_result(correction, status, reason=None, **extra):
    value = _correction_result(correction, status, reason, **extra)
    return value


def _nfo_has_description(entry, value):
    if not entry.get("nfo_path"):
        return False
    try:
        nfo = read_album_nfo(Path(entry["nfo_path"]).parent)
    except CatalogError:
        return False
    return nfo["present"] and nfo["description"] == value


def _finish_description(api, state, journal, key, entry, correction, album_id, backup, *,
                        sleep=time.sleep, timeout=60, interval=5):
    value = correction["value"]

    def durable_result(status, reason, observed):
        journal_update(state, journal, key, entry, status,
                       "Jellyfin Overview verified" if status == "verified"
                       else "Jellyfin Overview or album.nfo not yet durable",
                       jellyfin_overview=observed, nfo_sha256=entry.get("after_sha256"))
        return _description_result(correction, status, reason,
                                   nfo_path=entry.get("nfo_path"),
                                   nfo_sha256=entry.get("after_sha256"), backup=backup,
                                   jellyfin_overview=observed)

    try:
        observed = album_overview(api, album_id)
        if observed == value:
            if _nfo_has_description(entry, value):
                return durable_result("verified", None, observed)
            return durable_result("refresh_pending", "nfo_missing_or_changed_after_write", observed)
        verified, observed = refresh_album_description(
            api, album_id, value, expected=correction["expected"],
            sleep=sleep, timeout=timeout, interval=interval)
    except (HTTPError, OSError, URLError, CatalogError) as error:
        journal_update(state, journal, key, entry, "refresh_pending",
                       f"{type(error).__name__}: {error}")
        return _description_result(correction, "refresh_pending", f"{type(error).__name__}",
                                   nfo_path=entry.get("nfo_path"),
                                   nfo_sha256=entry.get("after_sha256"), backup=backup)
    if verified and not _nfo_has_description(entry, value):
        return durable_result("refresh_pending", "nfo_missing_or_changed_after_refresh", observed)
    return durable_result("verified" if verified else "refresh_pending",
                          None if verified else "jellyfin_overview_not_updated", observed)


def apply_album_description(api, state, media, correction, folder_row, journal, *,
                            sleep=time.sleep, timeout=60, interval=5):
    key = correction_key(correction)
    entry = journal["operations"].get(key)
    folder = folder_for(correction, media)
    nfo_path = folder / NFO_NAME
    value, expected = correction["value"], correction["expected"]
    album_id = folder_row.get("album_id")
    if not album_id:
        return _description_result(correction, "hold", "album_not_indexed")
    try:
        nfo = read_album_nfo(folder)
    except CatalogError as error:
        return _description_result(correction, "hold", f"nfo_unusable:{error}")

    # Resume a write that completed before its journal transition.
    if entry and nfo["present"] and nfo["description"] == value:
        if entry.get("before_nfo"):
            backup = entry.get("backup")
            if (not backup or not Path(backup["path"]).exists()
                    or digest_file(Path(backup["path"])) != entry["before_nfo"].get("sha256")):
                return _description_result(correction, "hold", "nfo_backup_missing")
        after_sha = entry.get("after_sha256") or digest_file(nfo_path)
        if entry.get("status") in {"prepared", "failed"}:
            journal_update(state, journal, key, entry, "nfo_written",
                           "Resumed existing album.nfo description", after_sha256=after_sha)
        return _finish_description(api, state, journal, key, entry, correction, album_id,
                                   entry.get("backup"), sleep=sleep, timeout=timeout,
                                   interval=interval)

    if entry and entry.get("status") == "verified":
        return _description_result(correction, "hold", "verified_nfo_changed")
    if entry and entry.get("status") in {"nfo_written", "refresh_pending"}:
        return _description_result(correction, "hold", "nfo_changed_since_write")
    if entry and entry.get("before_nfo") and not nfo["present"]:
        return _description_result(correction, "hold", "nfo_missing_since_prepared")

    try:
        observed = album_overview(api, album_id)
    except (HTTPError, OSError, URLError, CatalogError) as error:
        return _description_result(correction, "hold", f"jellyfin_overview_unreadable:{type(error).__name__}")
    if observed != expected:
        return _description_result(correction, "hold",
                                   "jellyfin_description_does_not_match_expected",
                                   jellyfin_overview=observed)
    if nfo["locked"] or "overview" in nfo["locked_fields"]:
        return _description_result(correction, "hold", "nfo_overview_locked",
                                   nfo=nfo_summary(nfo))
    if nfo["description"] != expected:
        return _description_result(correction, "hold",
                                   "nfo_description_does_not_match_expected",
                                   nfo_description=nfo["description"])
    if nfo["description"] == value:
        return _description_result(correction, "hold", "description_present_without_journal")

    before = None
    backup = None
    if nfo["present"]:
        before = {"path": str(nfo_path), "sha256": nfo["sha256"], "bytes": nfo["bytes"]}
        backup = entry.get("backup") if entry else None
        if (not backup or not Path(backup["path"]).exists()
                or digest_file(Path(backup["path"])) != nfo["sha256"]):
            try:
                backup = backup_file(state, key, nfo_path)
            except (CatalogError, OSError) as error:
                return _description_result(correction, "hold", f"nfo_backup_failed:{type(error).__name__}")
        if backup["sha256"] != nfo["sha256"]:
            return _description_result(correction, "hold", "nfo_backup_digest_mismatch")

    if not entry:
        entry = {
            "kind": "correction", "scope": "album", "field": "description",
            "path": correction["path"], "album_id": album_id, "nfo_path": str(nfo_path),
            "expected": expected, "value": value, "source_url": correction["source_url"],
            "evidence": correction["evidence"], "created_nfo": not nfo["present"],
            "created_at": now(), "attempts": 0,
        }
    entry["attempts"] = int(entry.get("attempts", 0)) + 1
    journal_update(state, journal, key, entry, "prepared", "NFO backup verified",
                   before_nfo=before, backup=backup, nfo_path=str(nfo_path),
                   album_id=album_id)

    try:
        fresh = read_album_nfo(folder)
        if fresh["present"] != nfo["present"] or (
                fresh["present"] and fresh["sha256"] != nfo["sha256"]):
            raise CatalogError("album.nfo_changed_during_backup")
        if fresh["present"] and fresh["description"] != expected:
            raise CatalogError("album.nfo_description_changed_during_backup")
        data = nfo_bytes_with_description(fresh, value)
        atomic_write(nfo_path, data, fresh.get("mode", 0o664))
        after_sha = digest_file(nfo_path)
        written = read_album_nfo(folder)
        if not written["present"] or written["description"] != value:
            raise CatalogError("album.nfo_readback_failed")
    except (CatalogError, OSError, ValueError) as error:
        journal_update(state, journal, key, entry, "failed", f"{type(error).__name__}: {error}")
        return _description_result(correction, "failed", f"{type(error).__name__}: {error}",
                                   nfo_path=str(nfo_path), backup=backup)
    journal_update(state, journal, key, entry, "nfo_written", "album.nfo description written",
                   after_sha256=after_sha)
    return _finish_description(api, state, journal, key, entry, correction, album_id,
                               backup, sleep=sleep, timeout=timeout, interval=interval)


def _cover_result(candidate, status, reason=None, **extra):
    value = {"kind": "cover", "path": candidate["path"], "status": status,
             "image_url": candidate["image_url"]}
    if reason:
        value["reason"] = reason
    value.update(extra)
    return value


def _finish_cover(api, state, journal, key, entry, candidate, album_id, image_digest, backup, *,
                  sleep=time.sleep, timeout=60, interval=5):
    try:
        if _primary_matches(api, album_id, image_digest):
            if entry.get("status") != "verified":
                journal_update(state, journal, key, entry, "verified", "Jellyfin Primary already current")
            return _cover_result(candidate, "verified", image_sha256=image_digest,
                                 backup=backup)
        verified = refresh_album(api, album_id, image_digest, sleep=sleep,
                                 timeout=timeout, interval=interval)
    except (HTTPError, OSError, URLError) as error:
        journal_update(state, journal, key, entry, "refresh_pending", f"{type(error).__name__}: {error}")
        return _cover_result(candidate, "refresh_pending", f"{type(error).__name__}",
                             backup=backup, image_sha256=image_digest)
    status = "verified" if verified else "refresh_pending"
    journal_update(state, journal, key, entry, status,
                   "Jellyfin Primary verified" if verified else "Jellyfin Primary not served yet")
    return _cover_result(candidate, status, None if verified else "primary_not_served",
                         backup=backup, image_sha256=image_digest)


def apply_cover(api, state, media, candidate, folder_row, journal, generated, *,
                fetch=fetch_image, sleep=time.sleep, timeout=60, interval=5, decoder=decode_jpeg):
    key = cover_key(candidate)
    entry = journal["operations"].get(key)
    folder = folder_for(candidate, media)
    cover = folder / "cover.jpg"

    if folder_row.get("album") != candidate["album"]:
        return _cover_result(candidate, "hold", "album_name_changed")
    joined_artists = folder_row.get("artist") or ""
    album_artists = (set(folder_row.get("artist_names") or ())
                     | {joined_artists} | {value for value in joined_artists.split("; ") if value})
    if candidate["artist"] not in album_artists:
        return _cover_result(candidate, "hold", "artist_credit_changed")
    if not folder_row.get("album_id"):
        return _cover_result(candidate, "hold", "album_not_indexed")

    recorded = entry.get("image_sha256") if entry else None
    installed = bool(recorded and cover.is_file() and not cover.is_symlink()
                     and digest_file(cover) == recorded)
    if entry and entry.get("status") == "verified" and not installed:
        return _cover_result(candidate, "hold", "verified_cover_changed")

    relative, _, fallback = generated_for(folder, generated, media)
    record = generated.get(relative) if isinstance(generated.get(relative), dict) else None
    images, unsafe = image_files(folder)
    if unsafe:
        return _cover_result(candidate, "hold", "unsafe_local_image")

    # A prior run may already have installed the cover. Resume from the journal
    # even though the current audit now calls the folder a local cover.
    if installed:
        if fallback == cover:
            return _cover_result(candidate, "hold", "generated_fallback_still_installed")
        if fallback:
            before = entry.get("before") or {}
            if before.get("sha256") != digest_file(fallback):
                return _cover_result(candidate, "hold", "generated_fallback_changed")
            try:
                _remove_generated(folder, fallback, record, before["sha256"])
            except (CatalogError, OSError) as error:
                return _cover_result(candidate, "failed", f"{type(error).__name__}: {error}",
                                     backup=entry.get("backup"), image_sha256=recorded)
            journal_update(state, journal, key, entry, "fallback_removed",
                           "Generated fallback removed on resume")
        result = _finish_cover(api, state, journal, key, entry, candidate, folder_row["album_id"],
                               recorded, entry.get("backup"), sleep=sleep,
                               timeout=timeout, interval=interval)
        if result["status"] in {"verified", "refresh_pending"}:
            _clear_generated_record(state, relative, record)
        return result

    if folder_row.get("status") != "generated_fallback":
        return _cover_result(candidate, "hold", "not_a_verified_generated_fallback")
    if folder_row.get("other_images"):
        return _cover_result(candidate, "hold", "other_local_image_present")
    other = [path for path in images if path != fallback and path.name != "cover.jpg"]
    if other:
        return _cover_result(candidate, "hold", "other_local_image_present")
    if fallback is None:
        return _cover_result(candidate, "hold", "generated_fallback_not_verified")
    before_digest = digest_file(fallback)
    if (folder_row.get("generated_fallback") or {}).get("sha256") != before_digest:
        return _cover_result(candidate, "hold", "generated_fallback_changed")
    try:
        primary = api.request(f"/Items/{folder_row['album_id']}/Images/Primary")
    except HTTPError as error:
        if error.code != 404:
            raise
    else:
        if digest_bytes(primary) != before_digest:
            return _cover_result(candidate, "hold", "primary_is_not_the_generated_fallback")
    if cover.exists() and fallback != cover:
        return _cover_result(candidate, "hold", "existing_cover_conflict")

    try:
        data = fetch(candidate["image_url"], decoder=decoder)
    except (CatalogError, OSError, ValueError, subprocess.SubprocessError) as error:
        return _cover_result(candidate, "hold", f"image_rejected:{type(error).__name__}")
    image_digest = digest_bytes(data)
    if candidate.get("image_sha256") and candidate["image_sha256"] != image_digest:
        return _cover_result(candidate, "hold", "image_digest_mismatch")
    if entry and entry.get("image_sha256") and entry["image_sha256"] != image_digest:
        return _cover_result(candidate, "hold", "image_changed_since_prepared")
    if cover.exists() and fallback != cover:
        return _cover_result(candidate, "hold", "existing_cover_conflict")
    if fallback == cover and digest_file(cover) == image_digest:
        return _cover_result(candidate, "hold", "image_identical_to_generated_fallback")

    if not entry:
        entry = {
            "kind": "cover",
            "path": candidate["path"],
            "image_url": candidate["image_url"],
            "source_url": candidate["source_url"],
            "album": candidate["album"],
            "artist": candidate["artist"],
            "evidence": candidate["evidence"],
            "created_at": now(),
            "attempts": 0,
        }
    entry["attempts"] = int(entry.get("attempts", 0)) + 1
    backup = entry.get("backup")
    if fallback and fallback.exists():
        if not backup or not Path(backup["path"]).exists() or digest_file(Path(backup["path"])) != before_digest:
            try:
                backup = backup_file(state, key, fallback)
            except (CatalogError, OSError) as error:
                return _cover_result(candidate, "hold", f"backup_failed:{type(error).__name__}")
        if backup["sha256"] != before_digest:
            return _cover_result(candidate, "hold", "backup_digest_mismatch")
    if import_module("music-artwork").generated_cover(folder, record) != fallback \
            or digest_file(fallback) != before_digest:
        return _cover_result(candidate, "hold", "generated_fallback_changed")
    before = {"file": fallback.name, "sha256": before_digest} if fallback else None
    journal_update(state, journal, key, entry, "prepared", "Backup verified",
                   backup=backup, before=before, image_sha256=image_digest,
                   image_bytes=len(data), album_id=folder_row["album_id"],
                   generated_record=record)

    try:
        if fallback == cover:
            _install_image(folder, cover, data, replace=True)
        elif not cover.exists():
            _install_image(folder, cover, data, replace=False)
        elif digest_file(cover) != image_digest:
            raise CatalogError("cover.jpg changed before installation")
        journal_update(state, journal, key, entry, "covered", "Cover installed")
        if fallback and fallback != cover:
            _remove_generated(folder, fallback, record, before_digest)
            journal_update(state, journal, key, entry, "fallback_removed", "Generated fallback removed")
    except (CatalogError, OSError, subprocess.SubprocessError) as error:
        journal_update(state, journal, key, entry, "failed", f"{type(error).__name__}: {error}")
        return _cover_result(candidate, "failed", f"{type(error).__name__}: {error}",
                             backup=backup, image_sha256=image_digest)

    result = _finish_cover(api, state, journal, key, entry, candidate, folder_row["album_id"],
                           image_digest, backup, sleep=sleep, timeout=timeout, interval=interval)
    if result["status"] in {"verified", "refresh_pending"}:
        _clear_generated_record(state, relative, record)
    return result


def source_tags(container):
    return import_module("music-recover-titles").tags(container)


def audio_hash(container):
    return import_module("music-publish").audio_hash(FFMPEG, container)


def rewrite_tags(source, output, options):
    subprocess.run([*FFMPEG, "-i", source, "-map", "0:a:0", "-map_metadata", "-1",
                    "-c:a", "copy", *options, "-n", output], check=True, timeout=60)


def _correction_result(correction, status, reason=None, **extra):
    value = {"kind": "correction", "path": correction["path"], "scope": correction.get("scope", "track"),
             "field": correction["field"], "status": status}
    if reason:
        value["reason"] = reason
    value.update(extra)
    return value


def _artist_names(value):
    return [part.strip() for part in value.split("\x1f") if part.strip()]


def _artist_matches(observed, desired):
    observed_text = "; ".join(observed).replace("\x1f", "; ")
    desired_text = "; ".join(desired).replace("\x1f", "; ")
    return observed == desired or observed_text == desired_text


def _sync_audio_item(api, track_id, field, value):
    """Apply only a field Jellyfin's non-replacing audio refresh cannot update.

    Jellyfin 12.4 keeps non-empty Audio.Artists and non-null
    IndexNumber/ParentIndexNumber when ReplaceAllMetadata is false. This sends
    the full fetched DTO back through the supported item-update endpoint so
    unrelated metadata, identity, NFOs and images remain untouched.
    """
    body = api.get(f"/Items/{track_id}")
    if not isinstance(body, dict) or body.get("Id") != track_id:
        raise CatalogError("jellyfin_item_unavailable")
    if body.get("LockData") or body.get("IsLocked"):
        raise CatalogError("jellyfin_item_locked")
    locked = {str(value).casefold() for value in (body.get("LockedFields") or [])}
    if field == "artist" and {"artists", "cast"} & locked:
        raise CatalogError("jellyfin_artists_locked")
    if field in POSITION_FIELDS and (
            {"indexnumber", "tracknumber", "parentindexnumber"} & locked):
        raise CatalogError("jellyfin_position_locked")
    if field == "artist":
        desired = _artist_names(value)
        if not desired:
            raise CatalogError("jellyfin_artist_empty")
        body["Artists"] = desired
        body["ArtistItems"] = [{"Name": name} for name in desired]
        people = [person for person in (body.get("People") or [])
                  if not (isinstance(person, dict) and person.get("Type") == "Artist")]
        people.extend({"Name": name, "Type": "Artist"} for name in desired)
        body["People"] = people
    elif field in POSITION_FIELDS:
        body[POSITION_JELLYFIN_KEYS[field]] = int(value)
    else:
        raise CatalogError(f"jellyfin_item_field_unsupported:{field}")
    api.request(f"/Items/{track_id}", "POST", body=body)
    row = api.get(f"/Items/{track_id}")
    if field == "artist":
        observed = names(row.get("Artists"))
        items = names(row.get("ArtistItems"))
        people = names([person for person in (row.get("People") or [])
                        if isinstance(person, dict) and person.get("Type") == "Artist"])
        if (not _artist_matches(observed, desired)
                or (items and not _artist_matches(items, desired))
                or (people and not _artist_matches(people, desired))):
            raise CatalogError("jellyfin_artist_readback_failed")
    else:
        observed = position_parts(
            row.get(POSITION_JELLYFIN_KEYS[field]) if POSITION_JELLYFIN_KEYS[field] in row
            else row.get(field), f"Jellyfin {field}")
        expected = position_parts(value, f"expected {field}")
        if expected is None or observed is None or observed[0] != expected[0]:
            raise CatalogError("jellyfin_position_readback_failed")
    return True


def refresh_track(api, track_id, field, value, *, sleep=time.sleep, timeout=60, interval=5):
    # Jellyfin 12.4's non-replacing audio refresh keeps a non-empty Artists and
    # a non-null IndexNumber/ParentIndexNumber. Use the supported item update
    # endpoint for those fields instead of ReplaceAllMetadata.
    if field == "artist" or field in POSITION_FIELDS:
        return _sync_audio_item(api, track_id, field, value)
    api.request(f"/Items/{track_id}/Refresh", "POST",
                metadataRefreshMode="FullRefresh", imageRefreshMode="None")
    deadline = time.monotonic() + max(0, timeout)
    while True:
        if track_value(api.get(f"/Items/{track_id}"), field) == value:
            return True
        if time.monotonic() >= deadline:
            return False
        sleep(interval)


def _finish_position(api, state, journal, key, entry, correction, track_id, target,
                     backup, after_hash, *, sleep=time.sleep, timeout=60, interval=5):
    field = correction["field"]
    try:
        current = position_parts(track_value(api.get(f"/Items/{track_id}"), field),
                                 f"Jellyfin {field}")
        if current is not None and current[0] == target:
            journal_update(state, journal, key, entry, "verified",
                           "Jellyfin position already current", jellyfin_position=position_text(current))
            return _correction_result(correction, "verified", backup=backup,
                                      after_sha256=after_hash,
                                      jellyfin_position=position_text(current))
        verified = refresh_track(api, track_id, field, str(target),
                                 sleep=sleep, timeout=timeout, interval=interval)
    except (HTTPError, OSError, URLError, CatalogError) as error:
        journal_update(state, journal, key, entry, "refresh_pending",
                       f"{type(error).__name__}: {error}")
        return _correction_result(correction, "refresh_pending", f"{type(error).__name__}",
                                  backup=backup, after_sha256=after_hash)
    status = "verified" if verified else "refresh_pending"
    journal_update(state, journal, key, entry, status,
                   "Jellyfin position verified" if verified else "Jellyfin position not updated yet")
    return _correction_result(correction, status, None if verified else "jellyfin_position_not_refreshed",
                              backup=backup, after_sha256=after_hash)


def apply_position_correction(api, state, media, correction, track_row, journal, *,
                              tags=source_tags, hasher=audio_hash, rewriter=rewrite_tags,
                              sleep=time.sleep, timeout=60, interval=5):
    key = correction_key(correction)
    entry = journal["operations"].get(key)
    field = correction["field"]
    relative, _ = library_parts(correction["path"])
    path = host_path(media, relative)
    library = (Path(media) / "music").resolve(strict=True)
    if path.is_symlink() or not path.is_file():
        return _correction_result(correction, "hold", "audio_file_missing_or_symlink")
    try:
        if path.resolve(strict=True) != path or library not in path.parents:
            return _correction_result(correction, "hold", "audio_path_symlink_or_outside_library")
    except OSError:
        return _correction_result(correction, "hold", "audio_file_unreadable")
    if not track_row or not track_row.get("id"):
        return _correction_result(correction, "hold", "track_not_indexed")
    container = container_path(media, path)
    try:
        current_tags = tags(container)
    except (CatalogError, OSError, ValueError, subprocess.SubprocessError) as error:
        return _correction_result(correction, "hold", f"source_tags_unreadable:{type(error).__name__}")
    try:
        tag_state = position_parts(current_tags.get(field), f"source {field}")
    except CatalogError as error:
        return _correction_result(correction, "hold", f"source_position_invalid:{error}")
    if entry and "position_total" in entry and (
            (tag_state[1] if tag_state else None) != entry["position_total"]):
        return _correction_result(correction, "hold", "source_tag_total_changed",
                                  source_tag=position_text(tag_state))
    try:
        expected_state = position_parts(correction["expected"], f"expected {field}")
    except CatalogError as error:
        return _correction_result(correction, "hold", f"expected_position_invalid:{error}")
    try:
        target = int(correction["value"])
    except (TypeError, ValueError):
        return _correction_result(correction, "hold", "target_position_invalid")
    if not 1 <= target <= POSITION_LIMITS[field]:
        return _correction_result(correction, "hold", "target_position_out_of_range")
    try:
        jellyfin_row = api.get(f"/Items/{track_row['id']}")
        jelly_state = position_parts(track_value(jellyfin_row, field), f"Jellyfin {field}")
    except (HTTPError, OSError, URLError, CatalogError) as error:
        return _correction_result(correction, "hold", f"jellyfin_position_unreadable:{type(error).__name__}")

    target_total = tag_state[1] if tag_state else (
        expected_state[1] if expected_state else None)
    target_tag = position_target_tag(tag_state, target) if tag_state else (
        f"{target}/{target_total}" if target_total is not None else str(target))
    target_state = (target, target_total)
    tag_target = tag_state is not None and tag_state == target_state
    tag_match = position_tag_matches(expected_state, tag_state)
    jelly_target = jelly_state is not None and jelly_state[0] == target
    jelly_match = position_jellyfin_matches(expected_state, jelly_state)
    if expected_state is None:
        expected_ok = tag_state is None and jelly_state is None
    else:
        # Either side may be empty for a backfill, but every present side must
        # match; both sides empty cannot prove the requested current value.
        expected_ok = ((tag_state is not None or jelly_state is not None)
                       and (tag_state is None or tag_match)
                       and (jelly_state is None or jelly_match))
    jelly_ok = jelly_target or jelly_match or jelly_state is None

    if entry and entry.get("status") == "verified":
        if not entry.get("after_sha256") or digest_file(path) != entry["after_sha256"]:
            return _correction_result(correction, "hold", "verified_audio_changed")
        if not tag_target:
            return _correction_result(correction, "hold", "verified_source_tag_changed")
        if not jelly_ok:
            return _correction_result(correction, "hold", "jellyfin_value_does_not_match_expected",
                                      jellyfin_position=position_text(jelly_state))
        return _finish_position(api, state, journal, key, entry, correction, track_row["id"],
                                target, entry.get("backup"), entry["after_sha256"],
                                sleep=sleep, timeout=timeout, interval=interval)

    if tag_target:
        if jelly_ok:
            if not entry or not entry.get("before_sha256"):
                return _correction_result(correction, "hold", "original_backup_missing")
            if (not entry.get("backup") or not Path(entry["backup"]["path"]).exists()
                    or digest_file(Path(entry["backup"]["path"])) != entry["before_sha256"]):
                return _correction_result(correction, "hold", "original_backup_missing")
            after_hash = entry.get("after_sha256") or digest_file(path)
            journal_update(state, journal, key, entry, "rewritten",
                           "Resumed existing position tag", after_sha256=after_hash)
            return _finish_position(api, state, journal, key, entry, correction, track_row["id"],
                                    target, entry.get("backup"), after_hash,
                                    sleep=sleep, timeout=timeout, interval=interval)
        return _correction_result(correction, "hold", "jellyfin_value_does_not_match_expected",
                                  jellyfin_position=position_text(jelly_state))
    if not expected_ok:
        if tag_state is not None and not tag_match:
            return _correction_result(correction, "hold", "source_tag_does_not_match_expected",
                                      source_tag=position_text(tag_state))
        if jelly_state is not None and not jelly_match:
            return _correction_result(correction, "hold", "jellyfin_value_does_not_match_expected",
                                      jellyfin_position=position_text(jelly_state))
        return _correction_result(correction, "hold", "position_expected_not_present")
    if target_total is not None and target > target_total:
        return _correction_result(correction, "hold", "target_exceeds_source_total",
                                  source_tag=position_text(tag_state))

    if not entry:
        entry = {
            "kind": "correction", "path": correction["path"], "field": field,
            "expected": correction["expected"], "value": correction["value"],
            "position_total": target_total, "source_url": correction["source_url"],
            "evidence": correction["evidence"], "created_at": now(), "attempts": 0,
        }
    entry["attempts"] = int(entry.get("attempts", 0)) + 1
    before_hash = entry.get("before_sha256") or digest_file(path)
    backup = entry.get("backup")
    valid_backup = bool(backup and Path(backup["path"]).exists()
                        and digest_file(Path(backup["path"])) == before_hash)
    if not valid_backup:
        try:
            backup = backup_file(state, key, path)
        except (CatalogError, OSError) as error:
            return _correction_result(correction, "hold", f"backup_failed:{type(error).__name__}")
        if backup["sha256"] != before_hash:
            return _correction_result(correction, "hold", "backup_digest_mismatch")
    journal_update(state, journal, key, entry, "prepared", "Audio backup verified",
                   backup=backup, before_sha256=before_hash, position_total=target_total)

    expected_tags = dict(current_tags)
    expected_tags[field] = target_tag
    excluded = {"encoder", "major_brand", "minor_version", "compatible_brands"}
    options = [
        argument for name, value in expected_tags.items()
        if value is not None and name not in excluded
        for argument in ("-metadata", f"{name}={value}")
    ]
    with tempfile.TemporaryDirectory(prefix=".catalog-review-", dir=media) as staging:
        output = Path(staging) / ("track" + path.suffix)
        output_container = container_path(media, output)
        try:
            rewriter(container, output_container, options)
            updated = tags(output_container)
            for name in ("title", "album", "artist"):
                if expected_tags.get(name) and updated.get(name) != expected_tags[name]:
                    raise CatalogError(f"source tag validation failed for {name}")
            updated_tag = position_parts(updated.get(field), f"rewritten {field}")
            if updated_tag != target_state:
                total_key = "tracktotal" if field == "track" else "disctotal"
                split_total = (updated.get(total_key) or "").strip()
                if not (target_total is not None and updated_tag is not None
                        and updated_tag[0] == target and updated_tag[1] is None
                        and split_total == str(target_total)):
                    raise CatalogError("source position validation failed")
            if hasher(output_container) != hasher(container):
                raise CatalogError("compressed audio hash changed during position correction")
        except (CatalogError, OSError, ValueError, subprocess.SubprocessError) as error:
            journal_update(state, journal, key, entry, "failed", f"{type(error).__name__}: {error}")
            return _correction_result(correction, "failed", f"{type(error).__name__}: {error}",
                                      backup=backup)
        if digest_file(path) != before_hash:
            journal_update(state, journal, key, entry, "failed", "Audio changed during correction")
            return _correction_result(correction, "hold", "audio_changed_during_correction",
                                      backup=backup)
        output.chmod(stat.S_IMODE(path.stat().st_mode))
        os.replace(output, path)
        fsync_directory(path.parent)
    after_hash = digest_file(path)
    journal_update(state, journal, key, entry, "rewritten", "Source position corrected",
                   after_sha256=after_hash, position_total=target_total)
    return _finish_position(api, state, journal, key, entry, correction, track_row["id"],
                            target, backup, after_hash, sleep=sleep, timeout=timeout,
                            interval=interval)


def apply_correction(api, state, media, correction, track_row, journal, *,
                     tags=source_tags, hasher=audio_hash, rewriter=rewrite_tags,
                     sleep=time.sleep, timeout=60, interval=5):
    key = correction_key(correction)
    entry = journal["operations"].get(key)
    if correction.get("scope", "track") == "album":
        return _correction_result(correction, "hold", "album_scope_requires_track_corrections")
    if correction["field"] not in FIELDS:
        return _correction_result(correction, "hold", "field_not_persistable")
    if correction["field"] in POSITION_FIELDS:
        return apply_position_correction(api, state, media, correction, track_row, journal,
                                         tags=tags, hasher=hasher, rewriter=rewriter,
                                         sleep=sleep, timeout=timeout, interval=interval)
    relative, _ = library_parts(correction["path"])
    path = host_path(media, relative)
    library = (Path(media) / "music").resolve(strict=True)
    if path.is_symlink() or not path.is_file():
        return _correction_result(correction, "hold", "audio_file_missing_or_symlink")
    try:
        if path.resolve(strict=True) != path or library not in path.parents:
            return _correction_result(correction, "hold", "audio_path_symlink_or_outside_library")
    except OSError:
        return _correction_result(correction, "hold", "audio_file_unreadable")
    if not track_row or not track_row.get("id"):
        return _correction_result(correction, "hold", "track_not_indexed")
    container = container_path(media, path)
    try:
        current_tags = tags(container)
    except (CatalogError, OSError, ValueError, subprocess.SubprocessError) as error:
        return _correction_result(correction, "hold", f"source_tags_unreadable:{type(error).__name__}")
    current_tag = current_tags.get(correction["field"])
    current_jellyfin = track_value(api.get(f"/Items/{track_row['id']}"), correction["field"])

    if entry and entry.get("status") == "verified":
        if not entry.get("after_sha256") or digest_file(path) != entry["after_sha256"]:
            return _correction_result(correction, "hold", "verified_audio_changed")
        if current_tag == correction["value"] and current_jellyfin == correction["value"]:
            return _correction_result(correction, "verified", source_sha256=entry.get("after_sha256"))
        if current_tag != correction["value"]:
            return _correction_result(correction, "hold", "verified_source_tag_changed")
    if current_tag == correction["value"] and current_jellyfin in {correction["expected"], correction["value"]}:
        if not entry:
            entry = {
                "kind": "correction",
                "path": correction["path"],
                "field": correction["field"],
                "expected": correction["expected"],
                "value": correction["value"],
                "source_url": correction["source_url"],
                "evidence": correction["evidence"],
                "created_at": now(),
                "attempts": 0,
            }
    elif current_tag != correction["expected"]:
        return _correction_result(correction, "hold", "source_tag_does_not_match_expected")
    elif current_jellyfin != correction["expected"]:
        return _correction_result(correction, "hold", "jellyfin_value_does_not_match_expected")

    if not entry:
        entry = {
            "kind": "correction",
            "path": correction["path"],
            "field": correction["field"],
            "expected": correction["expected"],
            "value": correction["value"],
            "source_url": correction["source_url"],
            "evidence": correction["evidence"],
            "created_at": now(),
            "attempts": 0,
        }
    entry["attempts"] = int(entry.get("attempts", 0)) + 1
    already_written = current_tag == correction["value"]
    before_hash = entry.get("before_sha256") if already_written and entry.get("before_sha256") else digest_file(path)
    backup = entry.get("backup")
    valid_backup = bool(backup and Path(backup["path"]).exists()
                        and digest_file(Path(backup["path"])) == before_hash)
    if not valid_backup:
        if already_written:
            return _correction_result(correction, "hold", "original_backup_missing")
        try:
            backup = backup_file(state, key, path)
        except (CatalogError, OSError) as error:
            return _correction_result(correction, "hold", f"backup_failed:{type(error).__name__}")
        if backup["sha256"] != before_hash:
            return _correction_result(correction, "hold", "backup_digest_mismatch")
    journal_update(state, journal, key, entry, "prepared", "Audio backup verified",
                   backup=backup, before_sha256=before_hash)

    if already_written:
        after_hash = digest_file(path)
    else:
        expected_tags = dict(current_tags)
        expected_tags[correction["field"]] = correction["value"]
        excluded = {"encoder", "major_brand", "minor_version", "compatible_brands"}
        options = [
            argument for name, value in expected_tags.items()
            if value is not None and name not in excluded
            for argument in ("-metadata", f"{name}={value}")
        ]
        with tempfile.TemporaryDirectory(prefix=".catalog-review-", dir=media) as staging:
            output = Path(staging) / ("track" + path.suffix)
            output_container = container_path(media, output)
            try:
                rewriter(container, output_container, options)
                updated = tags(output_container)
                for name in ("title", "album", "artist"):
                    if expected_tags.get(name) and updated.get(name) != expected_tags[name]:
                        raise CatalogError(f"source tag validation failed for {name}")
                if updated.get(correction["field"]) != correction["value"]:
                    raise CatalogError("source tag validation failed for the corrected field")
                if hasher(output_container) != hasher(container):
                    raise CatalogError("compressed audio hash changed during tag correction")
            except (CatalogError, OSError, ValueError, subprocess.SubprocessError) as error:
                journal_update(state, journal, key, entry, "failed", f"{type(error).__name__}: {error}")
                return _correction_result(correction, "failed", f"{type(error).__name__}: {error}",
                                          backup=backup)
            if digest_file(path) != before_hash:
                journal_update(state, journal, key, entry, "failed", "Audio changed during correction")
                return _correction_result(correction, "hold", "audio_changed_during_correction",
                                          backup=backup)
            output.chmod(stat.S_IMODE(path.stat().st_mode))
            os.replace(output, path)
            fsync_directory(path.parent)
        after_hash = digest_file(path)
    journal_update(state, journal, key, entry, "rewritten", "Source tags corrected",
                   after_sha256=after_hash)

    try:
        verified = refresh_track(api, track_row["id"], correction["field"], correction["value"],
                                 sleep=sleep, timeout=timeout, interval=interval)
    except (HTTPError, OSError, URLError, CatalogError) as error:
        journal_update(state, journal, key, entry, "refresh_pending", f"{type(error).__name__}: {error}")
        return _correction_result(correction, "refresh_pending", f"{type(error).__name__}",
                                  backup=backup, after_sha256=after_hash)
    status = "verified" if verified else "refresh_pending"
    journal_update(state, journal, key, entry, status,
                   "Jellyfin field verified" if verified else "Jellyfin field not refreshed yet")
    return _correction_result(correction, status, None if verified else "jellyfin_not_refreshed",
                              backup=backup, after_sha256=after_hash)


def review_approved(approved, report, journal=None):
    folders = {row["path"]: row for row in report["folders"]}
    tracks = {row["path"]: row for row in report["tracks"] if row.get("path")}
    journal = journal or {"operations": {}}
    review = {"covers": [], "corrections": []}
    for candidate in approved["candidates"]:
        folder = folders.get(candidate["path"])
        entry = journal["operations"].get(cover_key(candidate))
        if not folder:
            review["covers"].append(_cover_result(candidate, "hold", "album_folder_not_indexed"))
        elif folder["album"] != candidate["album"]:
            review["covers"].append(_cover_result(candidate, "hold", "album_name_changed"))
        elif candidate["artist"] not in (set(folder.get("artist_names") or ()) | {folder["artist"]}
                                         | {value for value in folder["artist"].split("; ") if value}):
            review["covers"].append(_cover_result(candidate, "hold", "artist_credit_changed"))
        elif folder["unsafe_images"]:
            review["covers"].append(_cover_result(candidate, "hold", "unsafe_local_image"))
        elif entry and entry.get("status") == "verified":
            cover = Path(report["library"]["host"]) / folder["folder"] / "cover.jpg"
            if cover.is_file() and not cover.is_symlink() and entry.get("image_sha256") \
                    and digest_file(cover) == entry["image_sha256"]:
                review["covers"].append(_cover_result(candidate, "already_verified",
                                                      image_sha256=entry["image_sha256"]))
            else:
                review["covers"].append(_cover_result(candidate, "hold", "verified_cover_changed"))
        elif folder["status"] != "generated_fallback":
            review["covers"].append(_cover_result(candidate, "hold", "not_a_verified_generated_fallback"))
        elif folder["other_images"]:
            review["covers"].append(_cover_result(candidate, "hold", "other_local_image_present"))
        elif not folder["album_id"]:
            review["covers"].append(_cover_result(candidate, "hold", "album_not_indexed"))
        else:
            review["covers"].append(_cover_result(candidate, "ready"))
    for correction in approved["corrections"]:
        track = tracks.get(correction["path"])
        folder = folders.get(correction["path"])
        entry = journal["operations"].get(correction_key(correction))
        if correction.get("scope", "track") == "album":
            if correction["field"] != "description":
                review["corrections"].append(_correction_result(
                    correction, "hold", "album_scope_requires_track_corrections"))
                continue
            if not folder:
                review["corrections"].append(_correction_result(correction, "hold", "album_folder_not_indexed"))
                continue
            if not folder.get("album_id"):
                review["corrections"].append(_correction_result(correction, "hold", "album_not_indexed"))
                continue
            try:
                nfo = read_album_nfo(Path(report["library"]["host"]) / folder["folder"])
            except CatalogError as error:
                review["corrections"].append(_correction_result(
                    correction, "hold", f"nfo_unusable:{error}"))
                continue
            if entry and entry.get("status") == "verified":
                if nfo["present"] and nfo["description"] == correction["value"] \
                        and folder["overview"] == correction["value"]:
                    review["corrections"].append(_correction_result(
                        correction, "already_verified", nfo_sha256=entry.get("after_sha256")))
                else:
                    review["corrections"].append(_correction_result(
                        correction, "hold", "verified_nfo_changed"))
            elif (entry and nfo["present"] and nfo["description"] == correction["value"]
                  and entry.get("status") in {"prepared", "nfo_written", "refresh_pending", "failed"}):
                review["corrections"].append(_correction_result(
                    correction, "ready", nfo_sha256=entry.get("after_sha256")))
            elif nfo["locked"] or "overview" in nfo["locked_fields"]:
                review["corrections"].append(_correction_result(
                    correction, "hold", "nfo_overview_locked", nfo=nfo_summary(nfo)))
            elif folder["overview"] != correction["expected"]:
                review["corrections"].append(_correction_result(
                    correction, "hold", "jellyfin_description_does_not_match_expected",
                    jellyfin_overview=folder["overview"]))
            elif nfo["description"] != correction["expected"]:
                review["corrections"].append(_correction_result(
                    correction, "hold", "nfo_description_does_not_match_expected",
                    nfo_description=nfo["description"]))
            else:
                review["corrections"].append(_correction_result(correction, "ready"))
        elif correction["field"] not in FIELDS:
            review["corrections"].append(_correction_result(correction, "hold", "field_not_persistable"))
        elif not track:
            review["corrections"].append(_correction_result(correction, "hold", "track_not_indexed"))
        elif correction["field"] in POSITION_FIELDS:
            try:
                expected = position_parts(correction["expected"], f"expected {correction['field']}")
                current = position_parts(track_value({
                    "IndexNumber": track.get("track"), "ParentIndexNumber": track.get("disc"),
                }, correction["field"]), f"Jellyfin {correction['field']}")
            except CatalogError as error:
                review["corrections"].append(_correction_result(
                    correction, "hold", f"jellyfin_position_unreadable:{error}"))
            else:
                if not position_jellyfin_matches(expected, current):
                    review["corrections"].append(_correction_result(
                        correction, "hold", "jellyfin_value_does_not_match_expected",
                        jellyfin_position=position_text(current)))
                else:
                    review["corrections"].append(_correction_result(correction, "ready"))
        elif track_value({"Name": track["title"], "Album": track["album"], "Artists": track["artists"]},
                         correction["field"]) != correction["expected"]:
            review["corrections"].append(_correction_result(correction, "hold", "jellyfin_value_does_not_match_expected"))
        else:
            review["corrections"].append(_correction_result(correction, "ready"))
    return review


def apply_approved(api, state, media, approved, report, *, fetch=fetch_image,
                   sleep=time.sleep, timeout=60, interval=5, decoder=decode_jpeg):
    journal = load_journal(state)
    folders = {row["path"]: row for row in report["folders"]}
    tracks = {row["path"]: row for row in report["tracks"] if row.get("path")}
    try:
        generated = load_generated(state)
        generated_ok = True
    except CatalogError as error:
        generated, generated_ok = {}, False
        generated_error = str(error)
    else:
        generated_error = None
    results = {"covers": [], "corrections": [], "journal": str(Path(state) / "catalog-review-journal.json")}
    if not generated_ok:
        results["generated_artwork_error"] = generated_error
    for candidate in approved["candidates"]:
        if not generated_ok:
            results["covers"].append(_cover_result(candidate, "hold", "generated_artwork_provenance_invalid"))
            continue
        folder = folders.get(candidate["path"])
        if not folder:
            results["covers"].append(_cover_result(candidate, "hold", "album_folder_not_indexed"))
            continue
        try:
            result = apply_cover(api, state, media, candidate, folder, journal, generated,
                                 fetch=fetch, sleep=sleep, timeout=timeout, interval=interval,
                                 decoder=decoder)
        except (CatalogError, OSError, ValueError, subprocess.SubprocessError) as error:
            result = _cover_result(candidate, "failed", f"{type(error).__name__}: {error}")
        results["covers"].append(result)
    for correction in approved["corrections"]:
        track = tracks.get(correction["path"])
        if correction.get("scope", "track") == "album":
            if correction["field"] != "description":
                results["corrections"].append(_correction_result(
                    correction, "hold", "album_scope_requires_track_corrections"))
                continue
            folder = folders.get(correction["path"])
            if not folder:
                results["corrections"].append(_correction_result(
                    correction, "hold", "album_folder_not_indexed"))
                continue
            try:
                result = apply_album_description(
                    api, state, media, correction, folder, journal,
                    sleep=sleep, timeout=timeout, interval=interval)
            except (CatalogError, OSError, ValueError, subprocess.SubprocessError) as error:
                result = _correction_result(correction, "failed", f"{type(error).__name__}: {error}")
            results["corrections"].append(result)
            continue
        if not track:
            results["corrections"].append(_correction_result(correction, "hold", "track_not_indexed"))
            continue
        try:
            result = apply_correction(api, state, media, correction, track, journal,
                                      sleep=sleep, timeout=timeout, interval=interval)
        except (CatalogError, OSError, ValueError, subprocess.SubprocessError) as error:
            result = _correction_result(correction, "failed", f"{type(error).__name__}: {error}")
        results["corrections"].append(result)
    return results


def summary_text(report):
    summary = report["summary"]
    lines = [
        f"Music catalog audit: {summary['tracks']} tracks, {summary['albums']} albums, "
        f"{summary['albums_with_primary']} indexed albums with a Primary image.",
        f"Artwork: {summary['generated_fallbacks']} verified generated fallbacks, "
        f"{summary['local_covers']} local covers, {summary['provider_images']} provider-only, "
        f"{summary['missing_images']} missing.",
        f"Metadata: {summary['tracks_missing_metadata']} tracks missing a title, artist, or album; "
        f"{summary['albums_missing_overview']} albums without a description; "
        f"{summary['albums_with_nfo']} album.nfo files, "
        f"{summary['albums_with_nfo_description']} with a local description; "
        f"{summary['manifest_missing']} manifest paths missing; {summary['issues']} total audit issues.",
    ]
    if report.get("review"):
        covers = report["review"]["covers"]
        corrections = report["review"]["corrections"]
        lines.append("Approved review: "
                     f"{sum(row['status'] == 'ready' for row in covers)}/{len(covers)} covers ready, "
                     f"{sum(row['status'] == 'ready' for row in corrections)}/{len(corrections)} "
                     "corrections ready (source tags are checked again on apply).")
        for row in covers + corrections:
            if row["status"] != "ready":
                lines.append(f"  HOLD {row.get('path')}: {row.get('reason', row['status'])}")
    if report.get("apply"):
        for kind in ("covers", "corrections"):
            counts = Counter(row["status"] for row in report["apply"][kind])
            lines.append(f"{kind.title()} applied: " + ", ".join(f"{value} {key}" for key, value in sorted(counts.items())))
            for row in report["apply"][kind]:
                if row["status"] in {"hold", "failed"}:
                    lines.append(f"  {row['status'].upper()} {row.get('path')}: {row.get('reason')}")
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", type=Path, default=Path("/data/apps/music"))
    parser.add_argument("--media", type=Path, default=Path("/data/apps/smb"))
    parser.add_argument("--approved", type=Path, help="Reviewed candidates and corrections JSON")
    parser.add_argument("--apply", action="store_true", help="Apply the approved JSON; default is audit only")
    parser.add_argument("--report", type=Path, help="Write the full JSON report to this private path")
    parser.add_argument("--json", action="store_true", help="Print the full JSON report instead of a summary")
    parser.add_argument("--refresh-timeout", type=float, default=60, help="Seconds to wait for Jellyfin")
    parser.add_argument("--refresh-interval", type=float, default=5, help="Seconds between Jellyfin checks")
    args = parser.parse_args()
    if args.apply and not args.approved:
        parser.error("--apply requires --approved FILE")
    if args.refresh_timeout < 0 or args.refresh_interval < 0:
        parser.error("refresh timeout and interval must not be negative")
    try:
        state = args.state.resolve(strict=True)
        media = args.media.resolve(strict=True)
        approved = load_approved(args.approved) if args.approved else None
        with library_lock(state, exclusive=args.apply):
            with local_jellyfin() as api:
                report = audit_library(api, state, media)
                report["mode"] = "apply" if args.apply else "audit"
                if args.approved:
                    report["approved_file"] = str(args.approved)
                if approved and not args.apply:
                    try:
                        journal = load_journal(state)
                    except CatalogError:
                        journal = {"operations": {}}
                    report["review"] = review_approved(approved, report, journal)
                elif approved:
                    report["apply"] = apply_approved(
                        api, state, media, approved, report, timeout=args.refresh_timeout,
                        interval=args.refresh_interval,
                    )
        if args.report:
            atomic_write_json(args.report, report)
        if args.json:
            print(json.dumps(report, indent=2, ensure_ascii=False))
        else:
            print(summary_text(report))
            if args.report:
                print(f"Full report: {args.report}")
    except (CatalogError, OSError, ValueError, subprocess.SubprocessError) as error:
        parser.exit(1, f"music catalog review: {error}\n")


if __name__ == "__main__":
    main()
