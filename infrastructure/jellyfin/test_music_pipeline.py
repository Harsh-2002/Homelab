import csv
import importlib
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch
import zipfile

from music_inputs import read_spotify
from music_jellyfin import reconcile_playlist, write_json
from music_pipeline_art import fill_artwork


monthly = importlib.import_module("music-monthly")
sync = importlib.import_module("music-sync")
publisher = importlib.import_module("music-publish")


class MusicPipelineTests(unittest.TestCase):
    def setUp(self):
        working = tempfile.TemporaryDirectory()
        self.addCleanup(working.cleanup)
        self.work = Path(working.name)

    def test_order_and_unavailable_positions_survive_both_exports(self):
        takeout = self.work / "takeout.zip"
        with zipfile.ZipFile(takeout, "w") as archive:
            archive.writestr("Takeout/YouTube/playlists/Favourites-videos.csv",
                             "Video ID,Time Added\nAAAAAAAAAAA,x\n,y\nAAAAAAAAAAA,z\n")
        self.assertEqual(sync.read_takeout(takeout)[1]["Favourites"], ["AAAAAAAAAAA", None, "AAAAAAAAAAA"])
        spotify = self.work / "spotify.zip"
        table = io.StringIO()
        writer = csv.writer(table)
        writer.writerow(["Track URI", "Track Name", "Album Name", "Artist Name(s)", "Track Duration (ms)"])
        uri = "spotify:track:" + "A" * 22
        writer.writerows([(uri, "Song", "Album", "Artist", 100000),
                          ("spotify:episode:" + "B" * 22, "Podcast", "", "", 100000),
                          (uri, "Song", "Album", "Artist", 100000)])
        with zipfile.ZipFile(spotify, "w") as archive:
            archive.writestr("A playlist.csv", table.getvalue())
        self.assertEqual([row["id"] for row in read_spotify(spotify)["A playlist"]], [uri, None, uri])

    def test_exact_lossless_match_beats_stream_copy_but_remix_is_not_matched(self):
        uri = "spotify:track:" + "A" * 22
        remix = "spotify:track:" + "B" * 22
        export = {"title": "Song", "album": "Album", "artist": "Artist", "duration_ms": 120000, "isrc": "TEST00000001"}
        track = {"Name": "Song", "Album": "Album", "Artists": ["Artist"], "RunTimeTicks": 1200000000,
                 "ProviderIds": {"ISRC": "TEST00000001"}}
        paths = ["/media/music/Album/Song [AAAAAAAAAAA].opus", "/media/music/Album/Song.flac"]
        _, decisions, _ = monthly.plan_music(
            [track | {"Path": path} for path in paths], {}, {uri: export, remix: export | {"title": "Song (remix)"}},
            {"AAAAAAAAAAA"}, {}, {}, set(),
        )
        self.assertEqual(decisions[uri], {"status": "matched", "path": paths[1]})
        self.assertEqual(decisions[remix]["status"], "missing_source")
        self.assertEqual(decisions["youtube:AAAAAAAAAAA"]["path"], paths[0])

    def test_paused_probe_honors_retry_after_and_failed_probe_keeps_marker(self):
        marker = self.work / "youtube-paused"
        marker.write_text(str(time.time() + 120))
        with patch.object(sync, "download") as download:
            self.assertEqual(sync.acquire(["AAAAAAAAAAA"], self.work, 1, "unused"), {})
            with self.assertRaisesRegex(ValueError, "Retry-After"):
                sync.acquire(["AAAAAAAAAAA"], self.work, 1, "unused", True)
            download.assert_not_called()
            marker.write_text("")
            download.return_value = iter([("AAAAAAAAAAA", "failed")])
            sync.acquire(["AAAAAAAAAAA"], self.work, 1, "unused", True)
            self.assertTrue(marker.exists())
            download.return_value = iter([("AAAAAAAAAAA", "staged")])
            sync.acquire(["AAAAAAAAAAA"], self.work, 1, "unused", True)
            self.assertFalse(marker.exists())

    def test_ssh_proxy_fails_closed_and_pause_skips_tunnel_setup(self):
        (self.work / "youtube-paused").touch()
        with patch.object(sync, "ssh_proxy", side_effect=OSError("tunnel refused")) as tunnel, \
                patch.object(sync, "download") as download:
            self.assertEqual(sync.acquire(["AAAAAAAAAAA"], self.work, 1, "unused", ssh_host="example"), {})
            tunnel.assert_not_called()
            with self.assertRaisesRegex(OSError, "tunnel refused"):
                sync.acquire(["AAAAAAAAAAA"], self.work, 1, "unused", resume=True, ssh_host="example")
            download.assert_not_called()
        self.assertTrue((self.work / "youtube-paused").exists())

    def test_downloader_gets_explicit_socks_without_environment_bypass(self):
        response = subprocess.CompletedProcess([], 1, "", "request failed")
        proxy = "socks5h://127.0.0.1:41234"
        with patch.dict(os.environ, {"NO_PROXY": "*", "HTTPS_PROXY": "http://ignored"}), \
                patch.object(sync.subprocess, "run", return_value=response) as run:
            self.assertEqual(list(sync.download(["AAAAAAAAAAA"], self.work, 1, "unused", proxy)),
                             [("AAAAAAAAAAA", "failed")])
        command = run.call_args.args[0]
        child_env = run.call_args.kwargs["env"]
        self.assertEqual(command[command.index("--proxy") + 1], proxy)
        self.assertNotIn("NO_PROXY", child_env)
        self.assertNotIn("HTTPS_PROXY", child_env)

    def test_downloader_passes_cookies_and_js_runtime_when_configured(self):
        response = subprocess.CompletedProcess([], 1, "", "request failed")
        cookies = self.work / "cookies.txt"
        cookies.write_text("# Netscape HTTP Cookie File\nsecret-cookie-value\n")
        with patch.object(sync.subprocess, "run", return_value=response) as run:
            list(sync.download(["AAAAAAAAAAA"], self.work, 1, "unused", cookies=cookies, js_runtimes="node"))
        command = run.call_args.args[0]
        self.assertEqual(command[command.index("--cookies") + 1], str(cookies))
        self.assertEqual(command[command.index("--js-runtimes") + 1], "node")
        self.assertNotIn("secret-cookie-value", " ".join(command))

    def test_downloader_omits_cookies_and_empty_js_runtime(self):
        response = subprocess.CompletedProcess([], 1, "", "request failed")
        with patch.object(sync.subprocess, "run", return_value=response) as run:
            list(sync.download(["AAAAAAAAAAA"], self.work, 1, "unused", js_runtimes=""))
        command = run.call_args.args[0]
        self.assertNotIn("--cookies", command)
        self.assertNotIn("--js-runtimes", command)

    def test_unavailable_video_does_not_block_next_resume_candidate(self):
        log = self.work / "downloads.jsonl"
        log.write_text('{"id":"AAAAAAAAAAA","status":"video_unavailable"}\n'
                       '{"id":"BBBBBBBBBBB","status":"video_unavailable"}\n'
                       '{"id":"BBBBBBBBBBB","status":"staged"}\n'
                       '{"id":')
        unavailable = sync.unavailable_videos(self.work)
        self.assertEqual(unavailable, {"AAAAAAAAAAA"})
        _, decisions, _ = monthly.plan_music([], {}, {}, {"AAAAAAAAAAA", "CCCCCCCCCCC"},
                                             {}, {}, set(), unavailable)
        self.assertEqual(decisions["youtube:AAAAAAAAAAA"]["status"], "video_unavailable")
        self.assertEqual(decisions["youtube:CCCCCCCCCCC"]["status"], "queued")

    def test_inventory_does_not_redownload_an_imported_artist_file(self):
        music = self.work / "music"
        track = music / "Single" / "Track [AAAAAAAAAAA].wav"
        track.parent.mkdir(parents=True)
        track.touch()
        (self.work / "audio").mkdir()
        write_json(self.work / "published.json", {"AAAAAAAAAAA": {
            "path": "/media/music/Single/Track [AAAAAAAAAAA].wav", "audio_source": "official_artist_download",
        }})
        songs = {"AAAAAAAAAAA": {"Song Title": "Track", "Album Title": "Single"}}
        self.assertEqual(sync.inventory(songs, {}, music, self.work, set())["tracks"]["AAAAAAAAAAA"]["status"],
                         "published")
        track.unlink()
        self.assertEqual(sync.inventory(songs, {}, music, self.work, set())["tracks"]["AAAAAAAAAAA"]["status"],
                         "queued")

    def test_playlist_resume_preserves_duplicates_and_refuses_external_edit(self):
        class Api:
            user_id = "test"
            items = ["first", "second", "first"]
            mutations = 0

            def playlist_items(self, id):
                return self.items

            def get(self, uri):
                return {"OpenAccess": False}

            def request(self, uri, method, body):
                self.items = body["Ids"]
                self.mutations += 1

        api = Api()
        journal = self.work / "managed.json"
        key = "YouTube:Test"
        write_json(journal, {key: {"id": "existing", "last": ["first"], "pending": api.items}})
        self.assertEqual(reconcile_playlist(api, journal, key, "Test", api.items), "verified")
        self.assertEqual(json.loads(journal.read_text())[key]["last"], api.items)
        self.assertEqual(api.mutations, 0)
        api.items = ["someone edited this"]
        self.assertEqual(reconcile_playlist(api, journal, key, "Test", ["second"]), "playlist_edited")
        self.assertEqual(api.mutations, 0)

    def test_publisher_isolates_bad_input_and_deduplicates_equal_recordings(self):
        media = self.work / "media"
        state = self.work / "state"
        (media / "music").mkdir(parents=True)
        (state / "audio").mkdir(parents=True)
        valid = ("AAAAAAAAAAA", "BBBBBBBBBBB")
        bad = "CCCCCCCCCCC"
        for video in (*valid, bad):
            (state / "audio" / f"{video}.webm").write_bytes(b"bad" if video == bad else b"same audio")
        metadata = dict.fromkeys((*valid, bad), {"Song Title": "Song", "Album Title": "Release", "Artist Name 1": "Artist"})

        def hash_audio(ffmpeg, path, stream=None):
            if stream is not None and stream.read() == b"bad":
                raise subprocess.CalledProcessError(1, "ffmpeg")
            return b"SHA256=identical"

        def remux(command, **kwargs):
            path = media / Path(command[-1]).relative_to("/media")
            path.write_bytes(b"remuxed audio")

        failures = {}
        with patch.object(publisher, "audio_hash", side_effect=hash_audio), \
                patch.object(publisher.subprocess, "run", side_effect=remux):
            result = publisher.publish(state, media, metadata, {*valid, bad}, jobs=2, failures=failures)
        self.assertEqual(set(result), set(valid))
        self.assertEqual(result[valid[0]]["path"], result[valid[1]]["path"])
        self.assertEqual(failures, {bad: "CalledProcessError"})
        self.assertEqual(len(list((media / "music").rglob("*.opus"))), 1)

    def test_generated_art_is_indexed_and_original_cover_is_never_replaced(self):
        media = self.work / "share"
        original = media / "music/Release with official art"
        fallback = media / "music/New release"
        for path in (original, fallback):
            path.mkdir(parents=True)
        original_data = b"existing cover"
        (original / "cover.jpg").write_bytes(original_data)
        expected = b"\xff\xd8\xffart\xff\xd9"

        class Api:
            def music(self, kind):
                return [{"Path": "/media/music/Release with official art", "Id": "a", "Name": "Official",
                         "ImageTags": {"Primary": "exists"}},
                        {"Path": "/media/music/New release", "Id": "b", "Name": "New release"}]

            def request(self, path, method="GET", **query):
                if method == "GET":
                    return (fallback / "folder.jpg").read_bytes()

        def render(plan, output):
            entries = json.loads(plan.read_text())
            self.assertEqual([entry["key"] for entry in entries], ["New release"])
            output.mkdir()
            (output / "0.jpg").write_bytes(expected)

        tracks = [{"Path": "/media/music/Release with official art/a.opus", "AlbumId": "a"},
                  {"Path": "/media/music/New release/b.opus", "AlbumId": "b"}]
        with patch("music_pipeline_art.render", side_effect=render):
            result = fill_artwork(Api(), self.work, media, tracks, {row["Path"] for row in tracks}, {}, 0)
        self.assertEqual(result, {"installed": 1, "verified": 1, "pending_refresh": 0})
        self.assertEqual((original / "cover.jpg").read_bytes(), original_data)


if __name__ == "__main__":
    unittest.main()
