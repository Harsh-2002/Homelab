"""Read ordered Spotify playlist exports without treating metadata as audio."""

import csv
import io
import json
from pathlib import Path
import re
import unicodedata
import zipfile


SPOTIFY_ID = re.compile(r"(?:spotify:track:|https://open\.spotify\.com/track/)([A-Za-z0-9]{22})(?:[?#].*)?")


def text_key(value):
    return " ".join(unicodedata.normalize("NFKC", value or "").casefold().split())


def spotify_track(uri, title, album, artist, duration=None, **extra):
    match = SPOTIFY_ID.fullmatch(uri or "")
    try:
        milliseconds = int(duration or 0)
    except (TypeError, ValueError):
        milliseconds = 0
    return {"id": f"spotify:track:{match[1]}" if match else None, "title": title or "",
            "album": album or "", "artist": artist or "", "duration_ms": milliseconds, **extra}


def spotify_csv(name, data):
    reader = csv.DictReader(io.StringIO(data, newline=""))
    if not {"Track URI", "Track Name", "Album Name", "Artist Name(s)"} <= set(reader.fieldnames or ()):
        raise ValueError(f"{name}: expected Exportify playlist columns")
    entries = []
    for row in reader:
        if not any(row.values()):
            continue
        entries.append(spotify_track(
            row.get("Track URI"), row.get("Track Name"), row.get("Album Name"), row.get("Artist Name(s)"),
            row.get("Track Duration (ms)") or row.get("Duration (ms)"), isrc=row.get("ISRC") or "",
            album_artist=row.get("Album Artist Name(s)") or "", track=row.get("Track Number") or "",
            disc=row.get("Disc Number") or "",
        ))
    return {Path(name).stem: entries}


def spotify_json(name, data):
    payload = json.loads(data)
    if not isinstance(payload, dict) or not isinstance(payload.get("playlists"), list):
        raise ValueError(f"{name}: expected Spotify account-data Playlist JSON, not listening history")
    result = {}
    for playlist in payload["playlists"]:
        title = playlist.get("name")
        if not title or title in result or not isinstance(playlist.get("items"), list):
            raise ValueError(f"{name}: missing or ambiguous playlist name or track list")
        entries = []
        for item in playlist["items"]:
            track = item.get("track") or {}
            entries.append(spotify_track(track.get("trackUri"), track.get("trackName"),
                                         track.get("albumName"), track.get("artistName")))
        result[title] = entries
    return result


def merge(target, source):
    for name, rows in source.items():
        if name in target and target[name] != rows:
            raise ValueError(f"Conflicting definitions for {name!r}; supply one current export per source playlist")
        target[name] = rows


def read_spotify(path):
    parse = {".csv": spotify_csv, ".json": spotify_json}
    if path.suffix.lower() == ".zip":
        result = {}
        with zipfile.ZipFile(path) as archive:
            for entry in archive.infolist():
                suffix = Path(entry.filename).suffix.lower()
                if entry.is_dir() or (suffix != ".csv" and not re.fullmatch(r"Playlist\d*\.json", Path(entry.filename).name, re.I)):
                    continue
                merge(result, parse[suffix](entry.filename, archive.read(entry).decode("utf-8-sig")))
        if not result:
            raise ValueError("No Spotify playlist files found in ZIP")
        return result
    if path.suffix.lower() not in parse:
        raise ValueError("Spotify input must be a CSV, playlist JSON or ZIP")
    return parse[path.suffix.lower()](path.name, path.read_text(encoding="utf-8-sig"))
