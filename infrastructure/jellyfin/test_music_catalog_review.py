import importlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from urllib.error import HTTPError
import xml.etree.ElementTree as ET

catalog = importlib.import_module("music-catalog-review")

JPEG = b"\xff\xd8\xff" + b"reviewed cover" * 200 + b"\xff\xd9"


class Headers(dict):
    def get_content_type(self):
        return self.get("Content-Type", "").split(";", 1)[0].strip().lower()


class Response:
    def __init__(self, data=b"", content_type="image/jpeg", content_length=None, status=200):
        self.data = data
        self.status = status
        self.headers = Headers({"Content-Type": content_type})
        if content_length is not None:
            self.headers["Content-Length"] = str(content_length)

    def read(self, limit=-1):
        return self.data[:limit] if limit >= 0 else self.data

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def public_resolver(host, port, type=None):
    return [(2, 1, 6, "", ("8.8.8.8", port))]


class Api:
    def __init__(self, albums, tracks, primary=b"old"):
        self.albums = albums
        self.tracks = tracks
        self.primary = primary
        self.requests = []
        self.items = {row["Id"]: dict(row) for row in tracks}

    def music(self, kind):
        return self.albums if kind == "MusicAlbum" else self.tracks

    def request(self, path, method="GET", body=None, **query):
        self.requests.append((path, method, query))
        if path.endswith("/Images/Primary"):
            if self.primary is None:
                raise HTTPError(path, 404, "Not Found", {}, None)
            return self.primary
        if path.endswith("/Refresh"):
            self.primary = JPEG
            return b""
        if method == "POST" and path.startswith("/Items/"):
            self.items[path.rsplit("/", 1)[-1]] = body
            return b""
        raise AssertionError(path)

    def get(self, path, **query):
        return self.items[path.rsplit("/", 1)[-1]]


class DescriptionApi(Api):
    def __init__(self, albums, tracks, overview="", refresh_value=None):
        super().__init__(albums, tracks)
        self.items["album1"] = {"Id": "album1", "Overview": overview}
        self.refresh_value = refresh_value

    def request(self, path, method="GET", **query):
        self.requests.append((path, method, query))
        if path == "/Items/album1/Refresh":
            if self.refresh_value is not None:
                self.items["album1"]["Overview"] = self.refresh_value
            return b""
        if path.endswith("/Images/Primary"):
            return self.primary
        raise AssertionError(path)


