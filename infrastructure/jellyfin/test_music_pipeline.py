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
        (media / "music/Release").mkdir(parents=True)
        (media / "music/Release/cover.jpg").write_bytes(b"cover fixture")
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

    def test_publisher_keeps_tracks_without_metadata_or_artwork_in_staging(self):
        media = self.work / "media"
        state = self.work / "state"
        (media / "music").mkdir(parents=True)
        (state / "audio").mkdir(parents=True)
        no_metadata, no_cover = "AAAAAAAAAAA", "BBBBBBBBBBB"
        for video in (no_metadata, no_cover):
            (state / "audio" / f"{video}.webm").write_bytes(b"staged")
        metadata = {no_cover: {"Song Title": "Song", "Album Title": "Release", "Artist Name 1": "Artist"}}
        failures = {}
        result = publisher.publish(state, media, metadata, {no_metadata, no_cover}, failures=failures)
        self.assertEqual(result, {})
        self.assertEqual(failures, {no_metadata: "needs_verified_metadata", no_cover: "needs_album_artwork"})
        self.assertEqual(list((media / "music").iterdir()), [])

    def test_fallback_scoring_rejects_edits_and_duration_mismatch(self):
        official = sync.candidate_score(
            {"title": "Artist - Song (Official Audio)", "uploader": "Artist", "duration": 200},
            "Song", ["Artist"], 200,
        )
        self.assertTrue(official["eligible"])
        self.assertGreaterEqual(official["score"], sync.FALLBACK_MIN_SCORE)
        self.assertFalse(official["topic"])
        topic = sync.candidate_score(
            {"title": "Song", "uploader": "Artist - Topic", "duration": 200},
            "Song", ["Artist"], 200,
        )
        self.assertTrue(topic["eligible"])
        self.assertTrue(topic["topic"])
        for bad_title in ("Song (Live)", "Song (Remix)", "Song (Cover)", "Song (8D Audio)",
                          "Song (Sped Up)", "Song (Slowed)", "Song (Radio Edit)",
                          "Song (Instrumental)", "Song (Karaoke)"):
            result = sync.candidate_score(
                {"title": "Artist - " + bad_title, "uploader": "Artist", "duration": 200},
                "Song", ["Artist"], 200,
            )
            self.assertFalse(result["eligible"], bad_title)
            self.assertEqual(result["reason"], "rejected_keyword", bad_title)
        mismatch = sync.candidate_score(
            {"title": "Artist - Song", "uploader": "Artist", "duration": 220},
            "Song", ["Artist"], 200,
        )
        self.assertFalse(mismatch["eligible"])
        self.assertEqual(mismatch["reason"], "duration_mismatch")
        wrong_artist = sync.candidate_score(
            {"title": "Other - Song", "uploader": "Other", "duration": 200},
            "Song", ["Artist"], 200,
        )
        self.assertEqual(wrong_artist["reason"], "artist_mismatch")
        verified_label = sync.candidate_score(
            {"title": "Artist - Song", "uploader": "Label", "duration": 200,
             "channel_is_verified": True}, "Song", ["Artist"], 200)
        self.assertTrue(verified_label["eligible"])
        self.assertFalse(sync.candidate_score(
            {"title": "Artist - Song", "uploader": "Label", "duration": 200},
            "Song", ["Artist"], 200)["eligible"])
        self.assertTrue(sync.candidate_score(
            {"title": "Artist - Live Forever (Official Audio)", "uploader": "Artist",
             "duration": 200}, "Live Forever", ["Artist"], 200)["eligible"])
        self.assertEqual(sync.candidate_score(
            {"title": "Artist - Live Forever (Live)", "uploader": "Artist", "duration": 200},
            "Live Forever", ["Artist"], 200)["reason"], "rejected_keyword")
        self.assertTrue(sync.candidate_score(
            {"title": "Live - Song", "uploader": "Live", "duration": 200},
            "Song", ["Live"], 200)["eligible"])

    def test_fallback_prefers_official_over_topic(self):
        entries = [
            {"id": "BBBBBBBBBBB", "title": "Song", "uploader": "Artist - Topic",
             "duration": 200},
            {"id": "CCCCCCCCCCC", "title": "Artist - Song (Official Audio)",
             "uploader": "LabelVEVO"},
        ]
        chosen, top, scored = sync.choose_candidate(entries, "Song", ["Artist"], 200)
        self.assertEqual(chosen["id"], "CCCCCCCCCCC")
        self.assertEqual(top["id"], chosen["id"])
        self.assertEqual(len(scored), 2)
        self.assertGreater(scored[0]["score"], scored[1]["score"])
        self.assertTrue(scored[0]["topic"])
        self.assertFalse(scored[1]["topic"])

    def test_fallback_stages_original_id_and_records_manifest(self):
        state = self.work / "state"
        (state / "audio").mkdir(parents=True)
        cookies = self.work / "cookies.txt"
        cookies.write_text("# Netscape HTTP Cookie File\nsecret-cookie-value\n")
        watch = ('<script>var ytInitialPlayerResponse = {"videoDetails": '
                 '{"lengthSeconds":"200","title":"Song","author":"Artist"}};</script>')
        entries = [{"id": "BBBBBBBBBBB", "title": "Artist - Song (Official Audio)",
                    "uploader": "Artist", "duration": 200}]

        def fake(command, **kwargs):
            if command[0] == "curl":
                return subprocess.CompletedProcess(command, 0, watch.encode(), b"")
            if "--flat-playlist" in command:
                return subprocess.CompletedProcess(command, 0, json.dumps({"entries": entries}), "")
            if "--format" in command:
                output = command[command.index("--output") + 1]
                directory = Path(command[command.index("--paths") + 1])
                path = directory / output.replace("%(ext)s", "webm")
                path.write_bytes(b"downloaded audio")
                return subprocess.CompletedProcess(command, 0, str(path) + "\n", "")
            if any("ffprobe" in part for part in command):
                return subprocess.CompletedProcess(command, 0, "200.0\n", "")
            self.fail(f"unexpected command: {command}")

        songs = {"AAAAAAAAAAA": {"Song Title": "Song", "Artist Name 1": "Artist"}}
        with patch.object(sync.subprocess, "run", side_effect=fake) as run:
            outcomes = sync.fallback_search(["AAAAAAAAAAA"], songs, state, "yt-dlp",
                                            cookies=cookies)
        self.assertEqual(outcomes, {"AAAAAAAAAAA": "staged"})
        self.assertEqual((state / "audio/AAAAAAAAAAA.webm").read_bytes(), b"downloaded audio")
        self.assertEqual(list((state / "audio").glob(".fallback-*")), [])
        manifest = [json.loads(line) for line in
                    (state / "fallbacks.jsonl").read_text().splitlines()]
        self.assertEqual(len(manifest), 1)
        row = manifest[0]
        self.assertEqual(row["original"], "AAAAAAAAAAA")
        self.assertEqual(row["alternate"], "BBBBBBBBBBB")
        self.assertEqual(row["url"], "https://www.youtube.com/watch?v=BBBBBBBBBBB")
        self.assertEqual(row["status"], "staged")
        self.assertEqual(row["duration"], 200.0)
        self.assertGreaterEqual(row["score"], sync.FALLBACK_MIN_SCORE)
        self.assertNotIn("secret-cookie-value", (state / "fallbacks.jsonl").read_text())
        watch_command = next(call.args[0] for call in run.call_args_list
                             if call.args[0][0] == "curl")
        self.assertEqual(watch_command[watch_command.index("--cookie") + 1], str(cookies))
        search = next(call.args[0] for call in run.call_args_list
                      if "--flat-playlist" in call.args[0])
        self.assertEqual(search[search.index("--cookies") + 1], str(cookies))
        self.assertEqual(search[search.index("--js-runtimes") + 1], "node")
        self.assertIn("ytsearch10:Song Artist official audio", search)
        self.assertNotIn("secret-cookie-value",
                         " ".join(" ".join(call.args[0]) for call in run.call_args_list))
        library = self.work / "music"
        library.mkdir()
        report = sync.inventory(songs, {}, library, state, set())
        self.assertEqual(report["tracks"]["AAAAAAAAAAA"]["status"], "staged")

    def test_fallback_rejects_post_download_duration_mismatch(self):
        state = self.work / "state"
        (state / "audio").mkdir(parents=True)
        watch = ('<script>var ytInitialPlayerResponse = {"videoDetails": '
                 '{"lengthSeconds":"200"}};</script>')
        entries = [{"id": "BBBBBBBBBBB", "title": "Artist - Song (Official Audio)",
                    "uploader": "Artist", "duration": 200}]

        def fake(command, **kwargs):
            if command[0] == "curl":
                return subprocess.CompletedProcess(command, 0, watch.encode(), b"")
            if "--flat-playlist" in command:
                return subprocess.CompletedProcess(command, 0, json.dumps({"entries": entries}), "")
            if "--format" in command:
                output = command[command.index("--output") + 1]
                directory = Path(command[command.index("--paths") + 1])
                (directory / output.replace("%(ext)s", "webm")).write_bytes(b"wrong audio")
                return subprocess.CompletedProcess(command, 0, "", "")
            if any("ffprobe" in part for part in command):
                return subprocess.CompletedProcess(command, 0, "260.0\n", "")
            self.fail(f"unexpected command: {command}")

        songs = {"AAAAAAAAAAA": {"Song Title": "Song", "Artist Name 1": "Artist"}}
        with patch.object(sync.subprocess, "run", side_effect=fake):
            outcomes = sync.fallback_search(["AAAAAAAAAAA"], songs, state, "yt-dlp")
        self.assertEqual(outcomes, {"AAAAAAAAAAA": "video_unavailable"})
        self.assertFalse((state / "audio/AAAAAAAAAAA.webm").exists())
        self.assertEqual(list((state / "audio").glob(".fallback-*")), [])
        row = json.loads((state / "fallbacks.jsonl").read_text().splitlines()[0])
        self.assertEqual(row["status"], "duration_mismatch")

    def test_fallback_search_block_pauses_and_stops(self):
        state = self.work / "state"
        (state / "audio").mkdir(parents=True)
        watch = ('<script>var ytInitialPlayerResponse = {"videoDetails": '
                 '{"lengthSeconds":"200"}};</script>')

        def fake(command, **kwargs):
            if command[0] == "curl":
                return subprocess.CompletedProcess(command, 0, watch.encode(), b"")
            if "--flat-playlist" in command:
                return subprocess.CompletedProcess(
                    command, 1, "", "HTTP Error 429: Too Many Requests")
            self.fail("a blocked search must not reach download")

        songs = {"AAAAAAAAAAA": {"Song Title": "Song", "Artist Name 1": "Artist"}}
        with patch.object(sync.subprocess, "run", side_effect=fake):
            outcomes = sync.fallback_search(["AAAAAAAAAAA"], songs, state, "yt-dlp")
        self.assertEqual(outcomes, {"AAAAAAAAAAA": "source_blocked"})
        self.assertTrue((state / "youtube-paused").exists())
        row = json.loads((state / "fallbacks.jsonl").read_text().splitlines()[0])
        self.assertEqual(row["status"], "source_blocked")
        (state / "youtube-paused").unlink()
        with patch.object(sync.subprocess, "run") as run:
            (state / "youtube-paused").write_text("0\n")
            self.assertEqual(sync.fallback_search(["AAAAAAAAAAA"], songs, state, "yt-dlp"), {})
            run.assert_not_called()

    def test_fallback_download_block_pauses_without_staging(self):
        state = self.work / "state"
        (state / "audio").mkdir(parents=True)
        watch = ('<script>var ytInitialPlayerResponse = {"videoDetails": '
                 '{"lengthSeconds":"200"}};</script>')
        entries = [{"id": "BBBBBBBBBBB", "title": "Artist - Song (Official Audio)",
                    "uploader": "Artist", "duration": 200}]

        def fake(command, **kwargs):
            if command[0] == "curl":
                return subprocess.CompletedProcess(command, 0, watch.encode(), b"")
            if "--flat-playlist" in command:
                return subprocess.CompletedProcess(command, 0, json.dumps({"entries": entries}), "")
            if "--format" in command:
                return subprocess.CompletedProcess(command, 1, "", "HTTP Error 403: Forbidden")
            self.fail("a blocked download must not run ffprobe")

        songs = {"AAAAAAAAAAA": {"Song Title": "Song", "Artist Name 1": "Artist"}}
        with patch.object(sync.subprocess, "run", side_effect=fake):
            outcomes = sync.fallback_search(["AAAAAAAAAAA"], songs, state, "yt-dlp")
        self.assertEqual(outcomes, {"AAAAAAAAAAA": "source_blocked"})
        self.assertTrue((state / "youtube-paused").exists())
        self.assertFalse((state / "audio/AAAAAAAAAAA.webm").exists())
        row = json.loads((state / "fallbacks.jsonl").read_text().splitlines()[0])
        self.assertEqual(row["status"], "source_blocked")

    def test_fallback_rejected_candidate_is_not_downloaded(self):
        state = self.work / "state"
        (state / "audio").mkdir(parents=True)
        watch = ('<script>var ytInitialPlayerResponse = {"videoDetails": '
                 '{"lengthSeconds":"200"}};</script>')
        entries = [{"id": "BBBBBBBBBBB", "title": "Artist - Song (Live)",
                    "uploader": "Artist", "duration": 200}]

        def fake(command, **kwargs):
            if command[0] == "curl":
                return subprocess.CompletedProcess(command, 0, watch.encode(), b"")
            if "--flat-playlist" in command:
                return subprocess.CompletedProcess(command, 0, json.dumps({"entries": entries}), "")
            self.fail("a rejected candidate must not be downloaded")

        songs = {"AAAAAAAAAAA": {"Song Title": "Song", "Artist Name 1": "Artist"}}
        with patch.object(sync.subprocess, "run", side_effect=fake):
            outcomes = sync.fallback_search(["AAAAAAAAAAA"], songs, state, "yt-dlp")
        self.assertEqual(outcomes, {"AAAAAAAAAAA": "needs_review"})
        self.assertFalse((state / "audio/AAAAAAAAAAA.webm").exists())
        row = json.loads((state / "fallbacks.jsonl").read_text().splitlines()[0])
        self.assertEqual(row["alternate"], "BBBBBBBBBBB")
        self.assertEqual(row["status"], "needs_review")
        self.assertEqual(row["reason"], "rejected_keyword")

    def test_fallback_limit_and_missing_metadata_are_bounded(self):
        state = self.work / "state"
        (state / "audio").mkdir(parents=True)
        with patch.object(sync.subprocess, "run") as run:
            outcomes = sync.fallback_search(
                ["AAAAAAAAAAA", "BBBBBBBBBBB"], {}, state, "yt-dlp", limit=1,
            )
        run.assert_not_called()
        self.assertEqual(outcomes, {"AAAAAAAAAAA": "needs_review"})
        rows = [json.loads(line) for line in
                (state / "fallbacks.jsonl").read_text().splitlines()]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["status"], "needs_review")
        self.assertEqual(rows[0]["reason"], "metadata_missing")

    def test_fallback_review_manifest_uses_latest_record(self):
        state = self.work / "state"
        state.mkdir()
        (state / "fallbacks.jsonl").write_text(
            '{"original":"AAAAAAAAAAA","status":"needs_review"}\n'
            '{"original":"AAAAAAAAAAA","status":"staged"}\n'
            '{"original":"BBBBBBBBBBB","status":"needs_review"}\n'
            '{"original":'
        )
        self.assertEqual(sync.fallback_reviews(state), {"BBBBBBBBBBB"})

    def test_watch_page_parsing_fails_closed(self):
        html = ('<script>var ytInitialPlayerResponse = {"videoDetails": '
                '{"lengthSeconds":"123.5","title":"Song","author":"Artist"}};</script>')
        self.assertEqual(sync.parse_watch_details(html), {
            "title": "Song", "author": "Artist", "lengthSeconds": 123.5,
        })
        self.assertIsNone(sync.parse_watch_details("<html>consent required</html>"))
        self.assertIsNone(sync.parse_watch_details("<html>ytInitialPlayerResponse = {</html>"))
        self.assertIsNone(sync.parse_watch_details(None))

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

    def test_fallback_rejects_karaoke_channel(self):
        candidate = {"id": "AAAAAAAAAAA", "title": "Song (Official Audio)",
                     "uploader": "Saregama Karaoke", "duration": 200}
        result = sync.candidate_score(candidate, "Song", ["Artist"], 200)
        self.assertFalse(result["eligible"])
        self.assertEqual(result["reason"], "rejected_channel")

    def test_probe_duration_keeps_docker_stdin_open(self):
        with tempfile.NamedTemporaryFile() as audio:
            response = subprocess.CompletedProcess([], 0, "245.261\n", "")
            with patch.object(sync.subprocess, "run", return_value=response) as run:
                self.assertAlmostEqual(sync.probe_duration(Path(audio.name)), 245.261)
            command = run.call_args.args[0]
            self.assertEqual(command[:4], ["docker", "exec", "-i", "jellyfin"])


if __name__ == "__main__":
    unittest.main()
