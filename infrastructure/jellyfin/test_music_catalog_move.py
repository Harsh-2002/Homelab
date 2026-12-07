import importlib
import json
from pathlib import Path
import tempfile
import unittest

move = importlib.import_module("music-catalog-move")

JPEG = b"reviewed-cover-bytes"


class MoveApi:
    def __init__(self, source_path, source_id, target_path, target_album_path,
                 target_album_id="album2", users=None, playlists=None, scan=True):
        self.source_path = source_path
        self.source_id = source_id
        self.target_path = target_path
        self.target_album_path = target_album_path
        self.target_album_id = target_album_id
        self.users = users or [
            {"Id": "user1", "Name": "Owner"},
            {"Id": "user2", "Name": "Guest"},
        ]
        self.playlists = playlists or {}
        self.scanned = False
        self.scan = scan
        self.requests = []

    def music(self, kind):
        if kind == "Audio":
            if self.scanned:
                return [{
                    "Id": "track2", "Name": "Song", "Album": "New Album",
                    "AlbumId": self.target_album_id, "Path": self.target_path,
                    "AlbumArtists": [{"Name": "Artist"}],
                    "IndexNumber": 10, "ParentIndexNumber": 1,
                }]
            return [{
                "Id": self.source_id, "Name": "Song", "Album": "Old Album",
                "Path": self.source_path, "IndexNumber": None,
            }]
        if kind == "MusicAlbum":
            if self.scanned:
                return [{
                    "Id": self.target_album_id, "Name": "New Album",
                    "Path": self.target_album_path,
                    "AlbumArtists": [{"Name": "Artist"}],
                    "ImageTags": {"Primary": "primary-tag"},
                }]
            return []
        raise AssertionError(kind)

    def get(self, path, **query):
        if path == "/Users":
            return self.users
        if path.startswith("/Users/") and "/Items/" in path:
            return {"UserData": {"PlayCount": 0, "IsFavorite": False,
                                 "Played": False, "PlaybackPositionTicks": 0}}
        if path == "/Items":
            return {"Items": self.playlists.get(query.get("UserId"), [])}
        raise AssertionError(path)

    def request(self, path, method="GET", body=None, **query):
        self.requests.append((path, method, body, query))
        if path == "/Library/Refresh":
            if self.scan:
                self.scanned = True
            return b""
        if path.endswith("/Images/Primary"):
            return JPEG
        raise AssertionError(path)


