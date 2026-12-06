"""Fill missing artwork on touched Jellyfin albums without replacing existing images."""

from collections import defaultdict
import fcntl
from hashlib import sha256
from importlib import import_module
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
from urllib.error import HTTPError

from music_jellyfin import write_json


SCRIPTS = Path(__file__).parent
IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".avif", ".gif", ".tbn"}


def render(plan, output):
    env = os.environ.copy()
    cli = shutil.which("playwright-cli")
    if cli and not env.get("PLAYWRIGHT_CORE"):
        module = Path(cli).resolve().parent / "node_modules/playwright-core"
        if module.is_dir():
            env["PLAYWRIGHT_CORE"] = str(module)
    if not env.get("CHROMIUM_EXECUTABLE"):
        browsers = (Path.home() / ".cache/ms-playwright").glob("chromium-*/chrome-linux64/chrome")
        installed = sorted(browsers, key=lambda path: int(path.parents[1].name.split("-")[1]))
        if installed:
            env["CHROMIUM_EXECUTABLE"] = str(installed[-1])
    subprocess.run(["node", str(SCRIPTS / "music-cover-design.mjs"), str(plan), str(output)],
                   env=env, check=True, timeout=180)


def fill_artwork(api, state, media, tracks, wanted, metadata, official_limit):
    result = {"installed": 0, "verified": 0}
    albums = {track["AlbumId"] for track in tracks if track.get("Path") in wanted and track.get("AlbumId")}
    if not albums:
        return result
    library = (media / "music").resolve(strict=True)
    def missing_albums():
        return [row for row in api.music("MusicAlbum") if row["Id"] in albums
                and row.get("Path", "").startswith("/media/music/") and not row.get("ImageTags", {}).get("Primary")]

    with tempfile.TemporaryDirectory(prefix="music-cover-", dir=state) as staging:
        work = Path(staging)
        missing = missing_albums()
        if missing and official_limit:
            meta = work / "metadata.json"
            write_json(meta, metadata)
            folders = [arg for row in missing for arg in ("--folder", row["Path"].removeprefix("/media/music/"))]
            task = subprocess.run([sys.executable, str(SCRIPTS / "music-artwork.py"), "--metadata-json", str(meta),
                                   "--state", str(state), "--media", str(media), "--limit", str(official_limit),
                                   *folders], check=False)
            result["catalog_exit"] = task.returncode
        record = state / "generated-artwork.json"
        with (state / "publish.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            provenance = json.loads(record.read_text()) if record.exists() else {}
            group = defaultdict(set)
            for track in tracks:
                if track.get("AlbumId") in albums:
                    group[track["AlbumId"]].add(((track.get("Artists") or [""])[0]).split(";")[0].strip())
            plan = []
            targets = {}
            generated_cover = import_module("music-artwork").generated_cover
            for row in missing_albums():
                name = row["Path"].removeprefix("/media/music/")
                folder = (library / name).resolve(strict=True)
                if folder != library / name or library not in folder.parents:
                    raise ValueError("Album folder is outside Music")
                images = [file for file in folder.iterdir() if file.suffix.casefold() in IMAGE_EXTENSIONS]
                if images:
                    path = folder / "cover.jpg"
                    local = path if path.is_file() else generated_cover(folder, provenance.get(name, {}))
                    if local:
                        targets[row["Id"]] = sha256(local.read_bytes()).hexdigest()
                    continue
                review = name == "Needs metadata review"
                credits = group[row["Id"]]
                artist = next(iter(credits)) if len(credits) == 1 else ""
                plan.append({"key": name, "title": "Tracks in review" if review else row["Name"],
                             "artist": "RELEASE DETAILS PENDING" if review else artist, "review": review, "id": row["Id"]})
            if plan:
                write_json(work / "plan.json", plan)
                render(work / "plan.json", work / "rendered")
                for index, row in enumerate(plan):
                    data = (work / "rendered" / f"{index}.jpg").read_bytes()
                    if not (data.startswith(b"\xff\xd8\xff") and data.endswith(b"\xff\xd9")):
                        raise ValueError("Renderer returned an invalid JPEG")
                    folder = library / row["key"]
                    if any(file.suffix.casefold() in IMAGE_EXTENSIONS for file in folder.iterdir()):
                        continue
                    digest = sha256(data).hexdigest()
                    provenance[row["key"]] = {"file": "folder.jpg", "sha256": digest}
                    write_json(record, provenance)
                    with tempfile.NamedTemporaryFile(dir=folder, suffix=".tmp") as output:
                        output.write(data)
                        output.flush()
                        os.fchmod(output.fileno(), 0o664)
                        os.link(output.name, folder / "folder.jpg")
                    targets[row["id"]] = digest
                    result["installed"] += 1
        for id in targets:
            api.request(f"/Items/{id}/Refresh", "POST", metadataRefreshMode="None", imageRefreshMode="FullRefresh")
        for _ in range(12):
            for id in list(targets):
                try:
                    image = api.request(f"/Items/{id}/Images/Primary")
                except HTTPError as error:
                    if error.code != 404:
                        raise
                    continue
                if sha256(image).hexdigest() == targets[id]:
                    result["verified"] += 1
                    del targets[id]
            if not targets:
                break
            time.sleep(5)
        result["pending_refresh"] = len(targets)
    return result