class CatalogReviewTests(unittest.TestCase):
    def setUp(self):
        working = tempfile.TemporaryDirectory()
        self.addCleanup(working.cleanup)
        self.work = Path(working.name)
        self.media = self.work / "media"
        self.state = self.work / "state"
        self.album = self.media / "music/Release"
        self.album.mkdir(parents=True)
        self.state.mkdir()
        self.track = self.album / "Track.flac"
        self.track.write_bytes(b"audio fixture")
        self.fallback = self.album / "folder.jpg"
        self.fallback.write_bytes(b"generated fallback")
        self.album_row = {
            "Id": "album1", "Name": "Release", "Path": "/media/music/Release",
            "ImageTags": {"Primary": "generated"}, "AlbumArtists": [{"Name": "Artist"}],
        }
        self.track_row = {
            "Id": "track1", "Name": "Song", "Album": "Release", "AlbumId": "album1",
            "Artists": ["Artist"], "Path": "/media/music/Release/Track.flac", "IndexNumber": 1,
        }
        self.write_generated(self.fallback.read_bytes())

    def write_generated(self, data):
        (self.state / "generated-artwork.json").write_text(json.dumps({
            "Release": {"file": "folder.jpg", "sha256": catalog.digest_bytes(data)},
        }))

    def candidate(self, image_url="https://coverartarchive.org/release-group/x/front-500"):
        return {
            "path": "/media/music/Release",
            "image_url": image_url,
            "source_url": "https://musicbrainz.org/release/example",
            "album": "Release",
            "artist": "Artist",
            "evidence": {"release": "example"},
        }

    def audit(self, tracks=None):
        api = Api([self.album_row], tracks or [self.track_row], primary=b"generated fallback")
        report = catalog.audit_library(api, self.state, self.media)
        folder = next(row for row in report["folders"] if row["path"] == "/media/music/Release")
        return api, report, folder

    def description_correction(self, expected="", value="<p> A <b>release</b> description.</p>"):
        return {
            "path": "/media/music/Release",
            "field": "description",
            "expected": expected,
            "value": value,
            "source_url": "https://musicbrainz.org/release/example",
            "evidence": {"release": "example", "source": "label"},
        }

    def load_description(self, expected="", value="<p> A <b>release</b> description.</p>"):
        path = self.work / "approved.json"
        path.write_text(json.dumps({"corrections": [
            self.description_correction(expected, value)
        ]}))
        return catalog.load_approved(path)["corrections"][0]

    def test_audit_reports_generated_fallback_and_metadata_holds(self):
        incomplete = dict(self.track_row, Id="track2", Name="", Path="/media/music/Release/Other.flac")
        (self.album / "Other.flac").write_bytes(b"other")
        (self.album / "back.png").write_bytes(b"foreign image")
        _, report, folder = self.audit([self.track_row, incomplete])
        self.assertEqual(report["summary"]["tracks"], 2)
        self.assertEqual(report["summary"]["generated_fallbacks"], 1)
        self.assertEqual(report["summary"]["tracks_missing_metadata"], 1)
        self.assertEqual(folder["status"], "generated_fallback")
        self.assertIn("back.png", folder["other_images"])
        self.assertTrue(any(issue["kind"] == "track_missing_title" for issue in report["issues"]))
        self.assertEqual(report["review_albums"], [])

    def test_audit_retains_cover_provenance_for_emptied_release_folder(self):
        self.track.unlink()
        report = catalog.audit_library(Api([], []), self.state, self.media)
        self.assertEqual(report["summary"]["inactive_generated_fallbacks"], 1)
        self.assertEqual(report["summary"]["issues"], 0)

    def test_cover_apply_backs_up_replaces_and_verifies_scoped_refresh(self):
        api, report, folder = self.audit()
        generated = catalog.load_generated(self.state)
        journal = catalog.load_journal(self.state)
        result = catalog.apply_cover(
            api, self.state, self.media, self.candidate(), folder, journal, generated,
            fetch=lambda url, decoder=None: JPEG, decoder=lambda data: None,
            sleep=lambda seconds: None, timeout=0, interval=0,
        )
        self.assertEqual(result["status"], "verified")
        self.assertEqual((self.album / "cover.jpg").read_bytes(), JPEG)
        self.assertFalse(self.fallback.exists())
        self.assertFalse(json.loads((self.state / "generated-artwork.json").read_text()))
        self.assertEqual(self.track.read_bytes(), b"audio fixture")
        entry = catalog.load_journal(self.state)["operations"][catalog.cover_key(self.candidate())]
        self.assertEqual(entry["status"], "verified")
        backup = Path(entry["backup"]["path"])
        self.assertEqual(backup.read_bytes(), b"generated fallback")
        self.assertEqual(entry["backup"]["sha256"], catalog.digest_bytes(b"generated fallback"))
        refreshes = [item for item in api.requests if item[0].endswith("/Refresh")]
        self.assertEqual([item[0] for item in refreshes], ["/Items/album1/Refresh"])

    def test_cover_apply_preserves_different_primary(self):
        api, _, folder = self.audit()
        api.primary = b"provider cover"
        result = catalog.apply_cover(
            api, self.state, self.media, self.candidate(), folder,
            catalog.load_journal(self.state), catalog.load_generated(self.state),
        )
        self.assertEqual(result["reason"], "primary_is_not_the_generated_fallback")
        self.assertEqual(self.fallback.read_bytes(), b"generated fallback")
        self.assertFalse((self.album / "cover.jpg").exists())

    def test_verified_cover_resume_does_not_fetch_or_refresh_again(self):
        api, _, folder = self.audit()
        generated = catalog.load_generated(self.state)
        journal = catalog.load_journal(self.state)
        first = catalog.apply_cover(
            api, self.state, self.media, self.candidate(), folder, journal, generated,
            fetch=lambda url, decoder=None: JPEG, decoder=lambda data: None,
            sleep=lambda seconds: None, timeout=0, interval=0,
        )
        self.assertEqual(first["status"], "verified")
        resumed_api = Api([self.album_row], [self.track_row], primary=JPEG)
        self.album_row["ImageTags"] = {}
        _, report, resumed_folder = self.audit()
        self.assertEqual(resumed_folder["status"], "local_cover")
        calls = []

        def forbidden_fetch(url, decoder=None):
            calls.append(url)
            raise AssertionError("verified cover should not be fetched again")

        result = catalog.apply_cover(
            resumed_api, self.state, self.media, self.candidate(), resumed_folder,
            catalog.load_journal(self.state), catalog.load_generated(self.state),
            fetch=forbidden_fetch, decoder=lambda data: None,
            sleep=lambda seconds: None, timeout=0, interval=0,
        )
        self.assertEqual(result["status"], "verified")
        self.assertEqual(calls, [])
        self.assertFalse(any(item[0].endswith("/Refresh") for item in resumed_api.requests))

    def test_changed_generated_fallback_is_held_without_writing(self):
        self.fallback.write_bytes(b"changed after provenance")
        api, _, folder = self.audit()
        self.assertEqual(folder["status"], "generated_provenance_mismatch")
        before = self.fallback.read_bytes()
        result = catalog.apply_cover(
            api, self.state, self.media, self.candidate(), folder,
            catalog.load_journal(self.state), catalog.load_generated(self.state),
            fetch=lambda url, decoder=None: JPEG, decoder=lambda data: None,
            sleep=lambda seconds: None, timeout=0, interval=0,
        )
        self.assertEqual(result["status"], "hold")
        self.assertEqual(result["reason"], "not_a_verified_generated_fallback")
        self.assertEqual(self.fallback.read_bytes(), before)
        self.assertFalse((self.album / "cover.jpg").exists())
        self.assertEqual(catalog.load_journal(self.state)["operations"], {})

    def test_image_policy_rejects_non_https_local_unknown_and_redirects(self):
        with self.assertRaises(catalog.CatalogError):
            catalog.validate_image_url("http://coverartarchive.org/x.jpg")
        with self.assertRaises(catalog.CatalogError):
            catalog.validate_image_url("https://localhost/x.jpg")
        with self.assertRaises(catalog.ImagePolicyError):
            catalog.validate_image_url("https://example.invalid/x.jpg")
        self.assertEqual(catalog.fetch_image(
            "https://coverartarchive.org/x.jpg", resolver=public_resolver,
            opener=lambda request, timeout: Response(JPEG),
            decoder=lambda data: None,
        ), JPEG)

        def redirect(request, timeout):
            raise HTTPError(request.full_url, 302, "Found",
                            {"Location": "https://example.invalid/x.jpg"}, None)

        with self.assertRaises(catalog.ImagePolicyError):
            catalog.fetch_image("https://coverartarchive.org/x.jpg", resolver=public_resolver,
                                opener=redirect, decoder=lambda data: None)

    def test_image_policy_rejects_bad_type_size_and_private_dns(self):
        with self.assertRaises(catalog.ImagePolicyError):
            catalog.fetch_image(
                "https://coverartarchive.org/x.jpg", resolver=public_resolver,
                opener=lambda request, timeout: Response(JPEG, content_type="image/png"),
                decoder=lambda data: None,
            )
        with self.assertRaises(catalog.ImagePolicyError):
            catalog.fetch_image(
                "https://coverartarchive.org/x.jpg", resolver=public_resolver,
                opener=lambda request, timeout: Response(JPEG, content_length=catalog.MAX_IMAGE_BYTES + 1),
                decoder=lambda data: None,
            )

        def private_resolver(host, port, type=None):
            return [(2, 1, 6, "", ("127.0.0.1", port))]

        with self.assertRaises(catalog.ImagePolicyError):
            catalog.fetch_image(
                "https://coverartarchive.org/x.jpg", resolver=private_resolver,
                opener=lambda request, timeout: Response(JPEG),
                decoder=lambda data: None,
            )

    def test_approved_schema_requires_exact_interoperable_fields(self):
        path = self.work / "approved.json"
        path.write_text(json.dumps({"candidates": [self.candidate()],
                                    "corrections": []}))
        self.assertEqual(catalog.load_approved(path)["candidates"][0]["path"],
                         "/media/music/Release")
        bad = self.candidate(image_url="http://coverartarchive.org/x.jpg")
        path.write_text(json.dumps({"candidates": [bad]}))
        with self.assertRaises(catalog.CatalogError):
            catalog.load_approved(path)
        path.write_text(json.dumps({"candidates": [self.candidate(), self.candidate()]}))
        self.assertEqual(len(catalog.load_approved(path)["candidates"]), 1)

    def test_correction_holds_when_source_tags_do_not_match_expected(self):
        api = Api([self.album_row], [self.track_row])
        correction = {
            "path": "/media/music/Release/Track.flac", "field": "title",
            "expected": "Song", "value": "Corrected",
            "source_url": "https://musicbrainz.org/recording/example",
            "evidence": "Exact release",
        }
        result = catalog.apply_correction(
            api, self.state, self.media, correction, {"id": "track1"},
            catalog.load_journal(self.state),
            tags=lambda container: {"title": "Different", "album": "Release", "artist": "Artist"},
            hasher=lambda container: b"same", rewriter=lambda *args: None,
            sleep=lambda seconds: None, timeout=0, interval=0,
        )
        self.assertEqual(result["status"], "hold")
        self.assertEqual(result["reason"], "source_tag_does_not_match_expected")
        self.assertEqual(self.track.read_bytes(), b"audio fixture")
        self.assertFalse((self.state / "catalog-review-backups").exists())

    def test_correction_verifies_audio_and_source_tags(self):
        api = Api([self.album_row], [self.track_row])
        correction = {
            "path": "/media/music/Release/Track.flac", "field": "title",
            "expected": "Song", "value": "Corrected",
            "source_url": "https://musicbrainz.org/recording/example",
            "evidence": "Exact release",
        }
        updated = {"title": "Corrected", "album": "Release", "artist": "Artist"}

        def tags(container):
            path = self.media / Path(container).relative_to("/media")
            if path.name == "track.flac" and path.parent.name.startswith(".catalog-review-"):
                return updated
            return {"title": "Song", "album": "Release", "artist": "Artist"}

        def rewriter(source, output, options):
            path = self.media / Path(output).relative_to("/media")
            path.write_bytes(b"rewritten audio")

        original_request = api.request

        def request(path, method="GET", **query):
            if path == "/Items/track1/Refresh":
                api.requests.append((path, method, query))
                api.items["track1"]["Name"] = "Corrected"
                return b""
            return original_request(path, method, **query)

        api.request = request
        result = catalog.apply_correction(
            api, self.state, self.media, correction, {"id": "track1"},
            catalog.load_journal(self.state), tags=tags,
            hasher=lambda container: b"same audio", rewriter=rewriter,
            sleep=lambda seconds: None, timeout=0, interval=0,
        )
        self.assertEqual(result["status"], "verified")
        self.assertEqual(self.track.read_bytes(), b"rewritten audio")
        entry = catalog.load_journal(self.state)["operations"][catalog.correction_key(correction)]
        self.assertEqual(entry["status"], "verified")
        self.assertEqual(Path(entry["backup"]["path"]).read_bytes(), b"audio fixture")
        self.assertTrue(any(item[0] == "/Items/track1/Refresh" for item in api.requests))

    def test_correction_resumes_after_interrupted_jellyfin_refresh(self):
        correction = {
            "path": "/media/music/Release/Track.flac", "field": "title",
            "expected": "Song", "value": "Corrected",
            "source_url": "https://musicbrainz.org/recording/example",
            "evidence": "Exact release",
        }
        key = catalog.correction_key(correction)
        self.track.write_bytes(b"original audio")
        backup = catalog.backup_file(self.state, key, self.track)
        self.track.write_bytes(b"rewritten audio")
        catalog.atomic_write_json(self.state / "catalog-review-journal.json", {"version": 1, "operations": {
            key: {
                "kind": "correction", "path": correction["path"], "field": "title",
                "expected": "Song", "value": "Corrected", "status": "refresh_pending",
                "before_sha256": backup["sha256"],
                "after_sha256": catalog.digest_bytes(b"rewritten audio"),
                "backup": backup, "attempts": 1,
            },
        }})
        api = Api([self.album_row], [self.track_row])
        api.items["track1"]["Name"] = "Corrected"

        def request(path, method="GET", **query):
            api.requests.append((path, method, query))
            return b""

        api.request = request
        result = catalog.apply_correction(
            api, self.state, self.media, correction, {"id": "track1"},
            catalog.load_journal(self.state),
            tags=lambda container: {"title": "Corrected", "album": "Release", "artist": "Artist"},
            hasher=lambda container: b"same", rewriter=lambda *args: None,
            sleep=lambda seconds: None, timeout=0, interval=0,
        )
        self.assertEqual(result["status"], "verified")
        self.assertEqual(self.track.read_bytes(), b"rewritten audio")
        self.assertEqual(Path(backup["path"]).read_bytes(), b"original audio")

    def test_album_scope_correction_is_held_for_explicit_track_paths(self):
        correction = {
            "path": "/media/music/Release", "field": "album",
            "expected": "Release", "value": "Correct Release",
            "source_url": "https://musicbrainz.org/release/example",
            "evidence": "Exact release",
        }
        path = self.work / "approved.json"
        path.write_text(json.dumps({"corrections": [correction]}))
        loaded = catalog.load_approved(path)["corrections"][0]
        self.assertEqual(loaded["scope"], "album")
        api = Api([self.album_row], [self.track_row])
        result = catalog.apply_correction(
            api, self.state, self.media, loaded, {"id": "track1"},
            catalog.load_journal(self.state), tags=lambda container: {},
            hasher=lambda container: b"same", rewriter=lambda *args: None,
            sleep=lambda seconds: None, timeout=0, interval=0,
        )
        self.assertEqual(result["status"], "hold")
        self.assertEqual(result["reason"], "album_scope_requires_track_corrections")
        self.assertEqual(self.track.read_bytes(), b"audio fixture")

    def test_unpersistable_correction_is_loaded_and_held(self):
        correction = {
            "path": "/media/music/Release/Track.flac", "field": "description",
            "expected": "Old description", "value": "New description",
            "source_url": "https://musicbrainz.org/release/example",
            "evidence": "Release notes",
        }
        path = self.work / "approved.json"
        path.write_text(json.dumps({"corrections": [correction]}))
        self.assertEqual(catalog.load_approved(path)["corrections"][0]["field"], "description")
        api = Api([self.album_row], [self.track_row])
        result = catalog.apply_correction(
            api, self.state, self.media, correction, {"id": "track1"},
            catalog.load_journal(self.state), tags=lambda container: {},
            hasher=lambda container: b"same", rewriter=lambda *args: None,
            sleep=lambda seconds: None, timeout=0, interval=0,
        )
        self.assertEqual(result["status"], "hold")
        self.assertEqual(result["reason"], "field_not_persistable")
        self.assertEqual(self.track.read_bytes(), b"audio fixture")

    def position_correction(self, field="track", expected="3", value=4):
        return {
            "path": "/media/music/Release/Track.flac",
            "field": field,
            "expected": expected,
            "value": value,
            "source_url": "https://musicbrainz.org/release/example",
            "evidence": {"release": "example"},
        }

    def test_artist_refresh_uses_narrow_full_item_update(self):
        api = Api([self.album_row], [self.track_row])
        api.items["track1"] = {
            "Id": "track1", "Name": "Song", "Album": "Release",
            "IndexNumber": 7, "ParentIndexNumber": 2,
            "Artists": ["Old Artist"], "ArtistItems": [{"Name": "Old Artist"}],
            "AlbumArtists": [{"Name": "Album Artist"}],
            "People": [{"Name": "Old Artist", "Type": "Artist"},
                       {"Name": "Composer", "Type": "Composer"}],
            "ProviderIds": {"MusicBrainzTrackId": "track-id"},
            "ImageTags": {"Primary": "cover-tag"}, "LockedFields": [],
            "Path": "/media/music/Release/Track.flac",
        }
        source_tags = {"artist": "Old Artist", "title": "Song", "album": "Release"}
        updated_tags = dict(source_tags, artist="New Artist")
        nfo = self.album / "album.nfo"
        nfo.write_bytes(b"<album><review>existing</review></album>")
        (self.album / "cover.jpg").write_bytes(b"cover fixture")
        posted = []

        def tags(container):
            path = self.media / Path(container).relative_to("/media")
            return updated_tags if path.parent.name.startswith(".catalog-review-") else source_tags

        def rewriter(source, output, options):
            (self.media / Path(output).relative_to("/media")).write_bytes(b"artist audio")

        def request(path, method="GET", body=None, **query):
            api.requests.append((path, method, query))
            if method == "POST" and path == "/Items/track1":
                posted.append(body)
                api.items["track1"] = body
            return b""

        api.request = request
        correction = {
            "path": "/media/music/Release/Track.flac", "field": "artist",
            "expected": "Old Artist", "value": "New Artist",
            "source_url": "https://musicbrainz.org/release/example",
            "evidence": {"release": "example"},
        }
        result = catalog.apply_correction(
            api, self.state, self.media, correction, {"id": "track1"},
            catalog.load_journal(self.state), tags=tags,
            hasher=lambda container: b"same", rewriter=rewriter,
            sleep=lambda seconds: None, timeout=0, interval=0,
        )
        self.assertEqual(result["status"], "verified")
        self.assertEqual(len(posted), 1)
        body = posted[0]
        self.assertEqual(body["Artists"], ["New Artist"])
        self.assertEqual(body["ArtistItems"], [{"Name": "New Artist"}])
        self.assertEqual(body["Name"], "Song")
        self.assertEqual(body["Album"], "Release")
        self.assertEqual(body["IndexNumber"], 7)
        self.assertEqual(body["ParentIndexNumber"], 2)
        self.assertEqual(body["AlbumArtists"], [{"Name": "Album Artist"}])
        self.assertEqual(body["ProviderIds"], {"MusicBrainzTrackId": "track-id"})
        self.assertEqual(body["ImageTags"], {"Primary": "cover-tag"})
        self.assertIn({"Name": "Composer", "Type": "Composer"}, body["People"])
        self.assertNotIn({"Name": "Old Artist", "Type": "Artist"}, body["People"])
        self.assertEqual(body["Id"], "track1")
        self.assertEqual(body["Path"], "/media/music/Release/Track.flac")
        self.assertEqual(nfo.read_bytes(), b"<album><review>existing</review></album>")
        self.assertEqual((self.album / "cover.jpg").read_bytes(), b"cover fixture")
        self.assertFalse(any(item[0].endswith("/Images/Primary") for item in api.requests))
        self.assertFalse(any(item[0].endswith("/Refresh") for item in api.requests))

    def test_position_correction_preserves_total_and_verifies(self):
        self.track_row["IndexNumber"] = 3
        api = Api([self.album_row], [self.track_row])
        source_tags = {"track": "3/12", "title": "Song", "album": "Release", "artist": "Artist"}
        updated_tags = dict(source_tags, track="4/12")
        captured = []

        def tags(container):
            path = self.media / Path(container).relative_to("/media")
            return updated_tags if path.parent.name.startswith(".catalog-review-") else source_tags

        def rewriter(source, output, options):
            captured.append(options)
            (self.media / Path(output).relative_to("/media")).write_bytes(b"rewritten audio")

        original_request = api.request

        def request(path, method="GET", **query):
            if path == "/Items/track1/Refresh":
                api.requests.append((path, method, query))
                api.items["track1"]["IndexNumber"] = 4
                return b""
            return original_request(path, method, **query)

        api.request = request
        correction = self.position_correction()
        result = catalog.apply_correction(
            api, self.state, self.media, correction, {"id": "track1"},
            catalog.load_journal(self.state), tags=tags,
            hasher=lambda container: b"same audio", rewriter=rewriter,
            sleep=lambda seconds: None, timeout=0, interval=0,
        )
        self.assertEqual(result["status"], "verified")
        self.assertIn("track=4/12", captured[0])
        self.assertEqual(self.track.read_bytes(), b"rewritten audio")
        entry = catalog.load_journal(self.state)["operations"][catalog.correction_key(correction)]
        self.assertEqual(entry["status"], "verified")
        self.assertEqual(entry["position_total"], 12)
        self.assertEqual(Path(entry["backup"]["path"]).read_bytes(), b"audio fixture")

    def test_disc_backfill_accepts_empty_expected_and_keeps_audio(self):
        self.track_row["ParentIndexNumber"] = None
        api = Api([self.album_row], [self.track_row])
        source_tags = {"disc": "", "title": "Song", "album": "Release", "artist": "Artist"}
        updated_tags = dict(source_tags, disc="2")

        def tags(container):
            path = self.media / Path(container).relative_to("/media")
            return updated_tags if path.parent.name.startswith(".catalog-review-") else source_tags

        def request(path, method="GET", body=None, **query):
            api.requests.append((path, method, query))
            if method == "POST" and path == "/Items/track1":
                api.items["track1"] = body
            return b""

        api.request = request
        correction = self.position_correction(field="disc", expected="", value=2)
        result = catalog.apply_correction(
            api, self.state, self.media, correction, {"id": "track1"},
            catalog.load_journal(self.state), tags=tags,
            hasher=lambda container: b"same", rewriter=lambda source, output, options: (
                self.media / Path(output).relative_to("/media")).write_bytes(b"disc audio"),
            sleep=lambda seconds: None, timeout=0, interval=0,
        )
        self.assertEqual(result["status"], "verified")
        self.assertEqual(self.track.read_bytes(), b"disc audio")
        entry = catalog.load_journal(self.state)["operations"][catalog.correction_key(correction)]
        self.assertEqual(entry["position_total"], None)
        self.assertEqual(api.items["track1"]["ParentIndexNumber"], 2)

    def test_position_jellyfin_mismatch_holds_and_verified_resume_skips_rewrite(self):
        self.track_row["IndexNumber"] = 3
        api = Api([self.album_row], [self.track_row])
        source_tags = {"track": "3/12", "title": "Song", "album": "Release", "artist": "Artist"}

        def tags(container):
            path = self.media / Path(container).relative_to("/media")
            if path == self.track:
                return source_tags
            return dict(source_tags, track="4/12")

        def mismatch_request(path, method="GET", **query):
            api.requests.append((path, method, query))
            return b""

        api.request = mismatch_request
        correction = self.position_correction(expected="3", value=4)
        self.track_row["IndexNumber"] = 5
        api.items["track1"]["IndexNumber"] = 5
        result = catalog.apply_correction(
            api, self.state, self.media, correction, {"id": "track1"},
            catalog.load_journal(self.state), tags=tags,
            hasher=lambda container: b"same", rewriter=lambda *args: self.fail("must not rewrite"),
            sleep=lambda seconds: None, timeout=0, interval=0,
        )
        self.assertEqual(result["reason"], "jellyfin_value_does_not_match_expected")
        self.assertEqual(self.track.read_bytes(), b"audio fixture")

        self.track_row["IndexNumber"] = 3
        api.items["track1"]["IndexNumber"] = 3
        writes = []

        def rewriter(source, output, options):
            writes.append(options)
            (self.media / Path(output).relative_to("/media")).write_bytes(b"rewritten audio")

        def request(path, method="GET", body=None, **query):
            api.requests.append((path, method, query))
            if method == "POST" and path == "/Items/track1":
                api.items["track1"] = body
            return b""

        api.request = request
        first = catalog.apply_correction(
            api, self.state, self.media, correction, {"id": "track1"},
            catalog.load_journal(self.state), tags=tags,
            hasher=lambda container: b"same", rewriter=rewriter,
            sleep=lambda seconds: None, timeout=0, interval=0,
        )
        self.assertEqual(first["status"], "verified")
        source_tags["track"] = "4/12"
        second = catalog.apply_correction(
            api, self.state, self.media, correction, {"id": "track1"},
            catalog.load_journal(self.state), tags=tags,
            hasher=lambda container: b"same", rewriter=rewriter,
            sleep=lambda seconds: None, timeout=0, interval=0,
        )
        self.assertEqual(second["status"], "verified")
        self.assertEqual(len(writes), 1)

    def test_position_mismatches_and_bounds_hold_before_rewrite(self):
        self.track_row["IndexNumber"] = 3
        api = Api([self.album_row], [self.track_row])
        source_tags = {"track": "3/12", "title": "Song", "album": "Release", "artist": "Artist"}
        calls = []

        def rewriter(*args):
            calls.append(args)

        for expected, value, reason in (
            ("3/13", 4, "source_tag_does_not_match_expected"),
            ("3", 13, "target_exceeds_source_total"),
        ):
            result = catalog.apply_correction(
                api, self.state, self.media,
                self.position_correction(expected=expected, value=value),
                {"id": "track1"}, catalog.load_journal(self.state),
                tags=lambda container: source_tags,
                hasher=lambda container: b"same", rewriter=rewriter,
                sleep=lambda seconds: None, timeout=0, interval=0,
            )
            self.assertEqual(result["reason"], reason)
            self.assertEqual(self.track.read_bytes(), b"audio fixture")
            self.assertEqual(api.requests, [])
        self.assertEqual(calls, [])

    def test_position_schema_validation_and_review(self):
        corrections = [
            self.position_correction(expected="", value="4"),
            self.position_correction(field="disc", expected="2/3", value=3),
        ]
        path = self.work / "approved.json"
        path.write_text(json.dumps({"corrections": corrections}))
        loaded = catalog.load_approved(path)["corrections"]
        self.assertEqual(loaded[0]["expected"], "")
        self.assertEqual(loaded[0]["value"], "4")
        self.assertEqual(loaded[1]["expected"], "2/3")
        for bad in (
            self.position_correction(expected="3", value=3),
            self.position_correction(expected="3", value=0),
            self.position_correction(expected="3", value=1000),
            self.position_correction(field="disc", expected="", value=100),
            self.position_correction(expected="3/x", value=4),
        ):
            path.write_text(json.dumps({"corrections": [bad]}))
            with self.assertRaises(catalog.CatalogError):
                catalog.load_approved(path)

        self.track_row["IndexNumber"] = 3
        _, report, _ = self.audit()
        path.write_text(json.dumps({"corrections": [self.position_correction()]}))
        correction = catalog.load_approved(path)["corrections"][0]
        review = catalog.review_approved({"candidates": [], "corrections": [correction]}, report)
        self.assertEqual(review["corrections"][0]["status"], "ready")
        self.track_row["IndexNumber"] = 4
        _, report, _ = self.audit()
        review = catalog.review_approved({"candidates": [], "corrections": [correction]}, report)
        self.assertEqual(review["corrections"][0]["status"], "hold")

    def test_album_description_normalizes_and_creates_verified_album_nfo(self):
        self.album_row["Overview"] = ""
        _, _, folder = self.audit()
        correction = self.load_description()
        self.assertEqual(correction["scope"], "album")
        self.assertEqual(correction["expected"], "")
        self.assertEqual(correction["value"], "A release description.")
        api = DescriptionApi([self.album_row], [self.track_row],
                             overview="", refresh_value=correction["value"])
        result = catalog.apply_album_description(
            api, self.state, self.media, correction, folder,
            catalog.load_journal(self.state), sleep=lambda seconds: None,
            timeout=0, interval=0,
        )
        self.assertEqual(result["status"], "verified")
        root = ET.fromstring((self.album / "album.nfo").read_bytes())
        self.assertEqual(root.tag, "album")
        self.assertEqual(root.findtext("review"), "A release description.")
        self.assertEqual(self.track.read_bytes(), b"audio fixture")
        self.assertFalse((self.state / "catalog-review-backups").exists())
        entry = catalog.load_journal(self.state)["operations"][catalog.correction_key(correction)]
        self.assertEqual(entry["status"], "verified")
        self.assertEqual(entry["nfo_sha256"], catalog.digest_file(self.album / "album.nfo"))
        self.assertEqual(entry["jellyfin_overview"], "A release description.")
        self.assertEqual([item[0] for item in api.requests], ["/Items/album1/Refresh"])
        self.assertEqual(api.requests[0][2]["metadataRefreshMode"], "FullRefresh")

    def test_album_description_routes_through_apply_approved(self):
        self.album_row["Overview"] = ""
        _, report, _ = self.audit()
        correction = self.load_description()
        api = DescriptionApi([self.album_row], [self.track_row],
                             overview="", refresh_value=correction["value"])
        results = catalog.apply_approved(
            api, self.state, self.media,
            {"candidates": [], "corrections": [correction]}, report,
            sleep=lambda seconds: None, timeout=0, interval=0,
        )
        self.assertEqual(results["corrections"][0]["status"], "verified")
        self.assertEqual(results["corrections"][0]["field"], "description")
        self.assertEqual((self.album / "album.nfo").read_text().count("<review>"), 1)

    def test_album_description_preserves_existing_nfo_and_backs_up(self):
        original = (
            b'<?xml version="1.0" encoding="utf-8" standalone="yes"?>\n'
            b"<album>\n  <title>Release</title>\n  <!-- keep this -->\n"
            b"  <plot>Old</plot>\n  <review>Old</review>\n"
            b"  <outline>Old outline</outline>\n  <artist>Artist</artist>\n</album>\n"
        )
        (self.album / "album.nfo").write_bytes(original)
        self.album_row["Overview"] = "Old"
        _, _, folder = self.audit()
        correction = self.load_description(
            expected="Old", value="<p>New <b>description</b> &amp; notes</p>")
        api = DescriptionApi([self.album_row], [self.track_row],
                             overview="Old", refresh_value=correction["value"])
        result = catalog.apply_album_description(
            api, self.state, self.media, correction, folder,
            catalog.load_journal(self.state), sleep=lambda seconds: None,
            timeout=0, interval=0,
        )
        self.assertEqual(result["status"], "verified")
        data = (self.album / "album.nfo").read_bytes()
        self.assertIn(b"<!-- keep this -->", data)
        root = ET.fromstring(data)
        self.assertEqual(root.findtext("title"), "Release")
        self.assertEqual(root.findtext("artist"), "Artist")
        self.assertEqual(root.findtext("plot"), "New description & notes")
        self.assertEqual(root.findtext("review"), "New description & notes")
        self.assertEqual(root.findtext("outline"), "New description & notes")
        entry = catalog.load_journal(self.state)["operations"][catalog.correction_key(correction)]
        backup = Path(entry["backup"]["path"])
        self.assertEqual(backup.read_bytes(), original)
        self.assertEqual(entry["backup"]["sha256"], catalog.digest_bytes(original))
        self.assertEqual(api.requests[0][2]["metadataRefreshMode"], "Default")

    def test_album_description_precondition_and_nfo_errors_hold_without_writing(self):
        self.album_row["Overview"] = "Different"
        _, _, folder = self.audit()
        correction = self.load_description()
        api = DescriptionApi([self.album_row], [self.track_row], overview="Different")
        result = catalog.apply_album_description(
            api, self.state, self.media, correction, folder,
            catalog.load_journal(self.state), sleep=lambda seconds: None,
            timeout=0, interval=0,
        )
        self.assertEqual(result["reason"], "jellyfin_description_does_not_match_expected")
        self.assertFalse((self.album / "album.nfo").exists())
        self.assertEqual(catalog.load_journal(self.state)["operations"], {})

        self.album_row["Overview"] = ""
        (self.album / "album.nfo").write_text("<album><review>Other</review></album>")
        _, _, folder = self.audit()
        api = DescriptionApi([self.album_row], [self.track_row], overview="")
        result = catalog.apply_album_description(
            api, self.state, self.media, correction, folder,
            catalog.load_journal(self.state), sleep=lambda seconds: None,
            timeout=0, interval=0,
        )
        self.assertEqual(result["reason"], "nfo_description_does_not_match_expected")
        self.assertEqual((self.album / "album.nfo").read_text(),
                         "<album><review>Other</review></album>")

    def test_album_description_review_reports_ready_and_precondition_evidence(self):
        self.album_row["Overview"] = ""
        _, report, _ = self.audit()
        correction = self.load_description()
        review = catalog.review_approved({"candidates": [], "corrections": [correction]}, report)
        self.assertEqual(review["corrections"][0]["status"], "ready")
        self.album_row["Overview"] = "Different"
        _, report, _ = self.audit()
        review = catalog.review_approved({"candidates": [], "corrections": [correction]}, report)
        self.assertEqual(review["corrections"][0]["status"], "hold")
        self.assertEqual(review["corrections"][0]["reason"],
                         "jellyfin_description_does_not_match_expected")
        self.assertEqual(review["corrections"][0]["jellyfin_overview"], "Different")

    def test_album_description_locked_or_malformed_nfo_holds(self):
        self.album_row["Overview"] = ""
        (self.album / "album.nfo").write_text(
            "<album><lockdata>true</lockdata><review></review></album>")
        _, _, folder = self.audit()
        correction = self.load_description()
        api = DescriptionApi([self.album_row], [self.track_row], overview="")
        result = catalog.apply_album_description(
            api, self.state, self.media, correction, folder,
            catalog.load_journal(self.state), sleep=lambda seconds: None,
            timeout=0, interval=0,
        )
        self.assertEqual(result["reason"], "nfo_overview_locked")
        self.assertIn(b"<lockdata>true</lockdata>", (self.album / "album.nfo").read_bytes())

        (self.album / "album.nfo").write_text("<album><review>broken")
        _, _, folder = self.audit()
        result = catalog.apply_album_description(
            api, self.state, self.media, correction, folder,
            catalog.load_journal(self.state), sleep=lambda seconds: None,
            timeout=0, interval=0,
        )
        self.assertTrue(result["reason"].startswith("nfo_unusable:"))
        self.assertEqual((self.album / "album.nfo").read_text(), "<album><review>broken")

    def test_album_description_resumes_after_interrupted_refresh(self):
        self.album_row["Overview"] = ""
        _, _, folder = self.audit()
        correction = self.load_description()
        api = DescriptionApi([self.album_row], [self.track_row], overview="")
        first = catalog.apply_album_description(
            api, self.state, self.media, correction, folder,
            catalog.load_journal(self.state), sleep=lambda seconds: None,
            timeout=0, interval=0,
        )
        self.assertEqual(first["status"], "refresh_pending")
        nfo_before = (self.album / "album.nfo").read_bytes()
        resumed = DescriptionApi([self.album_row], [self.track_row],
                                 overview=correction["value"])
        second = catalog.apply_album_description(
            resumed, self.state, self.media, correction, folder,
            catalog.load_journal(self.state), sleep=lambda seconds: None,
            timeout=0, interval=0,
        )
        self.assertEqual(second["status"], "verified")
        self.assertEqual((self.album / "album.nfo").read_bytes(), nfo_before)
        self.assertEqual(resumed.requests, [])

    def test_apply_without_approved_fails_before_connecting(self):
        result = subprocess.run(
            [sys.executable, str(Path(__file__).with_name("music-catalog-review.py")), "--apply"],
            capture_output=True, text=True,
        )
        self.assertEqual(result.returncode, 2)
        self.assertIn("--approved", result.stderr)


if __name__ == "__main__":
    unittest.main()