class CatalogMoveTests(unittest.TestCase):
    def setUp(self):
        working = tempfile.TemporaryDirectory()
        self.addCleanup(working.cleanup)
        self.work = Path(working.name)
        self.media = self.work / "media"
        self.state = self.work / "state"
        self.source_album = self.media / "music/Old Album"
        self.target_album = self.media / "music/New Album"
        self.source_album.mkdir(parents=True)
        self.state.mkdir()
        self.source = self.source_album / "Song [ID].opus"
        self.source.write_bytes(b"original-audio")
        self.manifest = self.state / "published.json"
        self.manifest.write_text(json.dumps({
            "video1": {"path": "/media/music/Old Album/Song [ID].opus",
                       "needs_metadata_review": False},
        }))
        self.move = {
            "source_path": "/media/music/Old Album/Song [ID].opus",
            "destination_path": "/media/music/New Album/Song [ID].opus",
            "album": "New Album",
            "album_artist": "Artist",
            "track_artists": ["Artist"],
            "album_artists": ["Artist"],
            "track": "10",
            "disc": "1",
            "source_url": "https://musicbrainz.org/release/11111111-1111-1111-1111-111111111111",
            "cover_art_url": "https://coverartarchive.org/release/11111111-1111-1111-1111-111111111111/front",
            "evidence": "Jellyfin item abcdefabcdefabcdefabcdefabcdefab",
        }
        self.api = MoveApi(self.move["source_path"], "abcdefabcdefabcdefabcdefabcdefab",
                           self.move["destination_path"], "/media/music/New Album")
        self.old_tags = move.review.source_tags
        self.old_hash = move.review.audio_hash
        self.old_rewrite = move.review.rewrite_tags
        self.tags = {}
        move.review.source_tags = self.fake_tags
        move.review.audio_hash = lambda container: "same-compressed-audio"
        move.review.rewrite_tags = self.fake_rewrite

    def tearDown(self):
        move.review.source_tags = self.old_tags
        move.review.audio_hash = self.old_hash
        move.review.rewrite_tags = self.old_rewrite

    def host(self, container):
        return self.media / container[len("/media/"):]

    def fake_tags(self, container):
        return dict(self.tags.get(container, {
            "title": "Song", "album": "Old Album", "artist": "Old Artist",
        }))

    def fake_rewrite(self, source, output, options):
        tags = {"title": "Song"}
        for index, option in enumerate(options):
            if option == "-metadata":
                key, value = options[index + 1].split("=", 1)
                tags[key] = value
        self.tags[output] = tags
        self.host(output).write_bytes(b"retagged-audio")

    def fake_fetch(self, url, decoder=None):
        return JPEG

    def approve(self):
        path = self.work / "approved.json"
        path.write_text(json.dumps({"moves": [self.move]}))
        return move.load_moves(path)

    def test_load_moves_rejects_wrong_cover_release(self):
        bad = dict(self.move, cover_art_url=(
            "https://coverartarchive.org/release/22222222-2222-2222-2222-222222222222/front"))
        path = self.work / "bad.json"
        path.write_text(json.dumps({"moves": [bad]}))
        with self.assertRaises(move.MoveError):
            move.load_moves(path)

    def test_load_moves_rejects_existing_folder_merges(self):
        bad = dict(self.move, destination_path="/media/music/Old Album/Other [ID].opus")
        path = self.work / "bad.json"
        path.write_text(json.dumps({"moves": [bad]}))
        with self.assertRaises(move.MoveError):
            move.load_moves(path)

    def test_preflight_ready_on_clean_gate(self):
        journal = {"version": 1, "operations": {}}
        report = move.preflight(self.api, self.state, self.media,
                                self.approve(), journal)
        self.assertEqual([row["status"] for row in report["moves"]], ["ready"])
        self.assertEqual(report["moves"][0]["users_checked"], ["Owner", "Guest"])

    def test_preflight_holds_on_user_play_count(self):
        api = MoveApi(self.move["source_path"], "abcdefabcdefabcdefabcdefabcdefab",
                      self.move["destination_path"], "/media/music/New Album")
        original = api.get
        def get(path, **query):
            row = original(path, **query)
            if path.startswith("/Users/") and "/Items/" in path:
                row = {"UserData": {"PlayCount": 1, "IsFavorite": False,
                                    "Played": False, "PlaybackPositionTicks": 0}}
            return row
        api.get = get
        report = move.preflight(api, self.state, self.media, self.approve(),
                                {"version": 1, "operations": {}})
        self.assertEqual(report["moves"][0]["status"], "hold")
        self.assertIn("play count", report["moves"][0]["reason"])

    def test_preflight_holds_on_visible_playlist(self):
        api = MoveApi(self.move["source_path"], "abcdefabcdefabcdefabcdefabcdefab",
                      self.move["destination_path"], "/media/music/New Album",
                      playlists={"user1": [{"Id": "playlist1", "Name": "Mix"}]})
        # Playlist item lookup is a second GET; patch the method dispatch.
        original = api.get
        def get(path, **query):
            if path == "/Playlists/playlist1/Items":
                return {"Items": [{"Id": "abcdefabcdefabcdefabcdefabcdefab"}],
                        "TotalRecordCount": 1}
            return original(path, **query)
        api.get = get
        report = move.preflight(api, self.state, self.media, self.approve(),
                                {"version": 1, "operations": {}})
        self.assertEqual(report["moves"][0]["status"], "hold")
        self.assertIn("playlist", report["moves"][0]["reason"])

    def test_preflight_holds_on_existing_target_album(self):
        self.target_album.mkdir(parents=True)
        (self.target_album / "Existing.opus").write_bytes(b"other")
        report = move.preflight(self.api, self.state, self.media, self.approve(),
                                {"version": 1, "operations": {}})
        self.assertEqual(report["moves"][0]["status"], "hold")
        self.assertIn("target album", report["moves"][0]["reason"])

    def test_apply_then_verify_and_rollback(self):
        self.tags["/media/.catalog-move-" + move.move_key(self.move).split(":", 1)[1] +
                  "/Song [ID].opus"] = {
            "title": "Song", "album": "New Album", "artist": "Artist",
            "album_artist": "Artist", "track": "10", "disc": "1",
        }
        # The destination path is what verification reads after publication.
        self.tags[self.move["destination_path"]] = {
            "title": "Song", "album": "New Album", "artist": "Artist",
            "album_artist": "Artist", "track": "10", "disc": "1",
        }
        journal = {"version": 1, "operations": {}}
        pre = move.preflight(self.api, self.state, self.media, self.approve(), journal)
        applied = move.apply_moves(self.api, self.state, self.media,
                                   self.approve(), journal, pre,
                                   fetch=self.fake_fetch, decoder=lambda data: True,
                                   timeout=1, interval=0,
                                   tags=self.fake_tags, hasher=lambda container: b"SHA256=abc\n",
                                   rewriter=self.fake_rewrite)
        self.assertEqual(applied["moves"][0]["status"], "verified")
        self.assertFalse(self.source.exists())
        self.assertTrue((self.target_album / "Song [ID].opus").is_file())
        self.assertTrue((self.target_album / "cover.jpg").is_file())
        self.assertEqual(json.loads(self.manifest.read_text())["video1"]["path"],
                         self.move["destination_path"])
        entry = journal["operations"][move.move_key(self.move)]
        self.assertEqual(entry["status"], "verified")
        # Rollback restores the verified original and keeps the retagged audio
        # outside Music.
        rolled = move.rollback_moves(self.api, self.state, self.media,
                                     self.approve(), journal, apply=True,
                                     timeout=1, interval=0)
        self.assertEqual(rolled[0]["status"], "rolled_back")
        self.assertEqual(self.source.read_bytes(), b"original-audio")
        self.assertFalse(self.target_album.exists())
        self.assertEqual(json.loads(self.manifest.read_text())["video1"]["path"],
                         self.move["source_path"])
        self.assertTrue(list((self.state / "catalog-move-rollbacks").rglob("*.opus")))


    def test_target_audio_without_cover_is_hold(self):
        self.target_album.mkdir(parents=True)
        (self.target_album / "Song [ID].opus").write_bytes(b"audio")
        report = move.preflight(self.api, self.state, self.media, self.approve(),
                                {"version": 1, "operations": {}})
        self.assertEqual(report["moves"][0]["status"], "hold")
        self.assertIn("target album", report["moves"][0]["reason"])

    def test_manifest_update_preserves_unrelated_rows(self):
        data = json.loads(self.manifest.read_text())
        data["other"] = {"path": "/media/music/Other/Other.opus", "needs_metadata_review": True}
        self.manifest.write_text(json.dumps(data))
        self.tags[self.move["destination_path"]] = {
            "title": "Song", "album": "New Album", "artist": "Artist",
            "album_artist": "Artist", "track": "10", "disc": "1",
        }
        journal = {"version": 1, "operations": {}}
        pre = move.preflight(self.api, self.state, self.media, self.approve(), journal)
        move.apply_moves(self.api, self.state, self.media, self.approve(), journal, pre,
                         fetch=self.fake_fetch, decoder=lambda data: True,
                         timeout=1, interval=0, tags=self.fake_tags,
                         hasher=lambda container: "same-compressed-audio",
                         rewriter=self.fake_rewrite)
        after = json.loads(self.manifest.read_text())
        self.assertEqual(after["other"], data["other"])
        self.assertEqual(after["video1"]["path"], self.move["destination_path"])

    def test_resume_after_cover_installed(self):
        self.target_album.mkdir(parents=True)
        (self.target_album / "cover.jpg").write_bytes(JPEG)
        self.tags[self.move["destination_path"]] = {
            "title": "Song", "album": "New Album", "artist": "Artist",
            "album_artist": "Artist", "track": "10", "disc": "1",
        }
        journal = {"version": 1, "operations": {
            move.move_key(self.move): {
                "kind": "move", "source_path": self.move["source_path"],
                "destination_path": self.move["destination_path"],
                "album": self.move["album"], "album_artist": self.move["album_artist"],
                "status": "cover_installed",
                "cover_sha256": move.review.digest_bytes(JPEG),
                "source_sha256": move.review.digest_file(self.source),
                "media": str(self.media),
            }
        }}
        pre = move.preflight(self.api, self.state, self.media, self.approve(), journal)
        self.assertEqual(pre["moves"][0]["status"], "ready")
        applied = move.apply_moves(self.api, self.state, self.media, self.approve(),
                                   journal, pre, fetch=self.fake_fetch,
                                   decoder=lambda data: True, timeout=1, interval=0,
                                   tags=self.fake_tags,
                                   hasher=lambda container: "same-compressed-audio",
                                   rewriter=self.fake_rewrite)
        self.assertEqual(applied["moves"][0]["status"], "verified")
        self.assertEqual(json.loads(self.manifest.read_text())["video1"]["path"],
                         self.move["destination_path"])

    def test_resume_after_published_before_source_removal(self):
        self.target_album.mkdir(parents=True)
        (self.target_album / "cover.jpg").write_bytes(JPEG)
        (self.target_album / "Song [ID].opus").write_bytes(b"retagged-audio")
        self.tags[self.move["destination_path"]] = {
            "title": "Song", "album": "New Album", "artist": "Artist",
            "album_artist": "Artist", "track": "10", "disc": "1",
        }
        journal = {"version": 1, "operations": {
            move.move_key(self.move): {
                "kind": "move", "source_path": self.move["source_path"],
                "destination_path": self.move["destination_path"],
                "album": self.move["album"], "album_artist": self.move["album_artist"],
                "status": "published",
                "cover_sha256": move.review.digest_bytes(JPEG),
                "source_sha256": move.review.digest_file(self.source),
                "destination_sha256": move.review.digest_file(
                    self.target_album / "Song [ID].opus"),
                "media": str(self.media),
            }
        }}
        pre = move.preflight(self.api, self.state, self.media, self.approve(), journal)
        self.assertEqual(pre["moves"][0]["status"], "ready")
        applied = move.apply_moves(self.api, self.state, self.media, self.approve(),
                                   journal, pre, fetch=self.fake_fetch,
                                   decoder=lambda data: True, timeout=1, interval=0,
                                   tags=self.fake_tags,
                                   hasher=lambda container: "same-compressed-audio",
                                   rewriter=self.fake_rewrite)
        self.assertEqual(applied["moves"][0]["status"], "verified")
        self.assertFalse(self.source.exists())
        self.assertEqual(json.loads(self.manifest.read_text())["video1"]["path"],
                         self.move["destination_path"])
    def test_apply_is_hold_only_when_any_preflight_fails(self):
        self.target_album.mkdir(parents=True)
        (self.target_album / "Existing.opus").write_bytes(b"other")
        journal = {"version": 1, "operations": {}}
        pre = move.preflight(self.api, self.state, self.media, self.approve(), journal)
        result = move.apply_moves(self.api, self.state, self.media,
                                  self.approve(), journal, pre,
                                  fetch=self.fake_fetch)
        self.assertEqual(result["status"], "hold_before_write")
        self.assertFalse((self.target_album / "cover.jpg").exists())


if __name__ == "__main__":
    unittest.main()
