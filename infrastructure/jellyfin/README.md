# Jellyfin

Portainer stack **94** `jellyfin`, running as a container on the `l3b` Docker
network on the single Debian host. The image is the official
`jellyfin/jellyfin:12.4` pinned by digest in [compose.yaml](compose.yaml).

There is no host port: Jellyfin listens on `8096` inside `l3b` and Caddy
reverse-proxies `https://media.l3b.cc.cd` to it.

**Public since 2026-11-18 (owner request).** The Cloudflare record is an exact
DNS-only `A` to the WAN address `150.129.31.154`; Caddy serves the hostname through
`import public media.l3b.cc.cd jellyfin:8096 media`, outside the private source gate.
Internal DNS still resolves it to Caddy (`10.1.1.10`). Jellyfin's own login is the only
access control, with Pocket ID OIDC as an option. Unauthenticated endpoints such as
`/health` and `/System/Info/Public` (server name and version) are reachable by anyone.
Before 2026-11-18 it was LAN/WireGuard-only. To make it private again, restore the
`@media` handler inside the private gate, point the Cloudflare record back to `10.1.1.10`,
and move `media` back to the private lists in `public-dns.py` and `verify-dns-policy.py`.
The Caddyfile backup was deleted on 2026-11-18 after verification; revert by hand using the steps above.

## Runtime

| Item | Value |
| --- | --- |
| Image | `jellyfin/jellyfin:12.4` |
| User | `1000:1000`, plus render GID `991` |
| Device | `/dev/dri/renderD128` (Intel iGPU, VAAPI transcoding) |
| Published port | none — `expose: 8096` only |
| Health | `curl -fsS http://127.0.0.1:8096/health` every 30 s |
| Updates | Watchtower, daily at 04:00 IST |

## Mounts

| Container | Host | Size | Purpose |
| --- | --- | --- | --- |
| `/config` | `/data/apps/jellyfin/config` | 158 MB | database, metadata, images, plugins, `sso.json` |
| `/cache` | `/data/apps/jellyfin/cache` | 762 MB | transcode scratch and image cache |
| `/media` | `/data/apps/smb` | 70 GB | `movies/`, `shows/`, `downloads/` |

All three host paths are on the internal 1.92 TB SATA SSD (`/data`, XFS). The
USB backup disk at `/BACKUP` is never mounted into Jellyfin.

The media bind is read-write so an administrator can delete media from the UI.
The share is the same tree served by Samba; see
[../smb/README.md](../smb/README.md) for the folder policy and permissions.

## Libraries

| Library | Path | Notes |
| --- | --- | --- |
| Movies | `/media/movies` | |
| TV Shows | `/media/shows` | |
| Music | `/media/music` | One folder per album |

The **Music** library was removed on 4 November 2026 together with its
`/media/music` folder, then recreated on 6 December 2026 for the requested
*Dhurandhar* music import. The uploader's “Ultimate Edition” label was replaced
with the two soundtrack names. The 28 WAVs are organized under
`/media/music/Dhurandhar` and `/media/music/Dhurandhar The Revenge`, with song
title, album, and track-number tags. The three additional sequel tracks follow
the 14-track release sequence. All audio samples were verified unchanged.
`downloads/` is not a library.

### Monthly music import

