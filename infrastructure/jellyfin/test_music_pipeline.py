import argparse
import csv
import importlib
import io
import json
import os
from contextlib import nullcontext
from pathlib import Path
import subprocess
import sys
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

    def test_premium_only_track_is_not_a_source_block(self):
        response = subprocess.CompletedProcess(
            [], 1, "", "ERROR: This video is only available to Music Premium members")
        with patch.object(sync.subprocess, "run", return_value=response):
            self.assertEqual(list(sync.download(["AAAAAAAAAAA"], self.work, 1, "unused")),
                             [("AAAAAAAAAAA", "premium_only")])
        self.assertFalse((self.work / "youtube-paused").exists())
        (self.work / "youtube-paused").write_text("0\n")
        with patch.object(sync, "download", return_value=iter([("AAAAAAAAAAA", "premium_only")])):
            self.assertEqual(sync.acquire(["AAAAAAAAAAA"], self.work, 1, "unused", resume=True),
                             {"AAAAAAAAAAA": "premium_only"})
        self.assertFalse((self.work / "youtube-paused").exists())
        self.assertIn("AAAAAAAAAAA", sync.unavailable_videos(self.work))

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
        with patch("music_pipeline_art.prepare_release_artwork", create=True,
                   return_value={"status": "ok", "albums": {}, "held": {}}), \
                patch.object(publisher, "audio_hash", side_effect=hash_audio), \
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
        with patch("music_pipeline_art.prepare_release_artwork", create=True,
                   return_value={"status": "ok", "albums": {},
                                 "held": {no_cover: "needs_album_artwork"}}):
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

    @staticmethod
    def audio_fakes(media):
        def hash_audio(ffmpeg, path, stream=None):
            if stream is not None:
                stream.read()
            return b"SHA256=identical"

        def remux(command, **kwargs):
            path = Path(media) / Path(command[-1]).relative_to("/media")
            path.write_bytes(b"remuxed audio")

        return hash_audio, remux

    def monthly_args(self, **overrides):
        args = argparse.Namespace(
            takeout=[], spotify=[], matches=None, music_playlist=[],
            reviewed_metadata=None, apply=False, allow_partial=False,
            download=False, resume=False, retry_unavailable=False,
            jobs=1, limit=1, local_jobs=1, research_limit=0,
            official_limit=8, skip_artwork=False,
            state=self.work / "state", media=self.work / "media",
            yt_dlp="yt-dlp", cookies=None, js_runtimes="node",
            ssh_proxy=None, ssh_known_hosts=None,
        )
        args.__dict__.update(overrides)
        return args

    @staticmethod
    def fake_api(tracks=()):
        class Api:
            def music(self, kind):
                return list(tracks) if kind == "Audio" else []

            def request(self, *args, **kwargs):
                return b""

        return Api()

    def test_duration_progress_and_stream_probe_command(self):
        self.assertAlmostEqual(publisher.parse_progress_duration(
            b"out_time_us=1000000\nprogress=continue\n"
            b"out_time_us=245300000\nprogress=end\n"), 245.3)
        self.assertAlmostEqual(publisher.parse_progress_duration(
            b"out_time_ms=245300000\n"), 245.3)
        self.assertAlmostEqual(publisher.parse_progress_duration(
            b"out_time=00:04:05.300000\n"), 245.3)
        self.assertIsNone(publisher.parse_progress_duration(
            b"out_time=N/A\nprogress=end\n"))
        self.assertIsNone(publisher.parse_progress_duration(b""))
        media = (self.work / "media").resolve()
        work = media / "work"
        work.mkdir(parents=True)
        seen = {}

        def fake(command, **kwargs):
            seen["command"] = command
            hash_index = command.index("-f")
            hash_container = command[hash_index + 2]
            (media / Path(hash_container).relative_to("/media")).write_bytes(b"SHA256=test\n")
            return subprocess.CompletedProcess(
                command, 0, b"out_time_us=245300000\nprogress=end\n", b"")

        with patch.object(publisher.subprocess, "run", side_effect=fake):
            digest, duration = publisher.audio_hash_with_duration(
                ["ffmpeg"], "pipe:0", None, media, work)
        self.assertEqual(digest, b"SHA256=test\n")
        self.assertAlmostEqual(duration, 245.3)
        command = seen["command"]
        self.assertEqual(command[command.index("-progress") + 1], "pipe:1")
        self.assertEqual(command[command.index("null") + 1], "/dev/null")
        self.assertEqual(command[command.index("-f") + 1], "hash")
        self.assertEqual(list(work.glob(".hash-*")), [])

    def test_publisher_accepts_reviewed_duration_within_tolerance(self):
        media = self.work / "media"
        state = self.work / "state"
        video = "AAAAAAAAAAA"
        (media / "music/Release").mkdir(parents=True)
        (media / "music/Release/cover.jpg").write_bytes(b"cover")
        (state / "audio").mkdir(parents=True)
        (state / "audio" / f"{video}.webm").write_bytes(b"staged audio")
        metadata = {video: {"Song Title": "Song", "Album Title": "Release",
                            "Artist Name 1": "Artist",
                            "Expected Duration Seconds": 245.0}}
        failures, artwork = {}, {}
        hash_audio, remux = self.audio_fakes(media)
        with patch("music_pipeline_art.prepare_release_artwork", create=True,
                   return_value={"status": "ok", "albums": {}, "held": {}}), \
                patch.object(publisher, "audio_hash_with_duration",
                             return_value=(b"SHA256=identical", 249.0)) as probe, \
                patch.object(publisher, "audio_hash", side_effect=hash_audio), \
                patch.object(publisher.subprocess, "run", side_effect=remux):
            published = publisher.publish(state, media, metadata, {video}, jobs=1,
                                          failures=failures, artwork_report=artwork)
        self.assertEqual(set(published), {video})
        self.assertEqual(failures, {})
        self.assertEqual(probe.call_count, 2)
        self.assertTrue((media / "music/Release" / f"Song [{video}].opus").is_file())
        self.assertEqual((state / "audio" / f"{video}.webm").read_bytes(), b"staged audio")

    def test_publisher_rejects_reviewed_duration_mismatch(self):
        media = self.work / "media"
        state = self.work / "state"
        video = "AAAAAAAAAAA"
        (media / "music/Release").mkdir(parents=True)
        (media / "music/Release/cover.jpg").write_bytes(b"cover")
        (state / "audio").mkdir(parents=True)
        (state / "audio" / f"{video}.webm").write_bytes(b"staged audio")
        metadata = {video: {"Song Title": "Song", "Album Title": "Release",
                            "Artist Name 1": "Artist",
                            "Expected Duration Seconds": 245.0}}
        failures, artwork = {}, {}
        hash_audio, remux = self.audio_fakes(media)
        with patch("music_pipeline_art.prepare_release_artwork", create=True,
                   return_value={"status": "ok", "albums": {}, "held": {}}), \
                patch.object(publisher, "audio_hash_with_duration",
                             return_value=(b"SHA256=identical", 260.0)), \
                patch.object(publisher, "audio_hash", side_effect=hash_audio), \
                patch.object(publisher.subprocess, "run", side_effect=remux) as run:
            published = publisher.publish(state, media, metadata, {video}, jobs=1,
                                          failures=failures, artwork_report=artwork)
        self.assertEqual(published, {})
        self.assertEqual(failures, {video: "needs_duration_review"})
        self.assertFalse((media / "music/Release" / f"Song [{video}].opus").exists())
        self.assertEqual((state / "audio" / f"{video}.webm").read_bytes(), b"staged audio")
        run.assert_not_called()

    def test_publisher_skips_duration_probe_without_reviewed_expectation(self):
        media = self.work / "media"
        state = self.work / "state"
        video = "AAAAAAAAAAA"
        (media / "music/Release").mkdir(parents=True)
        (media / "music/Release/cover.jpg").write_bytes(b"cover")
        (state / "audio").mkdir(parents=True)
        (state / "audio" / f"{video}.webm").write_bytes(b"staged audio")
        metadata = {video: {"Song Title": "Song", "Album Title": "Release",
                            "Artist Name 1": "Artist"}}
        failures, artwork = {}, {}
        hash_audio, remux = self.audio_fakes(media)
        with patch("music_pipeline_art.prepare_release_artwork", create=True,
                   return_value={"status": "ok", "albums": {}, "held": {}}), \
                patch.object(publisher, "audio_hash_with_duration") as probe, \
                patch.object(publisher, "audio_hash", side_effect=hash_audio), \
                patch.object(publisher.subprocess, "run", side_effect=remux):
            published = publisher.publish(state, media, metadata, {video}, jobs=1,
                                          failures=failures, artwork_report=artwork)
        probe.assert_not_called()
        self.assertEqual(set(published), {video})
        self.assertEqual(failures, {})

    def test_publisher_rejects_existing_duration_mismatch_without_changes(self):
        media = self.work / "media"
        state = self.work / "state"
        video = "AAAAAAAAAAA"
        folder = media / "music/Release"
        folder.mkdir(parents=True)
        (folder / "cover.jpg").write_bytes(b"cover")
        published_file = folder / f"Song [{video}].opus"
        published_file.write_bytes(b"published audio")
        (state / "audio").mkdir(parents=True)
        (state / "audio" / f"{video}.webm").write_bytes(b"staged original")
        manifest = {video: {"path": f"/media/music/Release/Song [{video}].opus",
                            "needs_metadata_review": False}}
        write_json(state / "published.json", manifest)
        metadata = {video: {"Song Title": "Song", "Album Title": "Release",
                            "Artist Name 1": "Artist",
                            "Expected Duration Seconds": 245.0}}
        failures = {}

        def probe(ffmpeg, input_path, stream, media_arg, work):
            duration = 245.0 if input_path == "pipe:0" else 260.0
            return b"SHA256=identical", duration

        with patch.object(publisher, "audio_hash_with_duration", side_effect=probe), \
                patch.object(publisher.subprocess, "run") as run:
            published = publisher.publish(state, media, metadata, {video}, jobs=1,
                                          failures=failures)
        self.assertEqual(failures, {video: "needs_duration_review"})
        self.assertEqual(published, manifest)
        self.assertEqual(published_file.read_bytes(), b"published audio")
        self.assertEqual(list((media / "music").rglob("*.opus")), [published_file])
        run.assert_not_called()

    def test_publisher_preflights_artwork_before_exposing_audio(self):
        media = self.work / "media"
        state = self.work / "state"
        ready, held = "AAAAAAAAAAA", "BBBBBBBBBBB"
        for album in ("Ready album", "Held album"):
            (media / "music" / album).mkdir(parents=True)
        (state / "audio").mkdir(parents=True)
        originals = {ready: b"ready audio", held: b"held audio"}
        for video, data in originals.items():
            (state / "audio" / f"{video}.webm").write_bytes(data)
        metadata = {
            ready: {"Song Title": "Ready", "Album Title": "Ready album", "Artist Name 1": "Artist"},
            held: {"Song Title": "Held", "Album Title": "Held album", "Artist Name 1": "Artist"},
        }
        calls = []

        def prepare_art(state_arg, media_arg, metadata_arg, pending, official_limit, indexed_covers=()):
            calls.append({
                "state": Path(state_arg),
                "media": Path(media_arg),
                "pending": set(pending),
                "limit": official_limit,
                "indexed": set(indexed_covers),
                "audio": [str(path.relative_to(media)) for path in Path(media).rglob("*.opus")]
                         + [str(path.relative_to(media)) for path in Path(media).rglob("*.m4a")],
            })
            (Path(media) / "music/Ready album/cover.jpg").write_bytes(b"art")
            return {"ready": [ready], "holds": {held: "official_art_unavailable"},
                    "installed": 1, "verified": 1}

        failures, artwork = {}, {}
        hash_audio, remux = self.audio_fakes(media)
        with patch("music_pipeline_art.prepare_release_artwork", side_effect=prepare_art, create=True), \
                patch.object(publisher, "audio_hash", side_effect=hash_audio), \
                patch.object(publisher.subprocess, "run", side_effect=remux):
            published = publisher.publish(state, media, metadata, {ready, held}, jobs=1,
                                          failures=failures, official_limit=8,
                                          artwork_report=artwork)
        self.assertEqual(set(published), {ready})
        self.assertEqual(failures, {held: "official_art_unavailable"})
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["state"], state.resolve())
        self.assertEqual(calls[0]["media"], media.resolve())
        self.assertEqual(calls[0]["pending"], {ready, held})
        self.assertEqual(calls[0]["limit"], 8)
        self.assertEqual(calls[0]["indexed"], set())
        self.assertEqual(calls[0]["audio"], [])
        self.assertEqual(artwork["status"], "prepared")
        self.assertEqual(artwork["ready"], [ready])
        self.assertEqual(artwork["holds"], {held: "official_art_unavailable"})
        self.assertEqual((state / "audio" / f"{ready}.webm").read_bytes(), originals[ready])
        self.assertEqual((state / "audio" / f"{held}.webm").read_bytes(), originals[held])
        self.assertTrue((media / "music/Ready album" / f"Ready [{ready}].opus").is_file())
        self.assertEqual(list((media / "music/Held album").iterdir()), [])

    def test_publisher_fails_closed_when_artwork_preflight_raises(self):
        media = self.work / "media"
        state = self.work / "state"
        covered, uncovered = "AAAAAAAAAAA", "BBBBBBBBBBB"
        (media / "music/Covered album").mkdir(parents=True)
        (media / "music/Covered album/cover.jpg").write_bytes(b"cover")
        (media / "music/Uncovered album").mkdir(parents=True)
        (state / "audio").mkdir(parents=True)
        for video in (covered, uncovered):
            (state / "audio" / f"{video}.webm").write_bytes(b"staged")
        metadata = {
            covered: {"Song Title": "Covered", "Album Title": "Covered album", "Artist Name 1": "Artist"},
            uncovered: {"Song Title": "Uncovered", "Album Title": "Uncovered album", "Artist Name 1": "Artist"},
        }
        seen = []

        def fail(*args, **kwargs):
            seen.extend(str(path) for path in Path(media).rglob("*.opus"))
            raise OSError("provider down")

        failures, artwork = {}, {}
        hash_audio, remux = self.audio_fakes(media)
        with patch("music_pipeline_art.prepare_release_artwork", side_effect=fail, create=True), \
                patch.object(publisher, "audio_hash", side_effect=hash_audio), \
                patch.object(publisher.subprocess, "run", side_effect=remux):
            published = publisher.publish(state, media, metadata, {covered, uncovered}, jobs=1,
                                          failures=failures, artwork_report=artwork)
        self.assertEqual(seen, [])
        self.assertEqual(set(published), {covered})
        self.assertEqual(failures, {uncovered: "artwork_preflight_failed"})
        self.assertEqual(artwork["status"], "failed")
        self.assertIn("provider down", artwork["error"])
        self.assertEqual(artwork["ready"], [covered])
        self.assertEqual(artwork["holds"], {uncovered: "artwork_preflight_failed"})
        self.assertEqual(list((media / "music/Uncovered album").iterdir()), [])
        with patch("music_pipeline_art.prepare_release_artwork", side_effect=fail, create=True), \
                patch.object(publisher, "audio_hash", side_effect=hash_audio), \
                patch.object(publisher.subprocess, "run", side_effect=remux):
            with self.assertRaisesRegex(ValueError, "artwork_preflight_failed"):
                publisher.publish(state, media, metadata, {uncovered}, failures=None)
        self.assertEqual(list((media / "music/Uncovered album").iterdir()), [])

    def test_publisher_defers_when_artwork_preflight_is_busy(self):
        media = self.work / "media"
        state = self.work / "state"
        video = "AAAAAAAAAAA"
        (media / "music/Release").mkdir(parents=True)
        (media / "music/Release/cover.jpg").write_bytes(b"cover")
        (state / "audio").mkdir(parents=True)
        (state / "audio" / f"{video}.webm").write_bytes(b"staged original")
        metadata = {video: {"Song Title": "Song", "Album Title": "Release",
                            "Artist Name 1": "Artist"}}
        failures, artwork = {}, {}
        with patch("music_pipeline_art.prepare_release_artwork", create=True,
                   return_value={"status": "busy", "albums": {}, "held": {}}):
            published = publisher.publish(state, media, metadata, {video}, jobs=1,
                                          failures=failures, artwork_report=artwork)
        self.assertEqual(published, {})
        self.assertEqual(failures, {video: "artwork_preflight_busy"})
        self.assertEqual(artwork["status"], "failed")
        self.assertEqual(artwork["helper_status"], "busy")
        self.assertFalse((media / "music/Release" / f"Song [{video}].opus").exists())
        self.assertEqual((state / "audio" / f"{video}.webm").read_bytes(), b"staged original")

    def test_skip_artwork_publishes_only_existing_covered_albums(self):
        media = self.work / "media"
        state = self.work / "state"
        local, indexed, blank = "AAAAAAAAAAA", "BBBBBBBBBBB", "CCCCCCCCCCC"
        for album in ("Local album", "Indexed album", "Blank album"):
            (media / "music" / album).mkdir(parents=True)
        (media / "music/Local album/cover.jpg").write_bytes(b"cover")
        (state / "audio").mkdir(parents=True)
        for video in (local, indexed, blank):
            (state / "audio" / f"{video}.webm").write_bytes(b"staged")
        metadata = {
            local: {"Song Title": "Local", "Album Title": "Local album", "Artist Name 1": "Artist"},
            indexed: {"Song Title": "Indexed", "Album Title": "Indexed album", "Artist Name 1": "Artist"},
            blank: {"Song Title": "Blank", "Album Title": "Blank album", "Artist Name 1": "Artist"},
        }
        failures, artwork = {}, {}
        hash_audio, remux = self.audio_fakes(media)
        with patch("music_pipeline_art.prepare_release_artwork", create=True) as prepare_art, \
                patch.object(publisher, "audio_hash", side_effect=hash_audio), \
                patch.object(publisher.subprocess, "run", side_effect=remux):
            published = publisher.publish(
                state, media, metadata, {local, indexed, blank}, jobs=1, failures=failures,
                indexed_covers={"/media/music/Indexed album"}, skip_artwork=True,
                artwork_report=artwork,
            )
        prepare_art.assert_not_called()
        self.assertEqual(set(published), {local, indexed})
        self.assertEqual(failures, {blank: "needs_album_artwork"})
        self.assertEqual(artwork["status"], "skipped")
        self.assertEqual(artwork["already_covered"], sorted([local, indexed]))
        self.assertEqual(artwork["requested"], [blank])
        self.assertEqual(list((media / "music/Blank album").iterdir()), [])

    def test_real_artwork_helper_existing_local_contract(self):
        media = self.work / "media"
        state = self.work / "state"
        (media / "music/Release").mkdir(parents=True)
        (media / "music/Release/cover.jpg").write_bytes(b"cover")
        video = "AAAAAAAAAAA"
        metadata = {video: {"Song Title": "Song", "Album Title": "Release",
                            "Artist Name 1": "Artist"}}
        ready, holds, report = publisher.preflight_artwork(
            state, media.resolve(), metadata, {video}, 0)
        self.assertEqual(ready, {video})
        self.assertEqual(holds, {})
        self.assertEqual(report["status"], "prepared")
        self.assertEqual(report["helper_status"], "ok")
        self.assertEqual(report["albums"]["Release"]["status"], "existing_local")

    def test_artwork_helper_contract_statuses_are_accepted(self):
        media = self.work / "media"
        (media / "music/Release").mkdir(parents=True)
        video = "AAAAAAAAAAA"
        metadata = {video: {"Song Title": "Song", "Album Title": "Release",
                            "Artist Name 1": "Artist"}}
        for status in ("existing_local", "existing_indexed", "existing_generated",
                       "installed_official", "installed_generated"):
            with self.subTest(status=status):
                outcome = {"status": "ok", "held": {},
                           "albums": {"Release": {"status": status, "videos": [video]}}}
                ready, holds, details = publisher.normalise_artwork_outcome(
                    outcome, {video}, media, metadata, lambda item: True)
                self.assertEqual(ready, {video})
                self.assertEqual(holds, {})
                self.assertEqual(details["helper_status"], "ok")
        outcome = {"status": "ok", "held": {video: "existing_artwork_not_cover"},
                   "albums": {"Release": {"status": "existing_local", "videos": [video]}}}
        ready, holds, _ = publisher.normalise_artwork_outcome(
            outcome, {video}, media, metadata, lambda item: True)
        self.assertEqual(ready, set())
        self.assertEqual(holds, {video: "existing_artwork_not_cover"})
        outcome = {"status": "busy", "held": {}, "albums": {}}
        ready, holds, details = publisher.normalise_artwork_outcome(
            outcome, {video}, media, metadata, lambda item: False)
        self.assertEqual(ready, set())
        self.assertEqual(holds, {video: "artwork_preflight_busy"})
        self.assertEqual(details["status"], "failed")

    def test_monthly_plan_has_no_artwork_preflight_or_network_effect(self):
        media = self.work / "media"
        state = self.work / "state"
        (media / "music").mkdir(parents=True)
        (state / "audio").mkdir(parents=True)
        video = "AAAAAAAAAAA"
        (state / "audio" / f"{video}.webm").write_bytes(b"staged")
        songs = {video: {"Song Title": "Song", "Album Title": "Album", "Artist Name 1": "Artist"}}
        args = self.monthly_args()
        with patch.object(monthly, "read_exports",
                          return_value=(songs, {}, {}, {video}, [], {})), \
                patch("music_pipeline_art.prepare_release_artwork", create=True) as prepare_art, \
                patch.object(monthly, "fill_artwork") as fill, \
                patch.object(monthly.subprocess, "run") as run:
            tracks, metadata, report = monthly.run(args, self.fake_api())
        prepare_art.assert_not_called()
        fill.assert_not_called()
        run.assert_not_called()
        self.assertEqual(tracks, [])
        self.assertEqual(metadata[video]["Song Title"], "Song")
        self.assertEqual(report["artwork"], {
            "status": "not_run", "reason": "dry_run", "ready": [], "holds": {},
        })
        self.assertEqual(report["tracks"][f"youtube:{video}"]["status"], "staged")
        self.assertTrue((state / "monthly-report.json").is_file())

    def test_monthly_apply_preflights_artwork_and_reports_per_track_holds(self):
        media = self.work / "media"
        state = self.work / "state"
        ready, held = "AAAAAAAAAAA", "BBBBBBBBBBB"
        for album in ("Ready album", "Held album"):
            (media / "music" / album).mkdir(parents=True)
        (state / "audio").mkdir(parents=True)
        for video in (ready, held):
            (state / "audio" / f"{video}.webm").write_bytes(b"staged")
        songs = {
            ready: {"Song Title": "Ready", "Album Title": "Ready album", "Artist Name 1": "Artist"},
            held: {"Song Title": "Held", "Album Title": "Held album", "Artist Name 1": "Artist"},
        }
        calls = []

        def prepare_art(state_arg, media_arg, metadata_arg, pending, official_limit, indexed_covers=()):
            calls.append({
                "pending": set(pending),
                "audio": [str(path) for path in Path(media).rglob("*.opus")],
            })
            (Path(media) / "music/Ready album/cover.jpg").write_bytes(b"art")
            return {"ready": [ready], "holds": {held: "official_art_unavailable"}}

        args = self.monthly_args(apply=True, official_limit=4)
        hash_audio, remux = self.audio_fakes(media)
        with patch.object(monthly, "read_exports",
                          return_value=(songs, {}, {}, {ready, held}, [], {})), \
                patch.object(monthly, "indexed_after_publish",
                             side_effect=lambda api, published, tracks: tracks), \
                patch("music_pipeline_art.prepare_release_artwork", side_effect=prepare_art, create=True), \
                patch.object(monthly, "fill_artwork", return_value={"status": "ok"}) as fill, \
                patch.object(publisher, "audio_hash", side_effect=hash_audio), \
                patch.object(publisher.subprocess, "run", side_effect=remux):
            tracks, metadata, report = monthly.run(args, self.fake_api())
        self.assertEqual(calls[0]["pending"], {ready, held})
        self.assertEqual(calls[0]["audio"], [])
        self.assertEqual(report["artwork"]["holds"], {held: "official_art_unavailable"})
        self.assertEqual(report["publish_errors"], {held: "official_art_unavailable"})
        self.assertEqual(report["published_paths_this_run"],
                         [f"/media/music/Ready album/Ready [{ready}].opus"])
        self.assertEqual(report["reviewed_metadata"]["entries"], 0)
        self.assertEqual(report["library_artwork"], {"status": "ok"})
        fill.assert_called_once()
        manifest = json.loads((state / "published.json").read_text())
        self.assertEqual(set(manifest), {ready})
        self.assertTrue((media / "music/Ready album" / f"Ready [{ready}].opus").is_file())
        self.assertEqual(list((media / "music/Held album").iterdir()), [])
        for video in (ready, held):
            self.assertEqual((state / "audio" / f"{video}.webm").read_bytes(), b"staged")

    def test_monthly_apply_merges_reviewed_metadata_before_publication(self):
        media = self.work / "media"
        state = self.work / "state"
        video = "AAAAAAAAAAA"
        (media / "music").mkdir(parents=True)
        (state / "audio").mkdir(parents=True)
        (state / "audio" / f"{video}.webm").write_bytes(b"staged")
        reviewed = self.work / "reviewed.json"
        reviewed.write_text(json.dumps({
            video: {
                "source": "https://open.spotify.com/album/example",
                "metadata": {
                    "Song Title": "Reviewed",
                    "Album Title": "Reviewed album",
                    "Artist Name 1": "Reviewed artist",
                    "MusicBrainz Release ID": "19ADF9FF-689A-49BC-A23D-A7A375A9E13D",
                    "Expected Duration Seconds": 245.0,
                },
            },
        }))
        seen = {}

        def prepare_art(state_arg, media_arg, metadata_arg, pending, official_limit, indexed_covers=()):
            seen.update({key: dict(value) for key, value in metadata_arg.items()})
            (Path(media_arg) / "music/Reviewed album").mkdir(parents=True, exist_ok=True)
            (Path(media_arg) / "music/Reviewed album/cover.jpg").write_bytes(b"art")
            return {"ready": list(pending), "holds": {}}

        args = self.monthly_args(apply=True, reviewed_metadata=reviewed, official_limit=0)
        songs = {video: {}}
        hash_audio, remux = self.audio_fakes(media)
        with patch.object(monthly, "read_exports",
                          return_value=(songs, {}, {}, {video}, [], {})), \
                patch.object(monthly, "indexed_after_publish",
                             side_effect=lambda api, published, tracks: tracks), \
                patch("music_pipeline_art.prepare_release_artwork", side_effect=prepare_art, create=True), \
                patch.object(monthly, "fill_artwork", return_value={"status": "ok"}) as fill, \
                patch.object(publisher, "audio_hash_with_duration",
                             return_value=(b"SHA256=identical", 245.0)), \
                patch.object(publisher, "audio_hash", side_effect=hash_audio), \
                patch.object(publisher.subprocess, "run", side_effect=remux):
            tracks, metadata, report = monthly.run(args, self.fake_api())
        self.assertEqual(seen[video]["Song Title"], "Reviewed")
        self.assertEqual(seen[video]["Album Title"], "Reviewed album")
        self.assertEqual(seen[video]["MusicBrainz Release ID"],
                         "19adf9ff-689a-49bc-a23d-a7a375a9e13d")
        self.assertEqual(seen[video]["Expected Duration Seconds"], 245.0)
        self.assertNotIn("Expected Duration Seconds", fill.call_args.args[5][video])
        self.assertEqual(report["reviewed_metadata"]["applied"], [video])
        self.assertEqual(report["reviewed_metadata"]["skipped"], {})
        self.assertEqual(report["publish_errors"], {})
        self.assertTrue((media / "music/Reviewed album" / f"Reviewed [{video}].opus").is_file())

    def test_reviewed_metadata_merges_staged_and_preserves_published(self):
        staged, published = "AAAAAAAAAAA", "BBBBBBBBBBB"
        metadata = {
            staged: {"Song Title": "Old", "Album Title": "Old album",
                     "Artist Name 1": "Old artist", "Artist Name 2": "Guest",
                     "MusicBrainz Album Id": "00000000-0000-0000-0000-000000000000"},
            published: {"Song Title": "Keep", "Album Title": "Old album", "Artist Name 1": "Keep"},
        }
        reviewed = self.work / "reviewed.json"
        reviewed.write_text(json.dumps({
            staged: {
                "source": "https://example.com/release/staged",
                "metadata": {"Song Title": "New", "Album Title": "New album",
                             "Album Artist": "New album artist", "Artist Name 1": "New artist",
                             "Artist Name 2": "Featured", "Track Number": 3,
                             "MusicBrainz Release ID": "19ADF9FF-689A-49BC-A23D-A7A375A9E13D",
                             "Expected Duration Seconds": 245.0},
            },
            published: {
                "source": "https://example.com/release/published",
                "metadata": {"Song Title": "Changed", "Album Title": "Changed",
                             "Artist Name 1": "Changed"},
            },
        }))
        entries = publisher.load_reviewed_metadata(reviewed)
        report = publisher.apply_reviewed_metadata(metadata, entries, {staged, published}, {published})
        self.assertEqual(report["applied"], [staged])
        self.assertEqual(report["skipped"], {published: "already_published_unchanged"})
        self.assertEqual(report["sources"], {staged: "https://example.com/release/staged"})
        self.assertEqual(metadata[staged], {
            "Song Title": "New", "Album Title": "New album",
            "Album Artist": "New album artist", "Artist Name 1": "New artist",
            "Artist Name 2": "Featured", "Track Number": "3",
            "MusicBrainz Release ID": "19adf9ff-689a-49bc-a23d-a7a375a9e13d",
            "Expected Duration Seconds": 245.0,
        })
        self.assertEqual(metadata[published], {
            "Song Title": "Keep", "Album Title": "Old album", "Artist Name 1": "Keep",
        })
        again = publisher.apply_reviewed_metadata(metadata, entries, {staged, published}, {published})
        self.assertEqual(again["applied"], [staged])
        self.assertEqual(again["skipped"], {published: "already_published_unchanged"})
        self.assertEqual(metadata[staged]["Song Title"], "New")
        self.assertEqual(publisher.apply_reviewed_metadata(
            metadata, entries, set(), {published})["skipped"][staged], "not_staged")
        self.assertEqual(publisher.apply_reviewed_metadata(
            metadata, entries, {staged}, {published}, known={published})["skipped"][staged],
            "not_in_import")

    def test_musicbrainz_release_id_reaches_artwork_helper(self):
        artwork = importlib.import_module("music-artwork")
        release_id, error = artwork.metadata_release_id([{
            "MusicBrainz Release ID": "19ADF9FF-689A-49BC-A23D-A7A375A9E13D",
        }])
        self.assertIsNone(error)
        self.assertEqual(release_id, "19adf9ff-689a-49bc-a23d-a7a375a9e13d")

    def test_reviewed_metadata_rejects_unsafe_or_incomplete_evidence(self):
        path = self.work / "reviewed.json"
        good = {"Song Title": "Song", "Album Title": "Album", "Artist Name 1": "Artist"}
        cases = [
            ({"AAAAAAAAAAA": {"source": "http://example.com/release", "metadata": good}},
             "HTTPS"),
            ({"AAAAAAAAAAA": {"source": "https://user:pass@example.com/release", "metadata": good}},
             "HTTPS"),
            ({"AAAAAAAAAAA": {"source": "https://example.com/release",
                             "metadata": {"Album Title": "Album", "Artist Name 1": "Artist"}}},
             "Song Title"),
            ({"AAAAAAAAAAA": {"source": "https://example.com/release",
                             "metadata": good | {"Path": "/media/music/x"}}},
             "unsupported metadata"),
            ({"AAAAAAAAAAA": {"source": "https://example.com/release", "metadata": good,
                             "note": "extra"}},
             "exactly source and metadata"),
            ({"short": {"source": "https://example.com/release", "metadata": good}},
             "Invalid video ID"),
            ({"AAAAAAAAAAA": {"source": "https://example.com/release",
                             "metadata": {"Song Title": "Song", "Album Title": "Album",
                                          "Artist Name 3": "Artist"}}},
             "contiguously"),
            ({"AAAAAAAAAAA": {"source": "https://example.com/release",
                             "metadata": good | {"Track Number": 0}}},
             "positive integer"),
            ({"AAAAAAAAAAA": {"source": "https://example.com/release",
                             "metadata": good | {"Song Title": "YouTube - Song"}}},
             "release review"),
            ({"AAAAAAAAAAA": {"source": "https://example.com/release",
                             "metadata": good | {"MusicBrainz Release ID": "not-a-uuid"}}},
             "canonical UUID"),
            ({"AAAAAAAAAAA": {"source": "https://example.com/release",
                             "metadata": good | {
                                 "MusicBrainz Release ID": "19adf9ff-689a-49bc-a23d"}}},
             "canonical UUID"),
            ({"AAAAAAAAAAA": {"source": "https://example.com/release",
                             "metadata": good | {"Expected Duration Seconds": "245"}}},
             "must be numeric"),
            ({"AAAAAAAAAAA": {"source": "https://example.com/release",
                             "metadata": good | {"Expected Duration Seconds": 0}}},
             "between 1 and 14400"),
            ({"AAAAAAAAAAA": {"source": "https://example.com/release",
                             "metadata": good | {"Expected Duration Seconds": 14401}}},
             "between 1 and 14400"),
            ({"AAAAAAAAAAA": {"source": "https://example.com/release",
                             "metadata": good | {"Expected Duration Seconds": True}}},
             "must be numeric"),
            ({"AAAAAAAAAAA": {"source": "https://example.com/release",
                             "metadata": good | {"Expected Duration Seconds": 10 ** 400}}},
             "between 1 and 14400"),
        ]
        for payload, pattern in cases:
            with self.subTest(pattern=pattern):
                path.write_text(json.dumps(payload))
                with self.assertRaisesRegex(ValueError, pattern):
                    publisher.load_reviewed_metadata(path)
        path.write_text('{"AAAAAAAAAAA": {"source": "https://example.com", "metadata": '
                        '{"Song Title": "Song", "Song Title": "Other", "Album Title": "Album", '
                        '"Artist Name 1": "Artist"}}}')
        with self.assertRaisesRegex(ValueError, "duplicate"):
            publisher.load_reviewed_metadata(path)

    def test_reviewed_metadata_never_moves_or_retags_published_target(self):
        media = self.work / "media"
        state = self.work / "state"
        video = "AAAAAAAAAAA"
        folder = media / "music/Old album"
        folder.mkdir(parents=True)
        (folder / "cover.jpg").write_bytes(b"cover")
        published_file = folder / f"Track [{video}].opus"
        published_file.write_bytes(b"published audio")
        (state / "audio").mkdir(parents=True)
        (state / "audio" / f"{video}.webm").write_bytes(b"staged original")
        manifest = {video: {"path": f"/media/music/Old album/Track [{video}].opus",
                            "needs_metadata_review": False}}
        write_json(state / "published.json", manifest)
        metadata = {video: {"Song Title": "Track", "Album Title": "Old album",
                            "Artist Name 1": "Artist"}}
        reviewed = self.work / "reviewed.json"
        reviewed.write_text(json.dumps({
            video: {"source": "https://example.com/release/published",
                    "metadata": {"Song Title": "Changed", "Album Title": "Changed album",
                                 "Artist Name 1": "Changed"}},
        }))
        entries = publisher.load_reviewed_metadata(reviewed)
        report = publisher.apply_reviewed_metadata(metadata, entries, {video}, set(manifest))
        self.assertEqual(report["skipped"], {video: "already_published_unchanged"})
        self.assertEqual(metadata[video]["Song Title"], "Track")
        failures, artwork = {}, {}
        hash_audio, remux = self.audio_fakes(media)
        with patch.object(publisher, "audio_hash", side_effect=hash_audio), \
                patch.object(publisher.subprocess, "run", side_effect=remux) as run:
            result = publisher.publish(state, media, metadata, {video}, jobs=1,
                                       failures=failures, artwork_report=artwork)
        self.assertEqual(result, manifest)
        self.assertEqual(failures, {})
        self.assertEqual(artwork["status"], "nothing_pending")
        run.assert_not_called()
        self.assertEqual(published_file.read_bytes(), b"published audio")
        self.assertEqual(list((media / "music").rglob("*.opus")), [published_file])
        self.assertFalse((media / "music/Changed album").exists())

    def test_standalone_publish_cli_accepts_reviewed_metadata(self):
        media = self.work / "media"
        state = self.work / "state"
        video = "AAAAAAAAAAA"
        (media / "music/Old album").mkdir(parents=True)
        (media / "music/Old album/cover.jpg").write_bytes(b"cover")
        (state / "audio").mkdir(parents=True)
        (state / "audio" / f"{video}.webm").write_bytes(b"staged")
        write_json(state / "inventory.json", {"tracks": {video: {"status": "staged"}}})
        metadata = {video: {"Song Title": "Old", "Album Title": "Old album",
                            "Artist Name 1": "Artist"}}
        reviewed = self.work / "reviewed.json"
        reviewed.write_text(json.dumps({
            video: {"source": "https://example.com/release/cli",
                    "metadata": {"Song Title": "Reviewed", "Album Title": "Old album",
                                 "Artist Name 1": "Artist"}},
        }))
        hash_audio, remux = self.audio_fakes(media)
        with patch.object(sys, "argv", [
                    "music-publish.py", "takeout.tgz", "--state", str(state),
                    "--media", str(media), "--official-limit", "0",
                    "--reviewed-metadata", str(reviewed),
                ]), \
                patch.object(publisher, "music_metadata", return_value=metadata), \
                patch.object(publisher, "audio_hash", side_effect=hash_audio), \
                patch.object(publisher.subprocess, "run", side_effect=remux):
            publisher.main()
        self.assertTrue((media / "music/Old album" / f"Reviewed [{video}].opus").is_file())

    def test_monthly_cli_accepts_reviewed_metadata(self):
        media = self.work / "media"
        state = self.work / "state"
        media.mkdir()
        reviewed = self.work / "reviewed.json"
        reviewed.write_text("{}")
        with patch.object(sys, "argv", [
                    "music-monthly.py", "--takeout", "takeout.zip",
                    "--reviewed-metadata", str(reviewed),
                    "--state", str(state), "--media", str(media),
                ]), \
                patch.object(monthly, "local_jellyfin", return_value=nullcontext(object())), \
                patch.object(monthly, "run") as run:
            monthly.main()
        args = run.call_args.args[0]
        self.assertEqual(args.reviewed_metadata, reviewed)


if __name__ == "__main__":
    unittest.main()
