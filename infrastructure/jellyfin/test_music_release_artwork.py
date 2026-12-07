import fcntl
import importlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

import music_pipeline_art as pipeline


artwork = importlib.import_module("music-artwork")
JPEG = b"\xff\xd8\xff" + b"release art" + b"\xff\xd9"
RELEASE_ID = "11111111-1111-1111-1111-111111111111"
GROUP_ID = "22222222-2222-2222-2222-222222222222"


class NoPacer:
    def wait(self):
        pass


def credit(name):
    return [{"name": name, "artist": {"name": name}}]


def track(title, artist):
    return {"title": title,
            "recording": {"title": title, "artist-credit": credit(artist)}}


def release_payload(title="Album", artist="Artist", tracks=(), release_id=RELEASE_ID):
    return {
        "id": release_id,
        "title": title,
        "release-group": {"id": GROUP_ID, "title": title},
        "artist-credit": credit(artist),
        "media": [{"tracks": [track(song, name) for song, name in tracks]}],
    }


class ReleaseArtworkTests(unittest.TestCase):
    def setUp(self):
        working = tempfile.TemporaryDirectory()
        self.addCleanup(working.cleanup)
        self.root = Path(working.name)
        self.state = self.root / "state"
        self.state.mkdir()
        self.media = self.root / "media"
        (self.media / "music").mkdir(parents=True)
        pacer = patch.object(artwork.PACER, "wait", return_value=None)
        pacer.start()
        self.addCleanup(pacer.stop)

    def metadata(self, video, title="Song", album="Album", artist="Artist", **extra):
        return {video: {"Song Title": title, "Album Title": album,
                        "Artist Name 1": artist, **extra}}

    def render(self, plan, output):
        rows = json.loads(Path(plan).read_text())
        Path(output).mkdir()
        for index, _ in enumerate(rows):
            (Path(output) / f"{index}.jpg").write_bytes(JPEG)

    def install(self, folder, url, pacer=None):
        path = Path(folder) / "cover.jpg"
        if path.exists():
            raise FileExistsError
        path.write_bytes(JPEG)
        return path

    def prepare(self, metadata, pending, official_limit=5, indexed_covers=()):
        return pipeline.prepare_release_artwork(
            self.state, self.media, metadata, pending, official_limit,
            indexed_covers=indexed_covers,
        )

    def test_installs_one_verified_release_cover_and_is_idempotent(self):
        video = "AAAAAAAAAAA"
        metadata = self.metadata(video)
        resolved = {"status": "matched", "release_id": RELEASE_ID,
                    "release_group": GROUP_ID, "release": "Album"}
        with patch.object(artwork, "resolve_release", return_value=resolved) as lookup, \
                patch.object(artwork, "install_cover", side_effect=self.install):
            result = self.prepare(metadata, [video])
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["official_lookups"], 1)
        self.assertEqual(result["held"], {})
        self.assertEqual(result["albums"]["Album"]["status"], "installed_official")
        self.assertEqual((self.media / "music/Album/cover.jpg").read_bytes(), JPEG)
        self.assertEqual(lookup.call_args.kwargs["artist"], "Artist")
        cache = json.loads((self.state / "release-artwork.json").read_text())
        self.assertEqual(cache["Album"]["official"], "matched")
        self.assertEqual(cache["Album"]["release_id"], RELEASE_ID)

        with patch.object(artwork, "resolve_release") as second_lookup:
            result = self.prepare(metadata, [video])
        second_lookup.assert_not_called()
        self.assertEqual(result["albums"]["Album"]["status"], "existing_local")
        self.assertEqual((self.media / "music/Album/cover.jpg").read_bytes(), JPEG)

    def test_explicit_release_id_is_used_and_verified(self):
        video = "AAAAAAAAAAA"
        metadata = self.metadata(video, **{"MusicBrainz Release ID": RELEASE_ID})
        resolved = {"status": "matched", "release_id": RELEASE_ID,
                    "release_group": GROUP_ID, "release": "Album"}
        with patch.object(artwork, "resolve_release", return_value=resolved) as lookup, \
                patch.object(artwork, "install_cover", side_effect=self.install):
            result = self.prepare(metadata, [video])
        self.assertEqual(result["albums"]["Album"]["status"], "installed_official")
        self.assertEqual(lookup.call_args.kwargs["release_id"], RELEASE_ID)

    def test_explicit_release_mismatch_is_cached_and_held(self):
        video = "AAAAAAAAAAA"
        metadata = self.metadata(video, **{"MusicBrainz Release ID": RELEASE_ID})
        mismatch = {"status": "release_mismatch", "release_id": RELEASE_ID}
        with patch.object(artwork, "resolve_release", return_value=mismatch):
            result = self.prepare(metadata, [video])
        self.assertEqual(result["held"], {video: "release_mismatch"})
        self.assertFalse((self.media / "music/Album").exists())
        cache = json.loads((self.state / "release-artwork.json").read_text())
        self.assertEqual(cache["Album"]["official"], "release_mismatch")

        with patch.object(artwork, "resolve_release") as lookup:
            result = self.prepare(metadata, [video])
        lookup.assert_not_called()
        self.assertEqual(result["held"], {video: "release_mismatch"})

    def test_invalid_explicit_release_id_holds_without_lookup(self):
        video = "AAAAAAAAAAA"
        metadata = self.metadata(video, **{"MusicBrainz Release ID": "not-a-release"})
        with patch.object(artwork, "resolve_release") as lookup:
            result = self.prepare(metadata, [video])
        lookup.assert_not_called()
        self.assertEqual(result["held"], {video: "invalid_release_id"})
        self.assertFalse((self.media / "music/Album").exists())

    def test_only_release_ids_are_trusted_not_release_group_ids(self):
        self.assertEqual(artwork.metadata_release_id([
            {"MusicBrainz Album ID": RELEASE_ID.upper()},
        ]), (RELEASE_ID, None))
        self.assertEqual(artwork.metadata_release_id([
            {"MusicBrainz Release Group ID": RELEASE_ID},
        ]), (None, None))
        self.assertEqual(artwork.metadata_release_id([
            {"MusicBrainz Release ID": RELEASE_ID},
            {"MusicBrainz Album Id": GROUP_ID},
        ]), (None, "conflicting_release_ids"))

    def test_resolver_accepts_exactly_one_release_from_search(self):
        search = {"recordings": [
            {"title": "One", "artist-credit": credit("Artist"),
             "releases": [{"id": RELEASE_ID, "title": "Album",
                           "release-group": {"id": GROUP_ID, "title": "Album"}}]},
            {"title": "Two", "artist-credit": credit("Artist"),
             "releases": [{"id": RELEASE_ID, "title": "Album",
                           "release-group": {"id": GROUP_ID, "title": "Album"}}]},
        ]}
        payload = release_payload(tracks=[("One", "Artist"), ("Two", "Artist")])

        def fake_fetch(url, limit, pacer=None):
            if "/recording?" in url:
                return json.dumps(search).encode()
            if "/release/" + RELEASE_ID in url:
                return json.dumps(payload).encode()
            raise AssertionError(url)

        with patch.object(artwork, "fetch", side_effect=fake_fetch):
            result = artwork.resolve_release(
                "Album", [("One", "Artist"), ("Two", "Artist")],
                artist="Artist", pacer=NoPacer(),
            )
        self.assertEqual(result["status"], "matched")
        self.assertEqual(result["release_id"], RELEASE_ID)
        self.assertEqual(result["release_group"], GROUP_ID)

    def test_resolver_rejects_wrong_artist_and_extra_release_track(self):
        wrong = release_payload(artist="Other", tracks=[("Song", "Other")])
        with patch.object(artwork, "fetch", return_value=json.dumps(wrong).encode()):
            result = artwork.resolve_release(
                "Album", [("Song", "Artist")], artist="Artist",
                release_id=RELEASE_ID, pacer=NoPacer(),
            )
        self.assertEqual(result["status"], "release_mismatch")

        extra = release_payload(tracks=[("Song", "Artist"), ("Bonus", "Artist")])
        with patch.object(artwork, "fetch", return_value=json.dumps(extra).encode()):
            result = artwork.resolve_release(
                "Album", [("Song", "Artist")], artist="Artist",
                release_id=RELEASE_ID, pacer=NoPacer(),
            )
        self.assertEqual(result["status"], "release_mismatch")

    def test_unresolved_release_gets_marked_fallback_and_reuses_cache(self):
        video = "AAAAAAAAAAA"
        metadata = self.metadata(video)
        with patch.object(artwork, "resolve_release", return_value={"status": "unmatched"}) as lookup, \
                patch.object(pipeline, "render", side_effect=self.render) as render:
            result = self.prepare(metadata, [video])
        self.assertEqual(result["official_lookups"], 1)
        self.assertEqual(result["albums"]["Album"]["status"], "installed_generated")
        self.assertEqual((self.media / "music/Album/folder.jpg").read_bytes(), JPEG)
        provenance = json.loads((self.state / "generated-artwork.json").read_text())
        self.assertIn("Album", provenance)
        self.assertEqual(lookup.call_count, 1)
        self.assertEqual(render.call_count, 1)

        with patch.object(artwork, "resolve_release") as second_lookup, \
                patch.object(pipeline, "render") as second_render:
            result = self.prepare(metadata, [video])
        second_lookup.assert_not_called()
        second_render.assert_not_called()
        self.assertEqual(result["albums"]["Album"]["status"], "existing_generated")

    def test_official_limit_zero_generates_then_upgrades_later(self):
        video = "AAAAAAAAAAA"
        metadata = self.metadata(video)
        with patch.object(artwork, "resolve_release") as lookup, \
                patch.object(pipeline, "render", side_effect=self.render):
            result = self.prepare(metadata, [video], official_limit=0)
        lookup.assert_not_called()
        self.assertEqual(result["official_lookups"], 0)
        self.assertEqual(result["albums"]["Album"]["status"], "installed_generated")
        cache = json.loads((self.state / "release-artwork.json").read_text())
        self.assertEqual(cache["Album"]["official"], "deferred")

        resolved = {"status": "matched", "release_id": RELEASE_ID,
                    "release_group": GROUP_ID, "release": "Album"}
        with patch.object(artwork, "resolve_release", return_value=resolved), \
                patch.object(artwork, "install_cover", side_effect=self.install):
            result = self.prepare(metadata, [video], official_limit=1)
        self.assertEqual(result["albums"]["Album"]["status"], "installed_official")
        self.assertFalse((self.media / "music/Album/folder.jpg").exists())
        self.assertNotIn("Album", json.loads(
            (self.state / "generated-artwork.json").read_text()))

    def test_existing_reviewed_and_indexed_art_are_retained(self):
        video = "AAAAAAAAAAA"
        folder = self.media / "music/Album"
        folder.mkdir()
        (folder / "cover.jpg").write_bytes(b"reviewed")
        with patch.object(artwork, "resolve_release") as lookup:
            result = self.prepare(self.metadata(video), [video])
        lookup.assert_not_called()
        self.assertEqual(result["albums"]["Album"]["status"], "existing_local")
        self.assertEqual((folder / "cover.jpg").read_bytes(), b"reviewed")

        (folder / "cover.jpg").unlink()
        folder.rmdir()
        with patch.object(artwork, "resolve_release") as lookup:
            result = self.prepare(self.metadata(video), [video],
                                  indexed_covers={"/media/music/Album"})
        lookup.assert_not_called()
        self.assertEqual(result["albums"]["Album"]["status"], "existing_indexed")
        self.assertFalse(folder.exists())

    def test_official_cover_404_uses_marked_fallback_without_retrying(self):
        video = "AAAAAAAAAAA"
        metadata = self.metadata(video)
        resolved = {"status": "matched", "release_id": RELEASE_ID,
                    "release_group": GROUP_ID, "release": "Album"}
        missing = HTTPError("https://coverartarchive.org/release/x/front-500", 404,
                            "Not Found", {}, None)
        with patch.object(artwork, "resolve_release", return_value=resolved), \
                patch.object(artwork, "install_cover", side_effect=missing), \
                patch.object(pipeline, "render", side_effect=self.render) as render:
            result = self.prepare(metadata, [video])
        self.assertEqual(result["albums"]["Album"]["status"], "installed_generated")
        self.assertEqual(render.call_count, 1)
        cache = json.loads((self.state / "release-artwork.json").read_text())
        self.assertEqual(cache["Album"]["official"], "no_cover")
        self.assertEqual(cache["Album"]["release_id"], RELEASE_ID)

        with patch.object(artwork, "resolve_release") as lookup, \
                patch.object(pipeline, "render") as second_render:
            result = self.prepare(metadata, [video])
        lookup.assert_not_called()
        second_render.assert_not_called()
        self.assertEqual(result["albums"]["Album"]["status"], "existing_generated")

    def test_provider_stop_generates_fallbacks_and_stops_lookups(self):
        first, second = "AAAAAAAAAAA", "BBBBBBBBBBB"
        metadata = self.metadata(first, album="Album A")
        metadata.update(self.metadata(second, album="Album B"))
        throttled = HTTPError("https://musicbrainz.org/ws/2/recording", 429,
                              "Too Many Requests", {"Retry-After": "30"}, None)
        with patch.object(artwork, "resolve_release", side_effect=throttled) as lookup, \
                patch.object(pipeline, "render", side_effect=self.render) as render:
            result = self.prepare(metadata, [first, second])
        self.assertEqual(result["official_lookups"], 1)
        self.assertEqual(lookup.call_count, 1)
        self.assertEqual(render.call_count, 1)
        self.assertEqual(result["albums"]["Album A"]["status"], "installed_generated")
        self.assertEqual(result["albums"]["Album B"]["status"], "installed_generated")
        cache = json.loads((self.state / "release-artwork.json").read_text())
        self.assertEqual(cache["Album A"]["official"], "provider_stopped")
        self.assertEqual(cache["Album B"]["official"], "provider_stopped")

    def test_existing_audio_from_the_same_release_is_part_of_evidence(self):
        pending, existing = "AAAAAAAAAAA", "BBBBBBBBBBB"
        folder = self.media / "music/Album"
        folder.mkdir()
        (folder / f"Existing [{existing}].opus").write_bytes(b"audio")
        metadata = self.metadata(pending, title="New")
        metadata.update(self.metadata(existing, title="Existing"))
        resolved = {"status": "matched", "release_id": RELEASE_ID,
                    "release_group": GROUP_ID, "release": "Album"}
        with patch.object(artwork, "resolve_release", return_value=resolved) as lookup, \
                patch.object(artwork, "install_cover", side_effect=self.install):
            result = self.prepare(metadata, [pending])
        self.assertEqual(result["albums"]["Album"]["status"], "installed_official")
        self.assertEqual(set(lookup.call_args.args[1]),
                         {("New", "Artist"), ("Existing", "Artist")})

    def test_casefold_folder_collision_and_non_front_image_are_held(self):
        first = "AAAAAAAAAAA"
        variants = self.metadata(first, album="Album")
        variants.update(self.metadata("BBBBBBBBBBB", album="album"))
        with patch.object(artwork, "resolve_release") as lookup:
            result = self.prepare(variants, [first, "BBBBBBBBBBB"])
        lookup.assert_not_called()
        self.assertEqual(result["held"], {
            first: "album_folder_case_conflict",
            "BBBBBBBBBBB": "album_folder_case_conflict",
        })

        folder = self.media / "music/Album"
        folder.mkdir()
        (folder / "back.jpg").write_bytes(b"art")
        with patch.object(artwork, "resolve_release") as lookup:
            result = self.prepare(self.metadata(first), [first])
        lookup.assert_not_called()
        self.assertEqual(result["held"], {first: "existing_artwork_not_cover"})
        self.assertEqual(sorted(path.name for path in folder.iterdir()), ["back.jpg"])

    def test_cache_evidence_change_retries_official_lookup(self):
        video = "AAAAAAAAAAA"
        metadata = self.metadata(video, title="First")
        with patch.object(artwork, "resolve_release", return_value={"status": "unmatched"}), \
                patch.object(pipeline, "render", side_effect=self.render):
            self.prepare(metadata, [video])
        changed = self.metadata(video, title="Second")
        resolved = {"status": "matched", "release_id": RELEASE_ID,
                    "release_group": GROUP_ID, "release": "Album"}
        with patch.object(artwork, "resolve_release", return_value=resolved) as lookup, \
                patch.object(artwork, "install_cover", side_effect=self.install):
            result = self.prepare(changed, [video])
        self.assertEqual(lookup.call_count, 1)
        self.assertEqual(result["albums"]["Album"]["status"], "installed_official")
        self.assertFalse((self.media / "music/Album/folder.jpg").exists())

    def test_missing_artist_and_conflicting_artists_are_held(self):
        video = "AAAAAAAAAAA"
        with patch.object(artwork, "resolve_release") as lookup:
            result = self.prepare(
                {video: {"Song Title": "Song", "Album Title": "Album"}}, [video])
        lookup.assert_not_called()
        self.assertEqual(result["held"], {video: "needs_verified_metadata"})
        self.assertFalse((self.media / "music/Album").exists())

        metadata = self.metadata(video, artist="First")
        metadata.update(self.metadata("BBBBBBBBBBB", artist="Second"))
        with patch.object(artwork, "resolve_release") as lookup:
            result = self.prepare(metadata, [video, "BBBBBBBBBBB"])
        lookup.assert_not_called()
        self.assertEqual(result["held"], {video: "album_artist_conflict",
                                          "BBBBBBBBBBB": "album_artist_conflict"})
        self.assertFalse((self.media / "music/Album").exists())

    def test_partially_incomplete_album_does_not_get_generated_art(self):
        metadata = self.metadata("AAAAAAAAAAA")
        metadata["BBBBBBBBBBB"] = {"Song Title": "Other", "Album Title": "Album"}
        with patch.object(artwork, "resolve_release") as lookup, \
                patch.object(pipeline, "render") as render:
            result = self.prepare(metadata, ["AAAAAAAAAAA", "BBBBBBBBBBB"])
        lookup.assert_not_called()
        render.assert_not_called()
        self.assertEqual(result["held"], {
            "AAAAAAAAAAA": "incomplete_album_metadata",
            "BBBBBBBBBBB": "needs_verified_metadata",
        })
        self.assertFalse((self.media / "music/Album").exists())

    def test_symlink_and_non_directory_album_paths_are_rejected(self):
        video = "AAAAAAAAAAA"
        outside = self.root / "outside"
        outside.mkdir()
        (self.media / "music/Album").symlink_to(outside)
        with patch.object(artwork, "resolve_release") as lookup:
            result = self.prepare(self.metadata(video), [video])
        lookup.assert_not_called()
        self.assertEqual(result["held"], {video: "album_folder_symlink"})
        self.assertEqual(list(outside.iterdir()), [])

        (self.media / "music/Album").unlink()
        (self.media / "music/Album").write_text("not a directory")
        with patch.object(artwork, "resolve_release") as lookup:
            result = self.prepare(self.metadata(video), [video])
        lookup.assert_not_called()
        self.assertEqual(result["held"], {video: "album_path_not_directory"})

    def test_existing_unknown_audio_blocks_new_art(self):
        video = "AAAAAAAAAAA"
        folder = self.media / "music/Album"
        folder.mkdir()
        (folder / "mystery.flac").write_bytes(b"audio")
        with patch.object(artwork, "resolve_release") as lookup, \
                patch.object(pipeline, "render") as render:
            result = self.prepare(self.metadata(video), [video])
        lookup.assert_not_called()
        render.assert_not_called()
        self.assertEqual(result["held"], {video: "existing_audio_unverified"})
        self.assertEqual(sorted(path.name for path in folder.iterdir()), ["mystery.flac"])

    def test_existing_marked_fallback_is_never_overwritten_by_manual_art(self):
        video = "AAAAAAAAAAA"
        folder = self.media / "music/Album"
        folder.mkdir()
        (folder / "folder.jpg").write_bytes(b"manual")
        with patch.object(artwork, "resolve_release") as lookup:
            result = self.prepare(self.metadata(video), [video])
        lookup.assert_not_called()
        self.assertEqual(result["albums"]["Album"]["status"], "existing_local")
        self.assertEqual((folder / "folder.jpg").read_bytes(), b"manual")

    def test_standalone_artwork_uses_explicit_release_id(self):
        video = "AAAAAAAAAAA"
        folder = self.media / "music/Album"
        folder.mkdir(parents=True)
        track = folder / f"Track [{video}].opus"
        track.write_bytes(b"audio")
        (self.state / "published.json").write_text(json.dumps({
            video: {"path": "/media/music/Album/" + track.name},
        }))
        metadata = self.state / "metadata.json"
        metadata.write_text(json.dumps(self.metadata(
            video, **{"MusicBrainz Release ID": RELEASE_ID})))
        resolved = {"status": "matched", "release_id": RELEASE_ID,
                    "release_group": GROUP_ID, "release": "Album"}
        with patch.object(sys, "argv", [
                    "music-artwork.py", "--metadata-json", str(metadata),
                    "--state", str(self.state), "--media", str(self.media),
                    "--limit", "1",
                ]), \
                patch.object(artwork, "resolve_release", return_value=resolved) as lookup, \
                patch.object(artwork, "install_cover", side_effect=self.install):
            artwork.main()
        self.assertEqual(lookup.call_args.kwargs["release_id"], RELEASE_ID)
        self.assertEqual((folder / "cover.jpg").read_bytes(), JPEG)

    def test_standalone_artwork_invalid_release_id_is_not_resolved(self):
        video = "AAAAAAAAAAA"
        folder = self.media / "music/Album"
        folder.mkdir(parents=True)
        track = folder / f"Track [{video}].opus"
        track.write_bytes(b"audio")
        (self.state / "published.json").write_text(json.dumps({
            video: {"path": "/media/music/Album/" + track.name},
        }))
        metadata = self.state / "metadata.json"
        metadata.write_text(json.dumps(self.metadata(
            video, **{"MusicBrainz Release ID": "bad-id"})))
        with patch.object(sys, "argv", [
                    "music-artwork.py", "--metadata-json", str(metadata),
                    "--state", str(self.state), "--media", str(self.media),
                    "--limit", "1",
                ]), \
                patch.object(artwork, "resolve_release") as lookup, \
                patch.object(artwork, "install_cover") as install:
            artwork.main()
        lookup.assert_not_called()
        install.assert_not_called()
        self.assertFalse((folder / "cover.jpg").exists())
        cache = json.loads((self.state / "artwork.json").read_text())
        self.assertEqual(cache["Album"]["status"], "invalid_release_id")

    def test_busy_publish_lock_returns_without_network_or_writes(self):
        video = "AAAAAAAAAAA"
        with (self.state / "publish.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with patch.object(artwork, "resolve_release") as lookup:
                result = self.prepare(self.metadata(video), [video])
        lookup.assert_not_called()
        self.assertEqual(result["status"], "busy")
        self.assertFalse((self.media / "music/Album").exists())


if __name__ == "__main__":
    unittest.main()