Use one command for a preview. Repeat `--takeout` for split Takeout archives
and `--spotify` for multiple exports. Takeout accepts ZIP or TAR/TGZ. Spotify
accepts [Exportify](https://exportify.app/) CSVs or the Export All ZIP, and
Spotify account-data `Playlist*.json` files or their ZIP. Listening-history
exports cannot supply ordered playlists.

```sh
python3 infrastructure/jellyfin/music-monthly.py \
  --takeout /path/to/takeout.zip --spotify /path/to/spotify-playlists.zip
```

The private `/data/apps/music/monthly-report.json` shows ready tracks, missing
sources, title/artist candidates, each playlist's unresolved positions and
YouTube's pause status. Apply with the same arguments plus `--apply`. Before
publication, the importer checks title, artist and release, keeps suitable
existing covers, and attempts up to eight exact-release cover lookups. It
prepares clearly marked custom art for identified releases without a verified
official cover. Tracks that fail the checks stay in staging, with a reason in
the report. The importer waits for Jellyfin indexing and verifies playlist
order and repeated entries.

`--official-limit 0` skips catalog cover lookups and can still generate fallback
art. `--skip-artwork` leaves artwork alone and only publishes tracks that
already pass the cover gate. Re-run with the same exports to continue; artwork
lookup outcomes are cached privately in `/data/apps/music/release-artwork.json`.

- Add `--download` to acquire the next batch of up to 25 eligible YouTube
  items. `--jobs` limits acquisition to one or two workers; `--local-jobs`
  limits concurrent audio verification to four. Streams are copied and
  checked by compressed audio hash. Equal audio hashes with the same
  release/title/artist can reuse a published path even when video IDs differ.
  The pipeline does not merge different edits or infer lossless quality.
- The Spotify export is metadata. A unique local ISRC match also requires
  matching title, credit, release and duration; the lossless copy is preferred
  if available. Other candidates require an approved mapping. Optional
  `--research-limit 5` collects up to five sequential, paced online candidate
  searches, without downloading or automatically accepting a match. Search
  and acquisition share a persistent YouTube pause.
- Use `--matches /path/to/approved.json` to point a source ID at a known
  Jellyfin music path or an approved exact YouTube upload. Use the source ID
  in the monthly report. A local path is the container path under `/media/music/`.

```json
{
  "spotify:track:AAAAAAAAAAAAAAAAAAAAAA": {"video": "AAAAAAAAAAA"},
  "youtube:BBBBBBBBBBB": {"path": "/media/music/Album/Song.flac"}
}
```

- Use `--reviewed-metadata /path/to/private/reviewed.json` for authoritative
  metadata on staged tracks. It is separate from `--matches`, and does not
  rename or retag already-published tracks. Key the file by raw video ID:

```json
{
  "AAAAAAAAAAA": {
    "source": "https://artist.example/releases/verified-release",
    "metadata": {
      "Song Title": "Track",
      "Album Title": "Release",
      "Artist Name 1": "Artist"
    }
  }
}
```

  If known, add `MusicBrainz Release ID` with the exact release UUID.

- If YouTube is paused, local publication and playlist work can still run.
  After the cooldown, use `--apply --download --resume --jobs 1 --limit 1`
  for a single probe. A supplied `Retry-After` is honored; a failed probe keeps
  the pause. No automatic resume or scheduling is enabled.
- Videos reported unavailable by yt-dlp are held for review rather than used
  again for every resume probe. Pass `--retry-unavailable` to recheck them,
  for example after a release or accessibility change.
- To route only the music source traffic through a trusted SSH node, add
  `--ssh-proxy uploader@host` or use an SSH config alias (for example
  `--ssh-proxy music-egress`). This works with both `music-monthly.py` and
  `music-sync.py`. Use the normal SSH known-hosts store or pass a separately
  verified file with `--ssh-known-hosts /path/to/known_hosts`. The node must
  allow TCP forwarding and have outbound access. SSH binds the SOCKS listener
  only to loopback; the pipeline starts it for downloads or online candidate
  lookup and closes it when that phase exits. Jellyfin, artwork sources, and
  other applications keep their normal routes. A failed tunnel does not fall
  back to direct downloads, and changing the SSH node does not clear the
  YouTube pause.
- Playlists are private, named `Title · YouTube` or `Title · Spotify`. The
  workflow tracks only playlists it creates. Imports leave a playlist alone
  when entries are unresolved unless `--allow-partial` is supplied, and
  refuse to overwrite externally edited playlists. An incomplete run never
  deletes music. Unknown YouTube playlists stay out until explicitly named
  with `--music-playlist "Name"`. Re-run with the same exports to retry pending
  work.

Verification: `python3 -m unittest discover -s infrastructure/jellyfin -p
'test_music_pipeline.py'` tests export order, unavailable rows, matching,
publication failures, deduplication, fallback artwork, pause recovery, and the
alternate-upload fallback's scoring, keyword rejection, duration checks, staging,
manifest, and pause propagation.
A disposable live Jellyfin run also checked one playlist from each format
through create, reorder, and an unchanged rerun, including repeated tracks.
The SSH proxy was checked against `a.ss.dev` with an HTTPS request to
`example.com` and its loopback listener was confirmed closed afterward. No
YouTube request was made through the tunnel in that check.

The 6 December 2026 single-track probe staged no audio and left the original
pause marker in place. It did not establish a fresh rate limit or provide a
`Retry-After` value. No bulk acquisition was started.
Two subsequent single-worker probes through `a.ss.dev` returned
`Video unavailable. This video is not available` for different IDs. Neither
staged audio; the original marker stayed in place. Those two IDs are held
for review, leaving 1,700 other queued IDs and 890 staged files.
An AWS metadata-only control using an already imported video clarified the
failure: YouTube's public oEmbed endpoint returned HTTP 200, but yt-dlp's
player request returned `Sign in to confirm you’re not a bot`. This confirms
an access challenge for the downloader on that route, not removal of the two
previously tested videos. No queue state or audio files were changed.

A later single-track probe through `a.ss.dev` succeeded once yt-dlp was given
the exported cookie file and an explicit JavaScript runtime. With
`--cookies /data/apps/music/secrets/youtube-cookies.txt --js-runtimes node`,
yt-dlp downloaded the original WebM/Opus stream (48 kHz stereo, 130.041 s) for
the authorized test track. The earlier `The page needs to be reloaded` response
came from yt-dlp reporting `node (unavailable)` and failing the YouTube JS
challenge; the cookie export itself was valid. Both `music-sync.py` and
`music-monthly.py` now accept `--cookies PATH` and `--js-runtimes RUNTIME`
(default `node`; an empty value omits the flag). The cookie file is passed by
path only and is never read, logged, or written to manifests. Keep it mode
`0600`. The source pause remains in place until a batch is explicitly
authorized.

An artist-download pilot subsequently imported TheFatRat's *Rise Up*,
*The Calling*, and *MAYDAY* from the artist's official site. The tagged
16-bit/44.1 kHz stereo WAVs retain identical PCM samples to the private
originals in `/data/apps/music/label-downloads`. Jellyfin served all three
files and their verified release covers. Their exact playlist video IDs
resolve to those local WAVs in `published.json`, so the source queue can skip
them. The first four NCS attempts returned HTTP 403 before any audio was saved.

The NCS response body later clarified the failure: `Enable cookies to
download or sign in.` An anonymous session opened on the official release
page can use that page's **Free download** link with the same temporary
cookie jar. This did not require a login. The audio endpoint can return
HTTP 206 for the entire file; verify the response covers every byte
before accepting it, then verify the decoded duration against the exact
release. Keep the original MP3, stream-copy only for tags, check compressed
packet hashes, and verify the served audio and release cover in Jellyfin.
Keep label URL and file checksum with the private source manifest.
This flow subsequently imported 14 exact NCS releases. All are mapped to
their playlist IDs, retain their original MP3 streams, and have verified
release covers in Jellyfin. The library had 935 tracks after verification.
The YouTube queue stayed paused.

### Individual intake and publication commands

`music-sync.py` reads the YouTube Music CSVs directly from a Google Takeout
archive. It preserves playlist order in a private JSON inventory, compares
known titles with the local Music share, and queues unique video IDs. Unknown
or mixed playlists stay in the inventory; use `--music-playlist NAME` to
include a confirmed music playlist. Album/title matches are candidates for
inspection, not proof of identical masters.

```sh
python3 infrastructure/jellyfin/music-sync.py /path/to/takeout.tgz
python3 infrastructure/jellyfin/music-sync.py /path/to/takeout.tgz --download --limit 4
```

The download mode uses the checksum-verified upstream `yt-dlp` executable in
`~/.local/bin` and the host's Node runtime. It allows up to two workers,
preserves the original audio format, and stages output under
`/data/apps/music/audio` rather than writing unverified titles into Jellyfin.
It skips video IDs already staged. A rate limit, bot challenge, or access denial
pauses the queue across runs; use `--resume` only after the restriction clears.
The [upstream extractor notes](https://github.com/yt-dlp/yt-dlp/wiki/Extractors#common-youtube-errors)
describe pacing requests, but do not specify when a block expires. Honor a
`Retry-After` value if one is supplied. Otherwise, allow a cooldown and use
`--resume --download --jobs 1 --limit 1` for a single probe before another batch.
Nothing is purchased. Spotify ingest and ordered Jellyfin playlist sync are
not implemented by this intake command.

### Fallback search for unavailable YouTube Music uploads

YouTube Music `- Topic` art tracks can return `video_unavailable` even when the
cookie file and JavaScript runtime work for a regular upload. `--fallback-search`
is opt-in and runs only after the normal batch has reported `video_unavailable`.
Only `music-sync.py` exposes this option; `music-monthly.py` does not yet pass it
through.

```sh
python3 infrastructure/jellyfin/music-sync.py /path/to/takeout.tgz \
  --download --limit 25 --fallback-search --fallback-limit 5 \
  --cookies /data/apps/music/secrets/youtube-cookies.txt --js-runtimes node \
  --ssh-proxy music-egress
```

- It requires `--download`; `--fallback-limit` defaults to 5 and must be
  positive. Only IDs from this run's normal batch are considered, and the
  fallback does not start while the source pause marker exists. A block during
  the search or fallback download writes the same `youtube-paused` marker and
  stops the fallback.
- The original title and artist come from the Takeout `songs` mapping. Both are
  required; missing metadata records `needs_review` without a search. The
  original watch page is fetched with the cookie file to read
  `ytInitialPlayerResponse.videoDetails` and its duration. If the page cannot be
  read, the duration check is skipped and the match has lower confidence. The
  cookie file is passed by path only; no cookie value is read by this script,
  logged, or written to a manifest.
- The search is `yt-dlp --flat-playlist ... "ytsearch10:<title> <artist>
  official audio"` with the same proxy, cookie, and JavaScript settings as the
  downloader. The matcher requires the normalized song title in the candidate
  title and the credited artist in the title or channel. It rejects remix, live,
  cover, instrumental, karaoke, nightcore, sped-up, slowed, 8D, reaction,
  mashup, tutorial, extended, edit, bootleg, acoustic, and demo titles unless
  the word is part of the original song title or credited artist. Durations
  must be within 3 seconds when both are known. Official artist, verified,
  VEVO, and `official`-marked candidates score higher; a `- Topic` upload is
  used only when no other candidate clears the minimum score (9). A candidate
  that fails a hard check, or scores below the minimum, is not downloaded.
- The chosen candidate is written to a hidden `.fallback-<alternate>.webm|m4a`
  file in `state/audio`, probed with the Jellyfin container's `ffprobe`, checked
  again against the original duration, and only then renamed to
  `<originalID>.<ext>`. The existing inventory and publisher therefore see the
  original Takeout video ID, not the alternate ID.
- `/data/apps/music/fallbacks.jsonl` gets one JSON line per attempt with
  `original`, `alternate`, `url`, `title`, `channel`, `duration`, `score`, and
  `status`. Status values include `staged`, `needs_review`, `source_blocked`,
  `search_failed`, `search_timeout`, `download_failed`, `download_timeout`,
  `format_mismatch`, `probe_failed`, `duration_mismatch`, and `rename_failed`.
  The latest line per original ID is authoritative. `needs_review` entries are
  held out of the normal download queue and remain visible in the inventory; use
  `--retry-unavailable` to recheck them, or use the monthly import's explicit
  `--matches` workflow when an alternate has been reviewed. Failed downloads
  stay `video_unavailable`; a successful fallback is `staged`.
- This is a strict metadata match, not an audio fingerprint. It cannot prove the
  alternate is the same master, and it does not compare album, ISRC, lyrics,
  language, or credits beyond the Takeout fields. Label preference is limited to
  channel names and yt-dlp's verified flag. Reject words that are part of the
  original title are allowed, so ambiguous names still need review. It tries one
  chosen candidate per unavailable ID, so a failed download does not fall
  through to the next search result. The fallback has unit coverage with mocked
  yt-dlp, curl, and ffprobe; no live media download or queue change was made for
  this change.

Publish completed downloads into the existing Music library with:

```sh
python3 infrastructure/jellyfin/music-publish.py /path/to/takeout.tgz
```

The publisher uses the live Jellyfin container's FFmpeg to stream-copy WebM
audio into `.opus` and retain AAC in `.m4a`. It checks audio hashes before
publication and keeps the original staged files. Tracks are published only
with a real title and artist credit, an identified album/release, and cover
artwork for that album. Missing information leaves the original staged;
the monthly report records `needs_verified_metadata` or `needs_album_artwork`.

For a new release, match the metadata to the exact version, and install its
reviewed `cover`, `folder`, or `front` image (JPEG, PNG, or WebP) in the intended
album folder before applying the import. Prefer official art, or use clearly
marked custom artwork for an identified release if official art is unavailable.
The monthly workflow also accepts a Primary image already indexed for the
target album folder. It refuses to
overwrite a different file at the same path and records imported paths in
`/data/apps/music/published.json` for checking against the Jellyfin index.
On repeat publication, it verifies the known path against the staged audio
and preserves any reviewed track moves recorded in the manifest.

On 7 December 2026, 281 incomplete Takeout imports and 28 soundtrack WAVs
without artist credits were moved intact to `/data/apps/music/review-quarantine`,
outside Jellyfin's Music root. The private `withdrawn.json` and
`withdrawn-legacy.json` files preserve the former paths; the original Takeout
downloads remain in staging. After rescanning, Jellyfin indexed 867 tracks
with a title, album, and artist, and all 641 indexed albums had a Primary
image. The prior “Tracks in review” cover is not an approved release cover.

The same day, 17 of those files were verified and restored: 13 tracks from
the two *Dhurandhar* soundtracks, the *Tamma Tamma* and *Baari Barsi* singles,
*Kurbaan Hua*, and Tiësto's *Red Lights*. Soundtrack credits were checked
against the label-distributed catalogs for [Dhurandhar](https://open.spotify.com/album/6E3Ds14TPBbZKTUGprotN6)
and [Dhurandhar The Revenge](https://music.apple.com/gb/album/dhurandhar-the-revenge-original-motion-picture/1887523860).
The four separately restored releases use catalog covers served by Jellyfin.
The original files and review records are retained; `verified-soundtracks.json`
and `verified-singles.json` in the quarantine directory record the corrections.
A further 292 files from the batch remain out of the library, including WAVs
whose tracks are already available in Jellyfin. Jellyfin indexed 884 tracks
across 646 covered albums after restoration.

### Music metadata and artwork

```sh
python3 infrastructure/jellyfin/music-recover-titles.py /path/to/takeout.tgz
python3 infrastructure/jellyfin/music-artwork.py /path/to/takeout.tgz --limit 25
```

The first command uses exact video IDs and consistent `- Topic` entries in
Takeout watch history to recover missing titles and artist credits. It verifies
the compressed audio hash before replacing each file and leaves album
assignments for release review. Recovered titles are recorded privately in
`/data/apps/music/recovered-titles.json`.

The artwork command matches Takeout album names, track titles and primary
artist credits against MusicBrainz, then fetches the verified release group's
front cover from the Cover Art Archive. It preserves existing artwork, limits
requests, and records outcomes for queried folders in
`/data/apps/music/artwork.json`. Use `--retry-unmatched` when revisiting prior
negative results. Ambiguous editions, missing catalog entries and folders
without reliable credits still need review. After installing artwork, refresh
the affected album images in Jellyfin and verify that its Primary image
endpoint serves the local cover.

On 6 December 2026, Jellyfin reported the album and artist fields for all 756
tracks with complete Takeout metadata after indexing settled. Watch history
recovered 40 additional song titles and artist credits. Catalog review resolved
22 of those releases; the compressed audio was verified before moving them
into their album folders. `published.json` records the new paths and release
sources. The prior files are retained outside the library in
`/data/apps/music/review-release-originals`, with old/new paths in
`reviewed-release-moves.json`. Jellyfin reported 918 total tracks, including
all 890 imports, and served 39 local cover files byte-for-byte, including the
two existing Dhurandhar covers. These covers are linked to 151 imported
tracks. The bounded artwork pass encountered intermittent MusicBrainz
overload and incomplete responses. The album review queue still contains 112
tracks: 18 with recovered titles and 94 without a verified title.

### Custom covers for albums without images

`music-cover-design.mjs` renders a private JSON array of `{key, title, artist,
review}` objects to numbered 900×900 JPEGs. Use the album-relative path as
`key`. Use an empty `artist` if the artist is uncertain, and `review: true` for
the neutral “Tracks in review” cover. The renderer uses the installed Chromium
and Playwright Core offline; `PLAYWRIGHT_CORE` and `CHROMIUM_EXECUTABLE` can point
to the local module and browser when they are outside the default paths.

```sh
node infrastructure/jellyfin/music-cover-design.mjs /path/to/plan.json /path/to/staging
```

Install each staged image as `folder.jpg` only when the album still lacks a
Jellyfin Primary image and has no local image. Record its filename and SHA-256
under the album-relative key in `/data/apps/music/generated-artwork.json`.
These original designs are marked “Library artwork.” The catalog artwork
command can install a verified `cover.jpg` later and remove the `folder.jpg`
only if it still matches the recorded digest. Refresh the album images and
verify the Primary responses. No audio or release tags are modified.

On 6 December 2026, 356 custom covers filled the remaining blank entries,
including one shared cover for the metadata-review folder. Jellyfin served
all 356 byte-for-byte and all 580 album entries had a Primary image. The
39 previously verified local covers still served byte-for-byte.

On 7 December 2026, three custom covers were upgraded to verified release
art: [Like I Do](https://musicbrainz.org/release/19adf9ff-689a-49bc-a23d-a7a375a9e13d),
[Skyline](https://morganwillisofficial.bandcamp.com/album/s-k-y-l-i-n-e), and
[Synth City](https://martinroth.bandcamp.com/album/synth-city).
Jellyfin served all three new covers byte-for-byte. Source URLs and hashes
are in `/data/apps/music/verified-artwork.json`; the old generated files
are retained in `/data/apps/music/replaced-generated-artwork/`.

### Review and repair the indexed catalog

Use the catalog review command alongside the monthly importer. Its default
mode audits the entire indexed Music library without changing it.

```sh
python3 infrastructure/jellyfin/music-catalog-review.py \
  --report /path/to/private/catalog-audit.json
python3 infrastructure/jellyfin/music-catalog-review.py \
  --approved /path/to/private/approved.json
python3 infrastructure/jellyfin/music-catalog-review.py \
  --approved /path/to/private/approved.json --apply \
  --report /path/to/private/catalog-apply.json
```

The approval file has a `candidates` list for official cover replacements
and a `corrections` list for track metadata changes. Each cover entry records
the exact `/media/music/…` album folder, its current `album` and `artist`,
the release's `source_url`, the `image_url`, and the match `evidence`.
Use `image_sha256` to pin vetted image bytes. A correction records the exact
track path, `field`, `expected` current value, replacement `value`,
`source_url`, and `evidence`. To update an album description, use the album
folder path, `scope: "album"`, `field: "description"`, and an empty `expected`
if no description exists. Record the edition and why it matches.

Apply rechecks current tags and artwork, replaces only provenance-verified
generated covers that are still the served Primary, and verifies each
replacement through Jellyfin. Title, album and artist tag corrections
and exact-release `track` or `disc` corrections preserve audio streams and
are verified by hash. Jellyfin can retain old artist and numbering values
on a normal metadata refresh. After checking the file tags, the repair
updates those fields on the same track item and verifies the readback.
Verified, plain-text album
descriptions are saved to `album.nfo`, preserving unrelated NFO metadata, then
re-read through Jellyfin after a targeted refresh. A description or cover that
has not appeared in Jellyfin remains pending in the journal. The private
`catalog-review-journal.json` and `catalog-review-backups/` under
`/data/apps/music` retain evidence and originals for retry or recovery. Keep
ambiguous releases out of the approval file; the existing custom cover is
the fallback.

On a large description batch, Jellyfin may take several seconds to refresh
each album. If a run is interrupted, pass the same approval file again.
Verified entries are checked without rewriting their NFOs, and pending
entries resume from the journal.

The first production batch on 7 December 2026 verified 98 official cover
replacements through this command, in addition to the three initial pilot
covers. A separate run verified 98 catalog-backed descriptions in both
`album.nfo` and Jellyfin. The batch resumed after a timeout using the same
approval file. All 884 tracks and 646 album Primary images remained indexed.

### Split tracks assigned to the wrong release

Use `music-catalog-move.py --approved /path/to/private/approved-moves.json`
to preview a move. Add `--apply` only after checking the preview. Unlike
in-place catalog repair, a move can change the Jellyfin item ID. The command
holds any track with a Jellyfin playlist reference, play history, favorite,
or resume position, and rechecks these on apply.

The private approval file contains a `moves` list. Each entry records
`source_path`, `destination_path`, the correct `album`, `album_artist`,
`track_artists`, `album_artists`, `track`, `disc`, `source_url`, `cover_art_url`,
and `evidence`. Use an exact MusicBrainz release URL and a Cover Art Archive
front cover for that same release. The target must be a new release folder.

The command backs up the source, installs the verified cover before publishing
the retagged file, checks that the audio stream is unchanged, and updates only
the relevant publication entry. It records progress in `catalog-move-journal.json`
and verifies the new path in Jellyfin after reindexing. After an interrupted
run, repeat the same approval file to resume. `--apply --rollback` restores the
recorded originals and keeps the retagged copies outside the live library.

The 7 December 2026 rollout verified 202 official cover replacements,
199 source-backed descriptions, 64 track numbers, three artist-credit
corrections, and four release moves. The final Jellyfin scan showed 884
tracks and 649 albums with Primary images; 193 albums still used a marked
generated cover. The old artwork in the emptied `Alive` folder was retained
for rollback and is counted separately from active fallback covers. No
suspected duplicate audio was removed.

On the same day, 279 downloaded files that had never been published were
reviewed without contacting the source. A two-part classification of the 553
unresolved playlist IDs found 80 with a title and artist in local watch
history, 11 already present under other video IDs, 68 non-music videos and
394 without local identification. Release research matched 68 staged files
to exact releases, credits and official covers; a reviewed-duration gate held
back files whose edition could not be matched safely.

The verified batch published 66 tracks. Two were held for a conflict between
credited album artists, and 211 staged files still lack a local identity.
After the refresh, Jellyfin reported 950 tracks across 706 albums with Primary
art. The batch used official Apple release covers and replaced marked fallbacks
through the same verified catalog-repair path. It did not contact YouTube, and
the source pause stayed in place.

The remaining 213 anonymous staged files were then identified with
metadata-only source lookups, which did not download media. All 213 returned
a title, channel and duration. Exact-release research classified 201 as high
confidence, seven as medium and five as unverified; 12 were duplicates of
recordings already in Jellyfin.

The verified batch published 189 tracks. Their four-second duration check,
artist/album matching and artwork preflight all passed. Jellyfin reindexed
to **1,139 tracks across 886 albums**, with no track missing display metadata
and no album missing a Primary image. The 175 applicable marked fallbacks
were replaced with official release covers; 199 generated fallbacks remain
for releases without a verified official match. The 24 ambiguous or duplicate
files remain in private staging. No audio was downloaded for this batch and
the YouTube pause was not changed.

On 8 December 2026 the remaining source queue was cleared from the home
connection in sequential batches of 25–400 tracks with two workers. A
repeated "failure" was traced to a track marked **Music Premium only**, not a
source block. `music-sync.py` now reports these separately and treats them as
unavailable; a single-track probe with this outcome clears an elapsed pause.
The queue finished with **2,478 staged files**, 52 unavailable and no source
pause. **1,371 staged tracks are not yet published** and still need
identification, exact-release matching and artwork. They remain out of
Jellyfin until those checks pass.

The 1,371 were then identified with metadata-only lookups and reviewed in four
batches with exact-release research, duplicate checks against the live library,
duration validation and official artwork:
**A 309**, **B 340**, **C+D 490** and a final upgrade pass **50**.
The final library is **2,325 tracks across 1,919 albums**. Every indexed track
has a title, artist and album; every album has a Primary image. Artwork is
**1,491 local covers, 174 provider images and 254 clearly marked generated
fallbacks** for releases without a verified official match.

**185 staged files remained unpublished.** A compressed-audio hash comparison
proved only **14** were exact duplicate streams; those were removed and
recorded in `/data/apps/music/duplicate-removals.jsonl`. The other 129
metadata-level matches were different recordings. On the owner's instruction,
the remaining **171 files (1,021 MB)** were discarded rather than guessed
into the library; the list is in `/data/apps/music/discarded-staging.jsonl`
and the inventory marks them `discarded`. No unpublished staging remains.
The quarantined review audio (2.0 GB) and old move-originals audio (89 MB)
were then cleared as residual; their JSON move/withdrawal records remain.
The 8.1 GB of source originals for published tracks is retained.

## Transcoding

Hardware transcoding uses the Intel iGPU through `/dev/dri/renderD128`, with
`group_add: 991` so the non-root container user can open the render node. No
`privileged`, host networking, or whole-GPU device passthrough is used.

## Pocket ID SSO

`JELLYFIN_SSO_CONFIG_FILE` points at `/config/sso.json` and the SSO plugin
redirects to `https://auth.l3b.cc.cd`. The redirect URI registered in Pocket ID
must stay `https://media.l3b.cc.cd/sso/OID/redirect/pocketid`.

Jellyfin only honours `X-Forwarded-Proto` from known proxies. `network.xml` must
list Caddy's sources:

```xml
<KnownProxies>
  <string>10.1.1.3</string>
  <string>10.1.3.0/24</string>
</KnownProxies>
```

Without `10.1.3.0/24` the plugin builds an `http://` callback, Pocket ID rejects
the pushed authorization request, and the start endpoint shows
**"Error preparing login. Return to login."** That exact failure was fixed on
2 November 2026 this way. Native password login was never disabled.

## Operations

```sh
sudo docker logs jellyfin --tail 50
sudo docker inspect jellyfin --format '{{.State.Health.Status}}'
curl -fsS http://127.0.0.1:8096/health
```

Restart with `docker restart jellyfin`, or redeploy Portainer stack 94. The
health check needs `start_period: 60s`; Jellyfin is slow to open the port after
a restart.

## SSO plugin repository (2026-11-09)

Every plugin update check logged a 404:

```
An error occurred while accessing the plugin manifest:
https://raw.githubusercontent.com/Flowfin/jellyfin-plugin-sso/manifest-release/manifest.json
System.Net.Http.HttpRequestException: 404 (Not Found)
```

The Flowfin fork no longer exists. The live continuation is
`K0lin/jellyfin-plugin-sso`: same plugin GUID
`505ce9d1-d916-42fa-86ca-673ef241d7df`, versions 5.1.x with
`targetAbi 12.0.0.0`, matching this server line.

Fix, with Jellyfin stopped so it cannot rewrite `system.xml` on exit:

```sh
docker stop jellyfin
sudo cp -p /data/apps/jellyfin/config/config/system.xml{,.bak-20261109}
sudo sed -i 's|Flowfin/jellyfin-plugin-sso|K0lin/jellyfin-plugin-sso|' \
  /data/apps/jellyfin/config/config/system.xml
docker start jellyfin
```

Result: the manifest resolves, the scheduled **Update Plugins** task installed
**SSO Authentication 5.1.1** over 5.0.0.0, the new assembly loads
(`Loaded plugin: SSO Authentication 5.1.1`), the single OID provider
configuration is preserved, and no 404 appears after 12:18. The old 5.0.0.0
directory remains disabled for rollback.

That scheduled task installs available plugin updates automatically. If
unattended plugin upgrades are unwanted, set **Dashboard -> Scheduled Tasks ->
Update Plugins** to manual.

## History

- 2026-10-05 — the container failed to start because the old SMB media mount
  (`/mnt/AV/media`) was unavailable (`no such device`). Media now lives on the
  local `/data` disk, so startup no longer depends on a network mount.
- 2026-10-22 — the ARR automation stack (Radarr, Sonarr, Prowlarr, Bazarr and
  others) was retired. Jellyfin's library is no longer driven by those tools.
- 2026-11-02 — Pocket ID SSO redirect fix, described above.
- 2026-11-04 — media consolidated to `/data/apps/smb`; Music library removed.
- 2026-11-09 - SSO plugin repository moved from the dead Flowfin fork to K0lin; plugin updated to 5.1.1.
- 2026-12-06 — `music-sync.py` gained an opt-in `--fallback-search` for
  unavailable Topic art tracks; strict matching and pause handling are
  unit-tested, but no live queue run was made.
