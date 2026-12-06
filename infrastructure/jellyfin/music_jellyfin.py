"""Private Jellyfin session and guarded playlist reconciliation for music imports."""

from contextlib import contextmanager
import json
import os
from pathlib import Path
import subprocess
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from uuid import uuid4


def write_json(path, value):
    temp = path.with_suffix(".tmp")
    with os.fdopen(os.open(temp, os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600), "w", encoding="utf-8") as file:
        json.dump(value, file, indent=2, ensure_ascii=False)
        file.write("\n")
    temp.replace(path)


class Jellyfin:
    def __init__(self, base):
        self.base = base.rstrip("/")
        self.headers = {
            "Authorization": f'MediaBrowser Client="Music import", Device="Homelab", DeviceId="{uuid4()}", Version="1.0"',
            "Content-Type": "application/json",
        }

    def request(self, path, method="GET", body=None, **query):
        url = self.base + path + ("?" + urlencode(query) if query else "")
        data = None if body is None else json.dumps(body).encode()
        with urlopen(Request(url, data, self.headers, method=method), timeout=40) as result:
            return result.read()

    def get(self, path, **query):
        return json.loads(self.request(path, **query))

    def music(self, kind):
        if not hasattr(self, "music_id"):
            library, = (row for row in self.get("/Library/VirtualFolders") if row["Name"] == "Music")
            self.music_id = library["ItemId"]
        return self.get("/Items", ParentId=self.music_id, Recursive="true",
                        IncludeItemTypes=kind, Fields="Path,ProviderIds")["Items"]

    def playlist_items(self, id):
        output = []
        while True:
            page = self.get(f"/Playlists/{id}/Items", UserId=self.user_id, StartIndex=len(output), Limit=200)
            output.extend(row["Id"] for row in page["Items"])
            if not page["Items"] or len(output) >= page["TotalRecordCount"]:
                return output


@contextmanager
def local_jellyfin():
    ip = subprocess.check_output(
        ["docker", "inspect", "-f", '{{(index .NetworkSettings.Networks "l3b").IPAddress}}', "jellyfin"],
        text=True, timeout=15,
    ).strip()
    env = os.environ.copy()
    if not env.get("OP_SERVICE_ACCOUNT_TOKEN"):
        env["OP_SERVICE_ACCOUNT_TOKEN"] = (Path.home() / ".config/op/service-account-token").read_text().strip()
    item = json.loads(subprocess.check_output(
        ["op", "item", "get", "Jellyfin", "--vault", "HomeLab", "--format", "json"], env=env, timeout=30,
    ))
    fields = {field["label"]: field.get("value") for field in item["fields"]}
    api = Jellyfin(f"http://{ip}:8096")
    session = json.loads(api.request("/Users/AuthenticateByName", "POST",
                                    {"Username": fields["username"], "Pw": fields["password"]}))
    api.user_id = session["User"]["Id"]
    api.headers["Authorization"] += ', Token="' + session["AccessToken"] + '"'
    try:
        yield api
    finally:
        try:
            api.request("/Sessions/Logout", "POST")
        except HTTPError as error:
            if error.code != 401:
                raise


def reconcile_playlist(api, journal, key, name, desired):
    """Only synchronize playlists created by this workflow; retain a crash journal."""
    saved = json.loads(journal.read_text()) if journal.exists() else {}
    entry = saved.get(key)
    if entry is None or "id" not in entry:
        existing = api.get("/Items", UserId=api.user_id, Recursive="true",
                           IncludeItemTypes="Playlist")["Items"]
        matches = [item["Id"] for item in existing if item["Name"].casefold() == name.casefold()]
        if matches:
            if (not entry or len(matches) != 1 or api.playlist_items(matches[0]) != entry["pending"]
                    or api.get(f"/Playlists/{matches[0]}")["OpenAccess"]):
                return "name_collision"
            id = matches[0]
        elif not desired:
            return "empty_export"
        else:
            saved[key] = {"pending": desired}
            write_json(journal, saved)
            created = api.request("/Playlists", "POST",
                                  {"Name": name, "Ids": desired, "UserId": api.user_id,
                                   "MediaType": "Audio", "IsPublic": False})
            id = json.loads(created)["Id"]
        entry = saved[key] = {"id": id, "last": api.playlist_items(id)}
        write_json(journal, saved)
    id = entry["id"]
    try:
        current = api.playlist_items(id)
    except HTTPError as error:
        if error.code == 404:
            return "managed_playlist_missing"
        raise
    if api.get(f"/Playlists/{id}")["OpenAccess"]:
        return "playlist_privacy_changed"
    if current not in (entry["last"], entry.get("pending")):
        return "playlist_edited"
    if current == desired:
        if entry != {"id": id, "last": desired}:
            saved[key] = {"id": id, "last": desired}
            write_json(journal, saved)
        return "verified"
    entry["pending"] = desired
    write_json(journal, saved)
    api.request(f"/Playlists/{id}", "POST", {"Ids": desired})
    if api.playlist_items(id) != desired:
        return "order_verification_failed"
    saved[key] = {"id": id, "last": desired}
    write_json(journal, saved)
    return "verified"
