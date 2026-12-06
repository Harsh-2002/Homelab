# Homelab Radio

**Status:** Implementation plan · **Repository destination:** `infrastructure/radio/PLAN.md`

## Executive summary

- **What:** a self-contained internet radio that runs as one Go binary with an embedded SvelteKit UI and SQLite. It needs only a reachable Jellyfin URL and credential; Jellyfin remains the library and source of truth.
- **Playback:** one shared program clock and one shared encode per codec. Listeners join mid-song; the station runs with zero listeners. AAC-LC 160 kb/s is the default, MP3 160 kb/s is the fallback; no WebRTC and no per-listener transcoding.
- **Programming:** genre and time-of-day blocks, a visible next ten, one-vote-per-track voting with a 15 s promotion cutoff, and a bounded adaptive score from likes, reactions, completion and skips.
- **Boundary:** SQLite (WAL) for durable state, an in-memory hot queue, and optional offline waveform/BPM analysis. No Redis, Icecast, Postgres, CDN, or external queue.
- **Release gates:** Jellyfin credential scope, the matching-codec `/universal` output contract, browser codec/playback compatibility, and measured AAC/MP3 synchronization at track boundaries.

This is a design and implementation plan, not a deployed service. It changes no runtime configuration.

| Layer | Choice |
|---|---|
| Backend | Go, stdlib `net/http`, `embed`, `database/sql` |
| Database | `modernc.org/sqlite` (pure Go, WAL) plus an in-memory hot queue |
| Frontend | SvelteKit with `adapter-static`, hls.js, PWA and Media Session |
| Audio | Jellyfin `/Audio/{id}/universal`; AAC-LC 160 kb/s default, MP3 160 kb/s fallback |
| Deployment | One binary or non-root OCI image, systemd/Portainer, Caddy in front |

## Vision, goals, and non-goals

One station, one program clock. A listener who joins halfway through a song hears that song in progress. The station runs with zero listeners; pausing your player never pauses the station. Listeners see the next ten candidates, influence the next track, and share reactions. Genre blocks shape the station; feedback tunes it without taking control away from the schedule.

| Goal | Initial target |
|---|---|
| Audience | 10–50 concurrent invited listeners; test 50 plus churn |
| Playback | Same ordered audio and track-relative timeline on all clients. Target foreground p95 inter-client skew ≤3 s, including mixed codecs, on a healthy link; test physical devices. No sample-lock guarantee. |
| Quality | Stereo 44.1 kHz AAC-LC at nominal 160 kb/s; stereo 44.1 kHz MP3 at nominal 160 kb/s fallback. No per-listener encodes. |
| Responsiveness | ≤500 ms p95 committed vote-to-SSE on LAN; now-playing and reaction cues follow the listener's audible playhead |
| Portability | One executable and one persistent local data directory. Jellyfin is the sole required upstream. |

Non-goals: public broadcasting, multiple stations, listener-specific radio, on-demand playback inside the live timeline, DVR/replay, crossfades, exact gapless album playback, HA/multi-writer SQLite, Jellyfin writeback, and guaranteed background playback under every OS policy. A separate on-demand mode (below) is a later addition, not part of the live program. Principles: schedule once, prepare ahead, validate upstream bytes, bound all queues, keep secrets server-side, and make choices reproducible.

## System context and runtime

```text
Invited browsers / installed PWA
  | HTTPS: static UI, JSON, SSE, AAC HLS or live MP3
  v
Go radio (optional edge: Caddy / existing identity provider)
  |-- embedded SvelteKit static shell, assets, icons, fallback audio
  |-- sessions, catalog sync, scheduler, encoder-input worker, HTTP fan-out
  |-- local volume: SQLite / WAL, bounded encoded and artwork caches
  `-- authenticated outbound GETs --> configured Jellyfin URL
                                      music catalog, images, audio transcoding
```

- Build SvelteKit with `adapter-static` and prerender the shell. Embed the build in Go; no Node at runtime. Use `net/http`, `embed`, `database/sql` and `modernc.org/sqlite`; Jellyfin is the only media upstream, and there is no external queue, database, transcoder, object storage, CDN, or identity requirement. Lock the data directory with a nonblocking OS file lock before migrations or clock startup. Release CGO-free Linux amd64/arm64 binaries and non-root OCI images first; build other supported Linux architectures after CI validation. “Any Linux host” means compatible architecture/kernel and writable local storage; NAS and distributed filesystems are outside the WAL support contract.
- Standalone authentication uses built-in invitations and browser sessions. Optional Tinyauth forward-auth (including deployments with upstream OIDC) supplies identity in Homelab; radio membership still controls access. Proxy, cert automation and metrics scraping are integrations, not application dependencies.
- One scheduler owner, one serial preparation lane across both codecs, one station clock, one SQLite write connection; small separate read pool. Network and file parsing never hold database write transactions. Browser clients pull AAC segments; MP3 clients subscribe to a shared delayed frame cursor. SSE carries control-plane state, never audio.
- Library checks: [`modernc.org/sqlite` docs](https://pkg.go.dev/modernc.org/sqlite) document CGO-free SQLite, Linux targets and connection pragmas; Go module proxy reported v1.64.0 at research time. Use the build's pinned Go toolchain and reviewed module lock, with vulnerability checks at release. [SvelteKit static adapter](https://svelte.dev/docs/kit/adapter-static), [hls.js](https://github.com/video-dev/hls.js), [Go HTTP](https://pkg.go.dev/net/http), and [Caddy proxy](https://caddyserver.com/docs/caddyfile/directives/reverse_proxy) fit the proposed boundaries. Bundle a pinned hls.js release in the frontend; run the packed-AAC fixture against the exact build. No Go HLS muxer dependency: the proposed packed-audio mux is a bounded ADTS parser, ID3 timestamp writer, and manifest renderer.

## Jellyfin: catalog, artwork, and audio

**Evidence.** Inspected the [official stable OpenAPI JSON](https://api.jellyfin.org/openapi/jellyfin-openapi-stable.json), `info.version=12.4.0`, SHA-256 `02a6064916b7e08f1f1d8d7ffc1fb1c7623df0e378729fcd7fd353766868036e`. A live 12.4 probe during planning used an Opus source: `/universal` returned raw ADTS (`fff150…`, `audio/aac`, ~161 kb/s) and MP3 (`audio/mpeg`, 160 kb/s, leading `ID3`); `/stream.{container}` produced 256 kb/s despite bitrate controls in the test. Those are live samples, not general conformance, and only an Opus source was probed; a matching AAC or MP3 source can take Jellyfin's stream-copy branch and bypass the requested sample rate, channel count or bitrate. The [controller on master](https://github.com/jellyfin/jellyfin/blob/master/Jellyfin.Api/Controllers/UniversalAudioController.cs) is supplementary source evidence and may differ from installed 12.4.

| Use | Verified route and application request |
|---|---|
| Version diagnostic | `GET /System/Info/Public` at the configured base URL, preserving a configured path prefix. Identity and version are diagnostics, not sufficient readiness. |
| Catalog | `GET /Items?parentId=<music-library-uuid>&recursive=true&includeItemTypes=Audio&fields=Genres,DateLastSaved,MediaSources,ArtistItems,AlbumArtists&sortBy=SortName&sortOrder=Ascending&startIndex=0&limit=200&enableImages=true&enableUserData=false&enableTotalRecordCount=true`; add `userId` when configured (required for user token, optional for API key). One configured library root, or require an explicit opt-in to scan all Audio with `parentId` omitted. |
| Artwork | `GET /Items/{itemId}/Images/Primary?maxWidth=768&maxHeight=768&format=Jpg&quality=85` using exact item ID/primary tag or the configured item's `AlbumId` and `AlbumPrimaryImageTag` fallback; pass the known `tag` when available. Use placeholder on miss. |
| AAC normalization | `GET /Audio/{itemId}/universal?deviceId=radio-<installation-id>-aac&mediaSourceId=<selected-source-id>&audioCodec=aac&audioBitRate=160000&maxStreamingBitrate=160000&maxAudioChannels=2&transcodingAudioChannels=2&maxAudioSampleRate=44100&transcodingContainer=aac&transcodingProtocol=http&enableAudioVbrEncoding=false&enableRemoteMedia=false&enableRedirection=false` |
| MP3 normalization | Same request, with `deviceId=radio-<installation-id>-mp3`, `mediaSourceId=<selected-source-id>`, `audioCodec=mp3`, `transcodingContainer=mp3`. |

Select one source deterministically: filter `MediaSources` to audio sources, rank by the audio stream's bitrate descending then source `Id` ascending, store it in `tracks.source_id`, and pass that exact `mediaSourceId` to both calls. Include `source_id` in `media_revision` and therefore in the rendition key; a source change is a new revision and a new encode. Reject an item with no audio source or an unresolved tie. `ArtistItems`/`AlbumArtists` populate `track_artists` roles and `Genres` populates `track_genres`.

Add `userId=<library-reader-uuid>` to `/universal` when configured; verify omitted-user behavior in API-key-only mode. Omit `container` deliberately: an empty direct-play container list is the forcing input to test, rather than advertising a direct-play format. `audioChannels` and `enableAutoStreamCopy` accompanied the live probe but are not `/universal` query parameters in the spec; use the documented channel parameters above and validate the actual output. Neither exact sample rate nor CBR nor stream-copy avoidance is guaranteed by the URI. Test the revised query with Opus and the full matching-codec matrix below. Validate headers, frame bytes and sample counts even after passing the test; do not serve unknown output or silently substitute `/stream.{container}`. `RunTimeTicks` is metadata (use 100 ns .NET ticks; compare with measured frame duration); it never drives the playout clock.

Send `Authorization: MediaBrowser Client="Radio", Device="Station", DeviceId="<installation-id>", Version="<version>", Token="<secret>"`. Never put keys in query strings; verify modern header interoperability on supported releases. Upstream fixed-origin client: no redirects, no ambient HTTP proxy by default, configured trust roots, per-request deadlines, bounded body and image size. No consumer-supplied upstream path, ID, arbitrary query or URL. Do not log full upstream responses. Generate radio IDs independently; only active local tracks resolve to allowed Jellyfin routes. Reject known remote, missing or placeholder items; `enableRemoteMedia=false` and redirect refusal govern requests, but do not assert that all server-side remote inputs are blocked without testing the library policy.

**Sync:** rescan every 15 min, one worker. Stage each paged scan, deduplicate IDs, check for inconsistent totals/repeated pages, and publish in one transaction; tolerate concurrent library edits by requiring two complete, independent misses before deactivation. Abort partial/401 scans without aging any item. Store title, artist IDs/names, album IDs/names, genre tags, duration, and image keys, and write normalized `track_artists`/`track_genres` rows in the same publish transaction. Normalize missing IDs to consistent text keys when names are present; do not group all unknown artists/albums as one artist/album. `catalog_revision` fingerprints metadata and artwork from item ID plus `Etag`/`DateLastSaved` when supplied, title/album/artist/genre fields and image tag; `media_revision` separately fingerprints the selected source ID, source bytes and duration. Keep a TTL and an admin invalidation path because source edits may not change either fingerprint. No remote paths or provider URLs persisted. Deleted/banned music becomes ineligible immediately on confirmed removal; invalidate its caches and never continue serving it beyond already delivered bytes. Artwork: authenticated same-origin proxy from catalog only; read the header with `image.DecodeConfig` and reject images over 4096×4096 or 16 MP before full decode, cap concurrent decodes, apply EXIF orientation, composite alpha onto the station's opaque base color, strip metadata by decoding/re-encoding accepted JPEG/PNG, and cache by image key plus `catalog_revision`. Keep existing library separate; the repo documents a recreated Music library, but catalog size and diversity are deployment checks.

## Audio pipeline and codec negotiation

### Decision

| Approach | Assessment |
|---|---|
| Jellyfin `/universal` | **Choose.** Verified ability to return usable AAC/MP3 bytes from an Opus source on 12.4; matching-codec stream-copy behavior is a release gate below. Radio schedules, parses, caches, remuxes and fans out. Main risks: encoder delay, stream-copy/format variations, contention and upstream outages. |
| Jellyfin `/stream.{container}` | Route exists, but live bitrate behavior failed the target; do not use for normalization. |
| Bundle or require FFmpeg | Gives explicit filters, gapless/loudness tools, resampling and a single continuous PCM pipeline, but adds executable/ABI/kernel or embedded native code, target packaging, licenses and security updates. Reject for live V1; revisit only if the Jellyfin conformance gate fails and the owner approves a boundary change. |

**Matching-codec admission gate.** The probe only forced a transcode because the source was Opus. Before release, run the matrix on matching sources: AAC-LC at 44.1/48/96 kHz, mono/stereo/5.1, 96/128/160/192/256/320 kb/s and HE-AAC; MP3 MPEG-1 and MPEG-2 at 44.1/48 kHz. Record actual `Content-Type`, headers, sample rate, channels, average bitrate and sample count. V1 policy is strict, not adaptive: only stereo 44.1 kHz AAC-LC at 144–176 kb/s and stereo 44.1 kHz MPEG-1 Layer III at 144–176 kb/s are admitted; a stream-copied output outside that contract is rejected and quarantined. Force the transcode with a supported Jellyfin profile/plugin or a narrow request-rewriting gateway; if neither can, the gate fails and FFmpeg or a changed contract needs explicit owner approval. Do not silently accept variable sample rates or channel layouts.

“One shared encode” means one encoded track object per codec and cache key, shared by every listener in that codec; cache misses use one active Jellyfin encode at a time, AAC then MP3 for each candidate. Two simultaneous output formats require two encodes on cold input; one encoded bitstream cannot be both AAC and MP3. No work scales in codecs or transcodes with listener count; no blind dual upstream requests on reconnect. Prewarm both variants even at zero listeners. Cache key: Jellyfin installation identity, `media_revision`, codec profile and `profile_version`; `catalog_revision` is separate and never invalidates audio by itself. Publish a replacement under the new key before pruning superseded `media_revision`/`profile_version` rows and objects once the live slot and pinned queue no longer reference them. Match the same selected media source across both requests where alternate sources exist; otherwise reject mismatched program lengths and fixture-check source selection.

### Preparation, boundaries and timeline

1. Prefetch top planned candidates continuously. The worker fetches one distinct payload at a time to a bounded `.part` file (10 s connect, 15 s first-byte/TTFB, 5 s no-progress and 90 s total per rendition; 32 MiB/rendition and 15 min source cap). Validate both complete bodies before publishing the pair. Use content validation plus generation-specific temp paths, fsync/rename then publish cache rows transactionally; reconcile orphan files before use at restart. Single-flight by cache key. Pin now-playing, the ten ready candidates and two ready spares when available. Small catalogs expose fewer unique tracks instead of adding duplicates or unready “filler” cards. At cold start, play bed while warming; playlist/vote availability grows as candidates pass.
2. AAC: accept ADTS LC, exactly stereo 44.1 kHz, one 1,024-sample raw data block per frame; honor CRC header length, check sync/length/config on all frames, and reject truncated or unrecognized streams. MP3: strip bounded, valid leading ID3v2 including optional footer as specified by version, trailing ID3v1 and recognized metadata-only Xing/Info/VBRI frames when positively identified; do not delete audio frames on a substring match. Accept only MPEG-1 Layer III stereo/joint-stereo at 44.1 kHz, 1,152 samples per frame; validate frame sizes/bitrate, reject free-format/corrupt inputs, index byte offsets and `main_data_begin`. Enforce average bitrate acceptance band **144–176 kb/s** excluding tags on tracks ≥30 s (tracks under 30 s remain fixture-testable but are ineligible for planned music slots); header checks are not a decoded-audio test.
3. Maintain station sample position at 44,100 Hz, derive pacing from monotonic elapsed time, and map to UTC using a fixed epoch origin; wall-clock steps do not change pace. Each program slot uses the larger of zero and `floor(min(aacSamples, mp3Samples)/9216)*9216`, with 9,216 the LCM of the frame lengths. Reject rendition duration differences >250 ms or metadata mismatch >max(0.5 s, 0.5%); reject zero and quarantine. Trim whole frames at the end only, less than 209 ms from the shorter encoded extent; this can cut audible tails and must pass listening acceptance. AAC delay/tail padding can be in-band with no usable priming indexes in ADTS. Preserve input starts, never claim sample-accurate matching or gapless audio, and measure priming differences and boundary silence with known PCM marker fixtures. No hard-coded “trim two frames” across encoders. MP3 independently encoded tracks reset their reservoir; require a valid start after metadata stripping. Never insert socket stalls between tracks. Add documented priming-aware trim later only if measurements show a consistent way to recover it.
4. Keep the next item mutable until the cutoff (see voting), then use a cached pair. Both branches use the same slot start/end sample. Let segments cross the track boundary; seamless frame delivery is distinct from possible encoder silence. An original embedded bed, built and validated in both profiles at release time, loops from aligned units and fills empty-library, preparation and upstream failure periods. Mark it explicitly in metadata; no votes against bed. After recovery switch at a bed unit boundary, without invalidating live URLs; catastrophic in-process playout corruption rotates the epoch and forces rejoin.

### HTTP delivery

- **AAC:** one sliding, audio-only HLS **Packed Audio** playlist. It is radio-owned, not Jellyfin HLS. Concatenate ADTS frames into 90-frame segments (92,160 samples, ≈2.090 s; ten shared alignment units). Per [RFC 8216 §§3.4, 4.3.2.6, 4.3.3](https://www.rfc-editor.org/rfc/rfc8216), prepend to each segment an ID3 `PRIV` frame owned by `com.apple.streaming.transportStreamTimestamp` with the 33-bit, 90 kHz timestamp in an eight-byte big-endian field (upper 31 bits zero). Compute timestamps from absolute samples, modulo 2³³ at serialization; never accumulate rounded durations. **Delay model:** hold back the newest 4–5 segments, which puts the playlist edge roughly 8.4–10.4 s behind encoder-live; operate around the 9–10 s target and use the same target for the MP3 cursor. Native Safari and hls.js both start at that delayed edge; configure hls.js `liveSyncDuration=0.75` (seconds, not a segment count) and `liveMaxLatencyDuration=4.5` s. Do not use `EXT-X-START` or native edge seeking as the V1 model; Safari may ignore `EXT-X-START`, so it cannot be the synchronization guarantee. The MP3 cursor uses the same 9–10 s program offset. Playlist: stable integer `TARGETDURATION=3`, exact per-segment decimal `EXTINF` (`samples/44100` printed to microsecond precision, never `2.09`), increasing `MEDIA-SEQUENCE`, UTC `PROGRAM-DATE-TIME` on every segment, at least six and normally 12 complete delayed segments advertised, no `ENDLIST`, and retain evicted segments for another 40 s for in-flight requests. Epoch in immutable segment URL; old URLs never resolve to new bytes. Bind cookie auth and a per-session HLS lease to every playlist and segment request; URLs are not bearer tokens, are not shareable without the session cookie, and are `private, no-store` with no shared cache. The AAC join anchor is the segment's first sample from PDT/ID3; the playback response reports `start_sample` and `priming_samples`, and priming is never presented as corrected V1 audio. No user seek feature; short transport history exists for buffering.
- **MP3:** `audio/mpeg` progressive HTTP, no `Content-Length`, no Range seeking, no ICY metadata injected. An authenticated `POST` selects MP3 and registers an opaque stream handle with a 30 s claim deadline and 60 s negotiation TTL (the TTL bounds claiming/reclaiming, not an established connection); the same browser session claims it on first GET, and one active GET per handle is allowed. After a disconnect, a repeated GET within a 15 s reclaim window resumes at the current live cursor instead of negotiating again; after the window the handle returns 410 and the client POSTs once for a new handle. Handle URLs are session-bound, not bearer tokens, not shareable, and `private, no-store`. On GET, set `T = live_sample − delay_samples`, where `live_sample` is the encoder-live station sample and the delay is the same 9–10 s as HLS, then search MP3 frames on the 1,152-sample grid within ±250 ms of `T` for an independent frame (`main_data_begin=0`), choosing the closest and breaking ties earlier. If none exists, use the nearest frame with a valid reservoir chain of at most 250 ms; its first decoded frame is the audible start (up to 250 ms early) and the chain is sent, not muted or synthesized. If the chain would exceed 250 ms, choose the next independent frame after `T+250 ms`. `GET /api/v1/playback/{handle}` returns `target_sample`, `first_frame_sample`, `audible_start_sample` and `priming_samples`; send up to 500 ms initial audio, then pace short batches at elapsed wall-clock rate, flushing with `ResponseController`. Pacing derives from the common delayed sample cursor; never burn through whole tracks at connection open. Fresh connection on pause/resume, stalled decode, or foreground drift requiring correction; MP3 audio clock/anchor is best effort because browsers buffer and handle priming differently. Drop slow clients when lag >1 s or a 2 s socket write deadline expires; a stalled client never blocks the publisher. Distinguish `play()` policy failures (show gesture) from capability failures and network retries.
- **Capabilities:** UI probes native HLS, hls.js support plus AAC MSE, and MP3 media support, then `POST /api/v1/playback` with supported transport IDs in preference order; server returns selected transport, URL, epoch, live clock anchor and target delay. Create the media element with `preload="none"` and start only on user gesture. Reconnect reuses the existing AAC playlist/lease or MP3 handle within its reclaim window; a new `POST` happens only after handle expiry or epoch change. Preference AAC native → AAC MSE → MP3. On fatal AAC decode or repeated startup stalls on a healthy connection, try MP3 once, switch back only on explicit retry; do not churn on auth or upstream failures. Explicit user preference can request MP3. Return 406 if no mutually supported transport. Generic `Accept: */*` never guesses codecs. Each transport URL has a fixed MIME type. No automatic bitrate adaptation in V1.
- **Optional Opus, disabled and out of V1:** shared nominal **96 kb/s stereo 48 kHz** only when `/universal` can emit verified compatible bytes and client explicitly supports the chosen MIME/container. Candidate transport: Opus in fragmented MP4 with MSE/live UTC anchors; require a reviewed Ogg-to-fMP4 repackager if Jellyfin provides Ogg, mapping pre-skip/granule positions, 48↔44.1 kHz rational timestamps and proving slot alignment. Do not advertise it or allocate an extra job until conformance and packaging are proven. This is compatibility/quality selection, not an additional station.
- **No WebRTC:** one-way buffered distribution at this scale fits HTTP, browser media players, same-origin cookie auth and ordinary proxies. WebRTC would add signaling, ICE/TURN and a different iOS/codec/player path, while still not ensuring synchronized playout or covering AAC-first playback.

**AAC playlist skeleton (byte-exact field order; one `PROGRAM-DATE-TIME` per segment):**

```m3u8
#EXTM3U
#EXT-X-VERSION:3
#EXT-X-TARGETDURATION:3
#EXT-X-MEDIA-SEQUENCE:8412
#EXT-X-PROGRAM-DATE-TIME:2026-12-06T12:34:56.789000Z
#EXTINF:2.089796,
/live/<epoch>/aac/8412.aac
#EXT-X-PROGRAM-DATE-TIME:2026-12-06T12:34:58.878796Z
#EXTINF:2.089796,
/live/<epoch>/aac/8413.aac
```

No `#EXT-X-ENDLIST`. Each reload repeats the header, advances `MEDIA-SEQUENCE`, and advertises complete segments only. `EXTINF` is the per-segment decimal from `samples/44100` at microsecond precision (2.089796 here), not a rounded `2.09`, and `round(max EXTINF) <= TARGETDURATION`; 2.089796 rounds to 2, so `TARGETDURATION=3` is legal and leaves margin for cadence jitter, while the 9–10 s delay comes from withheld segments rather than the target duration. PDT and the ID3 timestamp derive from the same absolute sample; a manifest parser rejects missing or duplicate sequence numbers, non-decimal `EXTINF`, ENDLIST, and PDT/ID3 disagreement beyond one 90 kHz tick. Exercise the parser plus native Safari and hls.js against this skeleton.

| Client | Intended first choice | Fallback and gate |
|---|---|---|
| iOS/iPadOS Safari and installed PWA | Native AAC HLS | MP3 progressive if AAC fails; test foreground, screen lock, network handover and return from background on real iOS. |
| macOS Safari | Native AAC HLS | MP3 progressive; verify playhead-to-PDT mapping. |
| Desktop Chrome/Chromium | AAC via hls.js/MSE when probe passes | MP3 progressive; test Linux builds without AAC support. |
| Desktop Firefox | AAC via hls.js/MSE when OS-backed support works | MP3 progressive; test available OS decoders and Linux AAC-disabled scenario. |
| Android Chrome / Firefox | AAC native or hls.js/MSE according to probes | MP3 progressive; test lock screen and Android low-memory resume. |

No browser version is assumed compatible by UA. For AAC playhead mapping use hls.js fragment/PDT timing; on native Safari validate `getStartDate()` plus media time or measured equivalent before treating the result as authoritative. Use a low-RTT median of server clock samples, player playhead, and actual slot boundaries for countdown and artwork. If exact native/MP3 mapping is unavailable, flag estimated playhead; never jump UI to the encoder's live slot prematurely. Publish recent program entries (at least 90 s) plus the committed next slot so delayed players can render correct metadata across transitions.

### On-demand (separate, later)

On-demand is not part of the live program. V1 keeps on-demand as a link to Jellyfin's own playback only; the radio does not proxy bytes, implement Range, or touch the live transcode lane. A later proxied mode would need an exact catalog-only Jellyfin route, Range forwarding with `206`/`416`, the source content type, private `no-store`, and isolation from the live encoder; until that is specified and tested, it stays out. On-demand never enters the station clock, votes, promotion, or the shared live cache. This keeps the radio's synchronization guarantees intact and avoids turning the station into a per-listener streaming service.

## Scheduling, votes, and adaptation

### Scheduler and promotion

- `SHOW_TZ`: IANA timezone, default `Asia/Kolkata` for Homelab; timezone only affects schedule selection. Defaults: 06:00–11:00 mellow, 11:00–18:00 mixed, 18:00–23:00 upbeat, 23:00–06:00 chill. Default genre weights for illustrative blocks: mellow `acoustic=.5,indie=.3,ambient=.2`; mixed `any=1`; upbeat `pop=.4,rock=.3,dance=.3`; chill `ambient=.45,jazz=.35,acoustic=.2`. Case-fold configured aliases, split Jellyfin multivalued tags only according to the DTO, `unknown` independent of valid genres; fall back to all genres if tags or diversity are inadequate. Validate a full day without overlap; midnight wrap splits at midnight. DST uses the block for local wall time at the next slot's start, including repeated hours, while actual playout remains monotonic.
- Generate candidates anticipating the block at the **next** slot, not currently audible block. Maintain up to ten distinct ready eligible candidates plus unadvertised spares. Exclude missing/quarantined/blocked tracks, current/locked track and cooldowns: same track 4 h, any credited primary artist 45 min, album 30 min. If the catalog is too small, relax in fixed order album to 10 min, then artist to 15 min, then track to max(10 min, duration of three intervening distinct songs); if even that is impossible, after a bed unit allow the least-recently played different track, or the sole playable track after two minutes of bed. Never relax moderation/source checks, mix duplicate cards, or stop to await votes. Report relaxation reasons and small-library behavior rather than presenting target cooldowns as guarantees.
- A candidate row gets a round-local `entryId` and stable display rank. Do not remove a displayed candidate merely because an asynchronous scoring pass finds a better one. At a slot boundary create the next round, carry still-eligible entries (new IDs and votes reset), and fill open positions with ready candidates. Remove invalid entries immediately. For power users, show the locked next as the first of the next ten; during the lock, plus at most nine non-actionable cards for the closed round. Remaining ranked cards are candidates, not promised play order.
- Promotion cutoff **15 s before source end**, using the sample clock: `cutoff_sample = next_slot.start_sample − 15*44100`, with `cutoff_at_ms` the epoch-anchored time of that sample. Planned slots whose start is already past are rejected; a planned music slot shorter than 30 s is rejected, and a correction that would leave a music slot under 30 s ends it and uses bed until the next legal boundary. One serialized writer transaction takes the scheduler first at cutoff; writes also independently evaluate the active-vote predicate (`invalidated_at_ms IS NULL AND withdrawn_at_ms IS NULL AND expires_at_ms > now_epoch_ms`) before accepting a vote. Any slot-end correction before the slot plays (admin suppression, failure, bed fallback) recomputes the open round's `cutoff_sample`/`cutoff_at_ms` in the same writer transaction; if the new cutoff is already past, that transaction closes the round, promotes the current leader or frozen fallback, and records `winner_reason='moderation'` or `'forced'`. Revalidate eligibility/readiness, choose a winner, lock round/entry, consume its votes for scoring, record planned slot and event. After commit publish SSE. If the winner becomes invalid after lock, never promote via a late vote: choose in frozen order the next valid candidate, else spare or bed, and emit replacement with explicit reason. Cutoff and shutdown must still serialize if DB stalls; if no transaction commits in time, transition to bed and expose a degraded health state.

### Voting contract

| Rule | Value |
|---|---|
| Ballots | One active vote per user per track per round; up to three active votes per user per round. PUT is idempotent; DELETE withdraws an open vote. No vote transfer. |
| Expiry and decay | On first cast, `expires_at_ms = min(now_epoch_ms + 20 min, cutoff_at_ms + 1)`; a vote is active only while `invalidated_at_ms IS NULL AND withdrawn_at_ms IS NULL AND expires_at_ms > now_epoch_ms`. Active vote weight is exponential with a 10 min half-life from `first_cast_ms`. At cutoff the writer evaluates the same predicate with `now_epoch_ms = cutoff_at_ms` (a vote clamped to `cutoff_at_ms+1` therefore counts), then sets `invalidated_at_ms` for all round votes without deleting them. Repeated PUT on an active ballot is idempotent and changes neither timestamp; withdraw and recast refresh `expires_at_ms` from the current `now_epoch_ms` but preserve `first_cast_ms`, and a PUT/DELETE against an expired vote returns 409 `vote_expired` rather than reactivating it. |
| Winner | Highest **number of distinct active voters** among eligible entries, even with one vote; ties use decayed weight. This preserves “highest-voted” literally while time still breaks ties. Then scheduler score frozen when entry is published, then original queue rank, then stable track ID. Without votes use the same scheduler tie-break sequence starting at score. |
| Closure | PUT/DELETE at or after cutoff → 409 `round_closed`; expired vote → 409 `vote_expired`; stale entry/round invalidated → 409 `stale_queue`; fourth active vote → 409 `vote_cap`. Votes never skip or interrupt the current song. |
| Updates | SSE broadcasts vote totals and `entries.revision`, not voter identities. REST returns caller's ballot; any per-user state update stays private and has no global event cursor. A periodic writer sweep expires open-round votes, updates aggregates and inserts `vote.changed` in the same transaction; it does nothing for closed rounds. Promotion evaluates expiry exactly in its own transaction and inserts the final `vote.changed` with frozen totals before `program.changed`. |

### Adaptive algorithm

For each played slot and user, derive at most one bounded signal. Normalize per-slot `s = clamp(0.55*like + 0.20*positiveReaction + 0.20*completion − 0.35*explicitSkip, −1, 1)`; like means the user's current liked status at close of the measurement window; count each feature once, and give at most one like contribution per `(user,track)` per 7 d: credit only when `likes.first_credited_at_ms` is null or at least 7 d old, then set it to now, so unlike/re-like cannot reset the window. Completion = verified-by-app telemetry ≥80% of slot duration, only for listeners present within its first 20%; late joins, passive disconnects, background timer throttling and stalled players are unknown, not negative. “Skip” means explicit `Not for me` then optionally mute the local remainder; it never changes the station. Validate all telemetry against slot/player-session ownership and real elapsed time; clients remain untrusted. Cap measured hearing to slot duration using monotonic elapsed server time plus a small heartbeat allowance and credit once per user across devices. Do not use series of automatic reactions, pauses or resumes as votes.

Compute a weighted shrunk mean for track and genre `A=(Σ w*s)/(10+Σ w)` over 60 d, with `w=2^(−ageDays/14)`; for multi-genre tracks split the signal contribution proportionally to `track_genres.weight`, normalized to sum to 1 across the track's genres. Neutral prior limits early manipulation. Recompute/coalesce every five minutes and after catalog changes; block and vote decisions do not depend on it running synchronously. Score eligible tracks on 0–1 components: `0.45*blockFit + 0.20*genreAffinity + 0.15*trackAffinity + 0.15*recency + 0.05*explore`, map affinities from `[-1,1]` to `[0,1]`, recency ramps to 1 at 7 days (unplayed=1), explore favors under-sampled tracks. Persist the resulting 0–1 value in `entries.score`. At most one out of five no-vote promotions reserves exploration for a ready under-sampled track compatible with the block, selected deterministically with a round seed. If no such track, use normal score. During that round freeze the corresponding preference in the no-vote scheduler score/order; any valid vote still overrides. Tie-break deterministically; persist `algorithm_version`, block, relaxation, score components and winner reason (`votes`, `rotation`, `exploration`, `fallback`, `moderation`, `forced`). UI shows concise reasons such as “Evening rotation” or “Picked by 2 votes.” Cap per-user input, aggregate for the crowd, and retain no listening history beyond adaptation needs.

## Storage decision

**Use SQLite as the canonical embedded database.** `modernc.org/sqlite` runs SQLite inside the Go process: no separate service, socket, or daemon. The radio already needs to commit a vote or promotion together with its checks and SSE event. There is no concrete reason to replace those database guarantees at the proposed scale; measure writer wait and WAL growth in the 50-listener acceptance test.

| Option | Separate process | Memory / file footprint | Transactions and queries | Crash safety | Implementation complexity |
|---|---|---|---|---|---|
| [SQLite via `modernc.org/sqlite`](https://pkg.go.dev/modernc.org/sqlite) | No; CGO-free | In-process page cache; one DB plus active WAL/shared-memory sidecars; data need not fit in RAM | ACID across tables, SQL filters/order/joins, unique constraints, FKs and engine-maintained secondary indexes | WAL recovery and `synchronous=FULL` on supported local filesystems | Low: migrations, short transactions, backups and checkpoint monitoring |
| [bbolt](https://github.com/etcd-io/bbolt) | No; pure Go | One memory-mapped data file; old pages can grow the file until reused or compacted | ACID across buckets; one writer, ordered key scans; secondary indexes and joins implemented by the app | Synced copy-on-write commits with normal sync enabled | Medium/high: versioned keys, custom indexes and scan/query code |
| JSON files | No | Small at rest for tiny inputs; snapshots typically materialize in RAM and rewrite the whole file on update | No built-in multi-key transaction or concurrent-write coordination, secondary indexes, or efficient filters/order | In-place writes can truncate/corrupt; locking plus temp file, fsync and atomic rename can protect one snapshot but do not make separate files transactional | Low for static data; high for correct mutable state |
| [Redis](https://redis.io/docs/latest/develop/using-commands/transactions/) / [Valkey](https://valkey.io/topics/transactions/) | Yes; separate server | RAM-first dataset, daemon overhead, optional RDB/AOF files | Isolated command batches/scripts and sorted sets; app-managed query structures, no general rollback of already executed commands | Depends on persistence/fsync policy and recovery configuration | Extra service plus custom indexes and durability ops; outside the runtime boundary |

- **Hybrid:** SQLite holds durable identities, catalog metadata, votes, promotions, likes, reactions, durable moderation and audit records, and the event outbox. The in-memory hot queue, timers, counters and expiring request buckets are bounded, disposable projections rebuilt from committed state or deliberately reset on restart; rate limiters are volatile and a restart clears them. No in-memory vote or promotion can supersede the database transaction.
- **JSON is a representation, not a mutable store here.** Reserve large JSON blobs for derived waveform peaks and beat grids, separate from indexed columns and only loaded on demand; small bounded JSON fields can carry opaque event payloads and scores. Votes, queue promotion, likes and moderation/audit records involve multiple keys, concurrent input, ordering or expiry. File-based JSON would need whole-file rewrites or a custom journal, locking, recovery and indexes. Even without full accounts, pseudonymous device IDs, votes, likes, reactions and rate-limit keys still carry identity and benefit from indexed lookup and transactional updates where persisted.
- **Owner-mandated KV fallback:** choose bbolt. Maintain and update per-round/per-user vote, expiry, track/artist/album recency, reaction and event-sequence indexes within the same write transaction as primary records. Add explicit referential checks, schema migrations, deterministic index rebuilds, cleanup/compaction and a tested backup/restore path.

## Data model

SQLite schema below is the initial migration. Text IDs are opaque random identifiers except fixed `station.id=1`; timestamps are UTC Unix milliseconds, audio positions use integer samples. `*_json` objects have application schema validation and bounded sizes. All FKs active per connection. Cross-table invariants (one current slot, entry belongs to requested round, per-user caps, stage and timing transitions) are enforced in the writer transaction and race-tested.

```sql
CREATE TABLE users (
  id TEXT PRIMARY KEY, principal TEXT NOT NULL UNIQUE, display_name TEXT NOT NULL,
  role TEXT NOT NULL CHECK(role IN ('listener','moderator','admin')),
  banned_at_ms INTEGER, muted_until_ms INTEGER, created_at_ms INTEGER NOT NULL
) STRICT;
CREATE TABLE invites (
  id TEXT PRIMARY KEY, token_hash BLOB NOT NULL UNIQUE,
  kind TEXT NOT NULL CHECK(kind IN ('member','device')),
  role TEXT NOT NULL CHECK(role IN ('listener','moderator','admin')),
  created_by TEXT REFERENCES users(id), bound_user_id TEXT REFERENCES users(id),
  created_at_ms INTEGER NOT NULL, expires_at_ms INTEGER NOT NULL,
  redeemed_at_ms INTEGER, redeemed_by TEXT REFERENCES users(id),
  revoked_at_ms INTEGER, attempts INTEGER NOT NULL DEFAULT 0 CHECK(attempts >= 0),
  CHECK(kind <> 'device' OR bound_user_id IS NOT NULL)
) STRICT;
CREATE INDEX invites_bound_user ON invites(bound_user_id);
CREATE TABLE sessions (
  id TEXT PRIMARY KEY, token_hash BLOB NOT NULL UNIQUE,
  user_id TEXT NOT NULL REFERENCES users(id),
  invite_id TEXT REFERENCES invites(id) ON DELETE SET NULL,
  csrf_hash BLOB NOT NULL, device_label TEXT,
  auth_source TEXT NOT NULL CHECK(auth_source IN ('invite','device','proxy')),
  expires_at_ms INTEGER NOT NULL, last_seen_ms INTEGER NOT NULL
) STRICT;
CREATE INDEX sessions_user ON sessions(user_id);

CREATE TABLE tracks (
  id TEXT PRIMARY KEY, jellyfin_id TEXT NOT NULL UNIQUE, source_id TEXT,
  catalog_revision TEXT NOT NULL, media_revision TEXT NOT NULL,
  title TEXT NOT NULL, album_key TEXT, album_name TEXT,
  artists_json TEXT NOT NULL, genres_json TEXT NOT NULL, image_json TEXT,
  runtime_ms INTEGER NOT NULL CHECK(runtime_ms > 0),
  catalog_active INTEGER NOT NULL CHECK(catalog_active IN (0,1)),
  missed_scans INTEGER NOT NULL DEFAULT 0, suppressed_at_ms INTEGER,
  retry_after_ms INTEGER, last_seen_ms INTEGER NOT NULL
) STRICT;
CREATE TABLE track_artists (
  track_id TEXT NOT NULL REFERENCES tracks(id) ON DELETE CASCADE,
  artist_key TEXT NOT NULL,
  role TEXT NOT NULL CHECK(role IN ('primary','featured','album','composer')),
  PRIMARY KEY(track_id,artist_key,role)
) STRICT;
CREATE INDEX track_artists_artist ON track_artists(artist_key,track_id);
CREATE TABLE track_genres (
  track_id TEXT NOT NULL REFERENCES tracks(id) ON DELETE CASCADE,
  genre_key TEXT NOT NULL,
  weight REAL NOT NULL DEFAULT 1 CHECK(weight > 0 AND weight <= 1),
  PRIMARY KEY(track_id,genre_key)
) STRICT;
CREATE INDEX track_genres_genre ON track_genres(genre_key,track_id);
CREATE TABLE renditions (
  track_id TEXT NOT NULL REFERENCES tracks(id),
  media_revision TEXT NOT NULL, profile TEXT NOT NULL,
  profile_version INTEGER NOT NULL, object_key TEXT NOT NULL UNIQUE,
  sample_count INTEGER NOT NULL CHECK(sample_count > 0), bytes INTEGER NOT NULL CHECK(bytes > 0),
  last_access_ms INTEGER NOT NULL,
  PRIMARY KEY(track_id,media_revision,profile,profile_version)
) STRICT;
CREATE INDEX renditions_prune ON renditions(last_access_ms);
CREATE TABLE shows (
  id TEXT PRIMARY KEY, label TEXT NOT NULL, schedule_json TEXT NOT NULL,
  revision INTEGER NOT NULL
) STRICT;
CREATE TABLE station (
  id INTEGER PRIMARY KEY CHECK(id=1), epoch TEXT NOT NULL,
  install_id TEXT NOT NULL UNIQUE, epoch_start_ms INTEGER NOT NULL,
  config_rev INTEGER NOT NULL
) STRICT;
CREATE TABLE rounds (
  id TEXT PRIMARY KEY, epoch TEXT NOT NULL, opened_at_ms INTEGER NOT NULL,
  cutoff_sample INTEGER NOT NULL CHECK(cutoff_sample > 0),
  cutoff_at_ms INTEGER NOT NULL CHECK(cutoff_at_ms > opened_at_ms),
  closed_at_ms INTEGER, block_id TEXT REFERENCES shows(id),
  algorithm_version INTEGER NOT NULL, details_json TEXT NOT NULL
) STRICT;
CREATE UNIQUE INDEX one_open_round ON rounds((1)) WHERE closed_at_ms IS NULL;
CREATE TABLE entries (
  id TEXT PRIMARY KEY, round_id TEXT NOT NULL REFERENCES rounds(id) ON DELETE CASCADE,
  track_id TEXT NOT NULL REFERENCES tracks(id), rank INTEGER NOT NULL CHECK(rank BETWEEN 1 AND 10),
  score REAL NOT NULL CHECK(score BETWEEN 0 AND 1),
  reason_json TEXT NOT NULL, invalidated_at_ms INTEGER,
  revision INTEGER NOT NULL DEFAULT 0,
  UNIQUE(round_id,track_id), UNIQUE(round_id,rank)
) STRICT;
CREATE TABLE votes (
  entry_id TEXT NOT NULL REFERENCES entries(id) ON DELETE CASCADE,
  user_id TEXT NOT NULL REFERENCES users(id), first_cast_ms INTEGER NOT NULL,
  expires_at_ms INTEGER NOT NULL, withdrawn_at_ms INTEGER, invalidated_at_ms INTEGER,
  PRIMARY KEY(entry_id,user_id)
) STRICT;
CREATE INDEX votes_user ON votes(user_id,entry_id);
CREATE TABLE slots (
  id TEXT PRIMARY KEY, epoch TEXT NOT NULL, start_sample INTEGER NOT NULL CHECK(start_sample >= 0),
  end_sample INTEGER NOT NULL CHECK(end_sample > start_sample),
  start_at_ms INTEGER NOT NULL, track_id TEXT REFERENCES tracks(id),
  entry_id TEXT REFERENCES entries(id) ON DELETE SET NULL,
  media_revision TEXT, state TEXT NOT NULL CHECK(state IN ('planned','playing','ended','aborted')),
  decision_json TEXT NOT NULL, UNIQUE(epoch,start_sample)
) STRICT;
CREATE UNIQUE INDEX one_playing_slot ON slots((1)) WHERE state='playing';
CREATE UNIQUE INDEX one_planned_slot ON slots((1)) WHERE state='planned';
CREATE INDEX slots_recent ON slots(start_at_ms);
CREATE INDEX slots_track ON slots(track_id,start_at_ms);
CREATE TABLE likes (
  user_id TEXT NOT NULL REFERENCES users(id), track_id TEXT NOT NULL REFERENCES tracks(id),
  created_at_ms INTEGER NOT NULL, withdrawn_at_ms INTEGER,
  first_credited_at_ms INTEGER, PRIMARY KEY(user_id,track_id)
) STRICT;
CREATE TABLE reactions (
  slot_id TEXT NOT NULL REFERENCES slots(id) ON DELETE CASCADE,
  user_id TEXT NOT NULL REFERENCES users(id),
  kind TEXT NOT NULL CHECK(kind IN ('fire','heart','dance','wow')),
  cue_sample INTEGER NOT NULL, at_ms INTEGER NOT NULL, hidden_at_ms INTEGER,
  PRIMARY KEY(slot_id,user_id,kind)
) STRICT;
CREATE TABLE feedback (
  slot_id TEXT NOT NULL REFERENCES slots(id) ON DELETE CASCADE,
  user_id TEXT NOT NULL REFERENCES users(id),
  handle_id TEXT NOT NULL,
  heard_ms INTEGER NOT NULL DEFAULT 0 CHECK(heard_ms >= 0),
  joined_early INTEGER NOT NULL CHECK(joined_early IN (0,1)),
  completed INTEGER NOT NULL DEFAULT 0 CHECK(completed IN (0,1)),
  skipped INTEGER NOT NULL DEFAULT 0 CHECK(skipped IN (0,1)),
  last_seq INTEGER NOT NULL DEFAULT 0 CHECK(last_seq >= 0),
  last_position_ms INTEGER NOT NULL DEFAULT 0 CHECK(last_position_ms >= 0),
  last_heartbeat_at_ms INTEGER CHECK(last_heartbeat_at_ms >= 0),
  signal REAL CHECK(signal BETWEEN -1 AND 1), finalized_at_ms INTEGER,
  PRIMARY KEY(slot_id,user_id)
) STRICT;
CREATE TABLE affinity (
  kind TEXT NOT NULL CHECK(kind IN ('track','genre')), key TEXT NOT NULL,
  value REAL NOT NULL CHECK(value BETWEEN -1 AND 1),
  effective_n REAL NOT NULL CHECK(effective_n >= 0), calculated_at_ms INTEGER NOT NULL,
  PRIMARY KEY(kind,key)
) STRICT;
CREATE TABLE analysis (
  track_id TEXT NOT NULL REFERENCES tracks(id), media_revision TEXT NOT NULL,
  algorithm_version INTEGER NOT NULL, duration_ms INTEGER NOT NULL CHECK(duration_ms > 0),
  peaks_json TEXT NOT NULL, bpm REAL, beats_json TEXT,
  confidence REAL CHECK(confidence BETWEEN 0 AND 1),
  PRIMARY KEY(track_id,media_revision,algorithm_version)
) STRICT;
CREATE TABLE events (
  seq INTEGER PRIMARY KEY AUTOINCREMENT, epoch TEXT NOT NULL, type TEXT NOT NULL,
  data_json TEXT NOT NULL, at_ms INTEGER NOT NULL
) STRICT;
CREATE TABLE audit (
  id INTEGER PRIMARY KEY, actor_id TEXT REFERENCES users(id),
  action TEXT NOT NULL, target TEXT, at_ms INTEGER NOT NULL, detail_json TEXT NOT NULL
) STRICT;
```

The vote aggregate is defined once: at initial cast or a recast after withdrawal, `expires_at_ms=min(now_epoch_ms+1200000, cutoff_at_ms+1)`, with `first_cast_ms` fixed at the first cast, and a vote is active when `invalidated_at_ms IS NULL AND withdrawn_at_ms IS NULL AND expires_at_ms > now_epoch_ms`, where `now_epoch_ms` is epoch-anchored server time. The same predicate drives SSE totals and promotion. `entries.revision` starts at 0 and increments in the same writer transaction as any change to that entry's score, vote aggregate or eligibility; the vote API and `vote.changed` event expose it, and clients discard older revisions. Round closure sets `votes.invalidated_at_ms` and does not delete rows. `feedback` upserts with `ON CONFLICT(slot_id,user_id) DO UPDATE`, uses `MAX` for `heard_ms`, `completed`, `joined_early` and `skipped`, and rejects sequence regressions, handle/slot/user/epoch mismatches and stale delivery. `track_artists` and `track_genres` are authoritative for affinity, recency and genre weighting; the JSON columns are bounded display caches. Audio cache identity is installation, `media_revision`, profile and `profile_version`; `catalog_revision` invalidates metadata and artwork only. `likes` keeps a withdrawal marker and `first_credited_at_ms`, so unlike/re-like cannot re-earn the 7-day credit early. `events.seq` is AUTOINCREMENT and scoped by epoch; restore may reuse an integer only under a new epoch, never an existing `(epoch,seq)`.

Use WAL, `foreign_keys=ON`, `synchronous=FULL`, 2 s busy timeout per connection, and short transactions. Snapshot + event cursor read in the same SQLite transaction. Event seq is never reused within an epoch; restored snapshots rotate epoch before emitting. Keep event replay ≤15 min / 4,096 rows; raw feedback/reactions 60 d, votes/round data 7 d after close, play history 90 d, audit 90 d, and likes until withdrawn or account removal. Prune in bounded batches, including superseded `renditions`/`analysis` revisions after their replacement is published; cleanup of parents only after dependent rows or agreed FK actions. Admin bans retain pseudonymous moderation evidence, but account deletion purges voter/telemetry details and rebuilds affinity. Files are disposable caches, not authoritative DB state.

## HTTP API and SSE

All public application routes same origin. Admin API routes are served only on the owner-only control socket (`unix:` with `0600`), never through public Caddy or the TCP admin listener. Versioned JSON errors `{error:{code,message,retryAfterMs?}}`, ≤16 KiB write bodies and exact content types. UUID-like IDs are opaque to browser. `401` absent/expired, `403` non-member, `409` stale/closed, `422` invalid payload, `429` limits, `503` DB/clock unavailable. Auth failures on media endpoints return plain status (no login HTML).

| Method and path | Contract |
|---|---|
| `POST /api/v1/invites/redeem`, `POST /api/v1/logout` | Redeem a member or device invitation via JSON body. Member redeem creates the user and consumes the invite in one transaction; device redeem attaches a session to `bound_user_id` without creating a user and uses that user's current role, ignoring the invite's stored role. Failed attempts increment `invites.attempts`; over the cap the invite is revoked. Logout revokes the session. Proxy mode exchanges verified identity only after membership check. |
| `POST /api/auth/caddy` | Forward-auth identity exchange for the configured Caddy/Tinyauth ingress only; validates exact Origin, trusted proxy peer and namespace, then returns 204 with the radio session or 401/403. Not a public signup route. |
| `GET /api/v1/state` | Epoch, UTC `serverTimeMs`, clock origin, current/recent program slots, next round with `cutoff_sample`/`cutoff_at_ms` and entries with revision, public vote counts, caller's votes/likes, clock status, capacities, CSRF token, and event cursor. |
| `GET /api/v1/time` | `serverTimeMs`, `epoch`, `liveSample`; no cache. |
| `POST /api/v1/playback`, `GET /api/v1/playback/{handle}` | Negotiate ordered transport capabilities and return the selected transport, URL, epoch, live clock anchor, `start_sample`/`priming_samples` for AAC and 9–10 s target delay. Fetch owner-only handle status and MP3 `target_sample`/`first_frame_sample`/`audible_start_sample`/`priming_samples`; the same session may reclaim the handle within 15 s. URLs are session-bound, not bearer auth. |
| `GET /live/{epoch}/aac.m3u8`, `GET /live/{epoch}/aac/{segment}.aac`, `GET /live/{epoch}/mp3/{handle}` | Authenticated audio, content types `application/vnd.apple.mpegurl`, `audio/aac`, `audio/mpeg`; never shared-cache. AAC URLs are cookie-authenticated, epoch/sequence immutable, non-shareable and counted against a per-session HLS lease; MP3 handles use claim/TTL and reclaim. Old epoch `410`, future/unavailable segment `404`, temporary warm-up `503`. No playlist DVR access beyond the capped ring. |
| `PUT`, `DELETE /api/v1/entries/{entryId}/vote` | Apply/remove vote; return current caller ballot, active vote total and `entries.revision`; idempotent. Expired vote → 409 `vote_expired`. |
| `PUT`, `DELETE /api/v1/tracks/{trackId}/like` | Durable like state; DELETE sets `withdrawn_at_ms`, PUT reactivates and preserves `first_credited_at_ms`; idempotent, known live/recent track only. |
| `POST /api/v1/slots/{slotId}/reactions` | Enum reaction, validated sample cue (clamped to heard slot and recent window), one per kind/slot, batched SSE. A post after `hidden_at_ms` returns 409 `reaction_hidden` and stays hidden. |
| `POST /api/v1/slots/{slotId}/feedback` | Heartbeats every 15 s while playing with client playback handle, monotonic sequence and position, explicit `skip`/end. The writer validates handle/slot/user/epoch, uses server receive time for `last_heartbeat_at_ms`, upserts with monotonic `MAX` counters, and rejects sequence regressions and delivery older than 45 s. `last_seq` is scoped to slot/user; a reconnecting handle resumes above the server-returned value. Never manufacture elapsed listening. Playback capability handshake issues a tracking handle for AAC as well. |
| `GET /api/v1/tracks/{trackId}/art`, `.../analysis` | Authenticated active/recent item only; approved ID-based image lookup, `catalog_revision`-scoped artwork, `media_revision`-scoped visual data, absent analysis returns 404. |
| `GET /api/v1/admin/users`, `GET /api/v1/admin/invites`, `GET /api/v1/admin/audit` | Paginated admin lists on the owner socket: users expose role/ban/mute and session IDs; invites expose kind/role/bound user/expiry/revocation/attempts; audit is append-only. |
| `POST /api/v1/admin/invites`, `DELETE /api/v1/admin/invites/{id}`, `PATCH /api/v1/admin/users/{id}`, `DELETE /api/v1/admin/users/{id}/sessions`, `PATCH /api/v1/admin/tracks/{id}`, `DELETE /api/v1/admin/slots/{slotId}/reactions/{userId}/{kind}`, `POST /api/v1/admin/catalog/refresh` | Issue member/device invites, revoke an invite and any device sessions it created, set role/ban/`muted_until_ms`, revoke all sessions for a user, block tracks, remove reactions, request a coalesced rescan. `radio invite --admin` through the owner-only socket may issue an admin invite at any time and is audited. Protect the last admin; moderators cannot grant roles or ban/mute admins. Suppressing the current track recomputes the open round's cutoff in the same writer transaction, cuts future frames on the next common alignment boundary, and starts bed or a validated spare; if the new cutoff is already past, that transaction closes the round and promotes the leader or frozen fallback. Bytes already buffered cannot be recalled. |
| `GET /api/v1/events` | SSE, cookie-auth, initial cursor from `state` (`after=<epoch>:<seq>`), `Last-Event-ID` takes precedence on reconnect. |
| `GET /healthz`, `/readyz`, `/metrics` | Internal listener only, minimal liveness/readiness and Prometheus text metrics. |

SSE uses `Content-Type: text/event-stream`, `id: <epoch>:<seq>`, and named `program.changed`, `queue.changed` (whole structural list), `vote.changed` (entry count and revision), `reaction.batch` (anonymous counts and latest cue sample, capped 4 flushes/s), `station.status` and `reset` events. Event bodies `{epoch,seq,serverTimeMs,data}` and event-specific stable IDs. Persist broadcast events in the same transaction as durable changes; one publisher owns the outbox lock and a bounded ring. A subscriber registers first, then the publisher replays committed events with `seq > watermark` under that lock into the connection, and the client dedupes `(epoch,seq)`. Expiry is a single-writer sweep that updates vote aggregates and inserts `vote.changed` in the same transaction, only for the open round. The promotion transaction inserts the final `vote.changed` with frozen totals and `queue.changed` before `program.changed`. Out-of-range/epoch-mismatch cursor sends `reset`; client refetches state before reopening. Heartbeat comment 15 s, bounded 32-event per-connection tail and 2 s write deadline; disconnect slow readers and recover by replay. Medium-lifetime SSE/MP3 sessions recheck app session revocation at least every 15 s, and cancel immediately on an in-process ban/logout; HLS checks every request. During a DB outage HLS fails closed with 503 on the next request, while SSE/MP3 may continue on the last authorized check for at most 15 s and then stop; bytes already buffered cannot be recalled. Do not send usernames or other users' likes/votes in public room payloads.

## UI, PWA and visualizer

- Full-bleed “Now playing”: artwork fills viewport/canvas, restrained gradient contrast overlay and centered controls; no fixed header/footer. Main controls play/pause-local, go live if behind, mute/volume where supported, like, reactions, queue. Guest invite screen separate. Mobile bottom sheet for queue with vote totals, own active state, cap and countdown; desktop side sheet, keyboard-accessible and dismissible. Locked track is labeled “Next”; avoid implying the other nine are a confirmed order. Now-playing title, album, artist, art, time-in-track/live status; fallback art generated in radio's palette. Ensure reduced motion, accessible contrast/focus, screen reader announcements only for discrete status changes, and adjustable animation independent of audio.
- Installable web manifest, standalone icon/theme, shell-only service worker. Network-only session, artwork, API, invite and media routes; no personalized offline cache. Offline screen reconnects without claiming cached live music. Use explicit user gesture to start. Media Session metadata follows audible track; play/pause and leave-live actions where supported, no seek/next/previous. Keep one media element mounted; renegotiate only on controlled recovery. Screen lock and background suspend are test gates, not PWA promises.
- Default visual: same-origin Web Audio analyser for actual amplitude bands when the current player/runtime reliably supports the audio graph; create/resume only on user gesture, avoid rerouting the element if that breaks background or DRM/platform paths, and stop animation in hidden tabs. A subtle static artwork treatment is the default fallback; do not fake a beat grid. Align incoming reaction cue to local audible playhead, or display immediately if already heard and recent; suppress late animations and allow reduced motion.
- Optional precomputation, **no runtime FFmpeg**: offline operator tooling may decode authorized source audio to mono 11,025 Hz PCM with its own FFmpeg. Implement the algorithm in Go (`radio analyze-pcm`) over supplied PCM: 20 ms peak buckets, 1,024-sample Hann STFT/256-hop positive spectral flux, local adaptive onset threshold, autocorrelation over 60–200 BPM and phase alignment; only publish beats above a calibrated confidence threshold, otherwise peaks only. `radio import-analysis` validates track ID, current `media_revision`, duration tolerance, strictly increasing timestamps and limits (analysis ≤128 KiB/track). Store peak bytes as a base64 JSON string and beats as a JSON array of delta milliseconds, keyed by `media_revision` and algorithm version. Define an offline input manifest of radio ID, source media revision, declared PCM format and duration; offline decode never alters or replaces Jellyfin sources. Ship only importer/optional PCM processor in the radio binary, no media fetching in import; refresh visuals on source change. Test against both encoder paths' observed priming and keep the static/Web Audio fallback when mapping is unavailable.

## Security and access

- **Credential conflict and release gate:** Jellyfin native server API keys are **administrator credentials** in the [server authentication handler](https://github.com/jellyfin/jellyfin/blob/master/Jellyfin.Api/Auth/CustomAuthenticationHandler.cs); no native read-only API-key scope was verified. The radio is read-only by route and method; this does not make a leaked key read-only. Preferred strict mode: use a long-lived access token for a dedicated non-admin Jellyfin user restricted to the Music library, no delete/download/admin permissions where stream access allows; validate catalog/cover/normalization, forbidden write calls using disposable fixtures and policy review before calling it scoped. Treat that token as a credential rather than a native server-generated API key. Provision it once and out-of-band: create the dedicated Jellyfin user, set its Music-library permissions, authenticate once outside the radio to mint the token, and place only the token and user ID in the radio secret file. The radio never receives or stores the password. Rotate by minting a new token and atomically replacing the secret plus reload/restart; revoke by removing the Jellyfin session/device or changing that user's password, then confirm 401 handling pauses upstream jobs. Document the exact installed-version Jellyfin UI path and test revocation. If strict use of a Jellyfin-issued API key is mandatory, obtain owner approval of admin-key residual risk or provide a Jellyfin-side read-only gateway with short allowlisted methods/paths/library and a credential that cannot connect directly as admin. The gateway would change the standalone dependency contract; do not make it required by default. No public or shared deployment until the owner accepts/settles this point.
- Private/invite-first. Default listen loopback, no public binding or signup. `radio invite --admin` through the local owner-only control socket is allowed at any time, including lost-admin recovery, and is audited; it creates an admin member invite rather than assuming empty membership. Issue ≥128-bit one-use codes with 24 h TTL and show only once. Use `radio invite` CLI *via a local owner-only control socket while server runs*, or offline under the data lock. Invite links carry the code in URL fragment; redeemer posts code via HTTPS after stripping the fragment; no query leakage. Member redeem creates the user and consumes the invite in one transaction; device redeem attaches a session to `bound_user_id` without creating a user. Track `kind`, `role`, `bound_user_id`, `created_at_ms`, `revoked_at_ms` and failed attempts; over the attempt cap the invite is revoked. Generate a 256-bit opaque session token and derive its CSRF token with domain-separated HMAC-SHA-256 keyed by the session token; persist hashes only and rederive on authenticated state reads. Sessions record `device_label` and `auth_source`; refresh `last_seen_ms` at most once per 5 minutes. Cap session age (30 d absolute, 7 d idle), renew browser session only under auth, set `__Host-radio` `Secure; HttpOnly; SameSite=Lax; Path=/`. Support device addition and operator revocation per invite or per user. No embedded password DB.
- Homelab option: existing Tinyauth with optional upstream OIDC, `forward_auth` on identity exchange using `/api/auth/caddy`, copy `Remote-User` only if its stable, unique namespace is guaranteed by configured provider; store a namespace-qualified exact principal and reject unapproved IDs. Otherwise use standalone invites. Caddy strips all client identity headers before copying a verified identity into a radio-specific header; radio trusts it only on dedicated protected ingress (e.g. shared Unix socket with restricted perms or dedicated radio/Caddy network and allowlist, never the entire shared bridge). Bootstrap and session exchange require exact Origin, authenticated provider and local membership; rotate radio session, never derive roles from client headers. Use radio sessions for media/SSE, allow foreground re-auth on failure; document provider disable vs immediate app revocation and enforce a short ≤15 min Tinyauth-backed session with renewals through the auth exchange.
- Same-origin only, exact configured Origin plus CSRF header on all browser mutations except initial redeem/exchange which use Origin, JSON-only and rate limiting. No CORS wildcard. Enforce Host and trusted proxy validation; forwarded client IPs are honored only when the socket peer exactly matches `RADIO_TRUSTED_PROXY`, otherwise the peer address is used. HSTS on every HTTPS response from Caddy and from built-in TLS, restrictive CSP (`default-src 'self'`, `media-src 'self' blob:`, `connect-src 'self'`, `worker-src 'self' blob:` as needed, `frame-ancestors 'none'`, `base-uri 'none'`, `form-action 'self'`), `nosniff`, `Referrer-Policy: no-referrer`; hash/adjust inline assets at build. Escape catalog/user text, no arbitrarily rendered HTML. `Cache-Control: private, no-store` for personalized, event and audio responses; hash-named public UI assets only are immutable.
- Default per member: two simultaneous playback sessions (HLS lease or audio handle) and two SSE, 12 vote mutations/min, 12 likes/min, 6 reactions/min, 8 feedback/min/device, 5 playback negotiations/min (burst 3). IP limiter for unauthenticated exchange 5/min, general request burst sized for HLS reconnect. Global 200 audio playback handles and a separate 200 HLS lease budget; evict the oldest idle item within a budget before returning 429, never an entry actively delivering. Keep bounded in-memory limiters and TTL; rate limiters are volatile, while bans, mutes, invites and audit are durable. Count HLS by issued live handle/session lease and limit request bursts/concurrency, with an authenticated handle query or per-playback path preserved for all segment URIs served to that client; shared segment bytes and sequence remain canonical. Limit duplicate tabs and multi-IP abuse without trusting arbitrary forwarded IP headers. Only fixed emoji reactions, moderation ban/mute/remove with audit, no chat/uploads. A mute is time-bounded and blocks votes, likes, reactions and feedback, not listening; a ban revokes access. Admin routes are reachable only through the owner-only control socket, never public Caddy; avoid PII/token query strings and disable/strip access-log fields for private playback handles.

## Deployment, capacity, and operations

- **Portable systemd:** dedicated `radio` user, systemd `StateDirectory=radio`/`WorkingDirectory`, read-only binary, `NoNewPrivileges`, filesystem protections with only data directory writable, restart on failure with bounded delays, adequate file descriptors (`4096` starting point), graceful SIGTERM with a 15 s drain. `radio healthcheck` checks private management listen; `radio migrate` optional preflight. Standalone private listen via reverse proxy/Unix socket or built-in TLS via supplied cert/key, no automatic external service discovery. An internal plaintext listener must never be publicly published.
- **Homelab:** propose one Portainer stack/service `radio`, non-root pinned OCI digest, read-only root, `tmpfs` `/tmp`, persistent bind `/data/apps/radio` after mount/UUID verification; no host port. Caddy handles existing private LAN/WireGuard HTTPS gate on 443 only, private DNS for a proposed `radio` hostname subject to approval. Backend via private attachment; `/metrics`, `/healthz`, `/readyz` and `/api/v1/admin` excluded from public routes. Use existing private routing conventions, stream SSE/MP3 without compression or request buffers, finite normal route timeouts, no fixed short MP3/SSE cutoff at the proxy. Verify Caddy default immediate flush behavior for event stream/unknown-length responses, including disconnect propagation; avoid indiscriminate `flush_interval -1` because it changes upstream cancellation semantics. Pin application digest and explicitly exclude automatic replacement until migrations and restore policy are established. Production adoption updates the service runbook, architecture inventory, diagram outputs and checks, Notion and OpenViking through the repository workflow. This plan does not change any of them.
- **Backup:** `radio backup` while running creates a private consistent SQLite snapshot with `VACUUM INTO` (no bare copy of `radio.db` under WAL). Check integrity, fsync output/parent and atomically rename. Nightly, retain seven daily and four weekly encrypted backups on existing separate storage; secrets/config backed up separately with existing secret handling. Restore stopped into a new temp data path, validate DB, move into place retaining prior copy, strip restored sessions/revoke them, rotate epoch and rebuild caches. Back up before each migration; rollback binary plus compatible DB snapshot rather than attempting automatic destructive down-migration.

| Capacity item | Estimate, not benchmark |
|---|---|
| Audio egress | 50 × 160 kb/s = **8.0 Mb/s** payload, about **9–10 Mb/s** provisioned steady, allow 15 Mb/s for bursty playlist/audio/artwork. At continuous 50 listeners: **3.6 GB/h** payload (decimal). |
| HLS request rate | 50/2.09 ≈24 segment GET/s plus ~24–50 playlist polls/s depending on player; phase-aligned clients burst. Reuse segment bytes rather than remuxing per request. |
| Transcode supply | A four-minute uncached track needs two ~4.8 MB encodes, 9.6 MB total. Sustained cold library needs combined p95 ready time well below 240 s for this example; target AAC+MP3 p95 <60 s for representative four-minute tracks on the paired server, and measure with parallel Jellyfin video load and shortest accepted tracks. One serial job max; measure upstream cancellation and scratch space. A 90 s deadline is per rendition, not guarantee of ready-pair supply. |
| Live memory | ~65 s of 160 kb/s AAC plus MP3 ×2 ≈2.6 MB payload; budget 16 MiB ring incl. headers/indexes/overhead and bounded scratch, separate Go heap target ≤128 MiB RSS at 50. No full-track heap copies; validated cache files read in small batches. |
| Disk | 13 × 4-min × 40 KB/s ≈125 MB pinned pairs; 1 GiB rendition cache, 128 MiB art budget, DB/backup budget tracked separately. Before writing reserve scratch for one pair and enough live headroom; if pinned files exceed quota reduce visible queue rather than silently evicting promised READY entries. |
| Write load | 50/15 s ≈3.3 heartbeat observations/s; coalesce in RAM and write at most every 15 s or on end, losing recent *telemetry* on crash only. Vote/moderation writes are durable before acknowledging. |

### Failure modes and observability

| Failure | Behavior and signal |
|---|---|
| Jellyfin slow, restarting, rate-limited or offline | Keep current/ready bounded cache available; no pause in timeline. Capacity based, not time promised; after verified cache drains use bed. Retry jittered up to 60 s, honor `Retry-After`, one half-open probe; 401/403 logs credential status, pauses upstream jobs and retries slowly/on operator refresh. Confirmed 404 quarantines item; corrupt outputs quarantine per media revision and profile version. Prefetch scheduling advances only verified pairs. |
| Cold start/no Music/library invalid or no usable tracks | HTTP starts, emits `warming`/`no_catalog` and bed, no fake queue. Only readiness holds until an epoch playlist and at least one usable track are available. A temporary outage after successful startup remains ready if valid cached program/bed can serve, but reports degraded source health and alerts separately. |
| Process restart or backwards wall clock | Startup rotates epoch, aborts in-flight planned/playing slots and closes open rounds transactionally; retain cooldowns for actually started music, carry no votes, resume a new live program from validated cached material. Clients reset, buffering interrupted. Wall clock is for display; event expiry comparisons derive from epoch anchor while live. |
| Missing/corrupt file, quota, DB I/O or busy | Detect verified cache loss before commit or fall back at common boundary and emit degraded reason. Stop new cache writes before consuming reserved disk. DB outage fails closed for auth and new mutations: HLS checks every request and returns 503 while the DB is unavailable, while SSE/MP3 may use the last authorized check for at most 15 s and then stop. Do not claim committed changes. Liveness remains process-based; readiness fails on DB/clock failure. |
| Playout under-run or slow client | If fewer than 2 complete segments are ahead, switch to bed at the next 9,216-sample boundary; resume music only when more than 6 segments are ahead. Never stall or loop the timeline. HLS `404` reloads/rejoins; `410` resets the epoch and refetches state; native `stalled`/`waiting` reloads the playlist; MP3 reconnects by reusing the handle within its reclaim window, otherwise negotiates once. |
| Client wall/network drift, slow consumer, codec failure | Drop bounded consumers; retry same codec with bounded exponential delay, skip old live edge, fall back once on verified decode/capability issue. Re-auth if revoked. Consumers reconnect using the new epoch if needed. |

Structured logs with request/round/slot IDs, upstream route class/status/deadline, encoder observed profile and validated byte counts; no media paths, tokens, addresses or per-user metrics labels. Metrics: active audio/SSE by transport, bytes written, playout lateness, sample discontinuities, segment age and underruns, fallback starts and bed seconds, ready-candidate count and seconds of prepared material, Jellyfin latency/admission/failures, cache/disk, SQLite writer age/WAL, SSE reset counts, aggregate reconnects and opt-in player latency/skew distributions. Alert if bed >30 s when music expected, ready depth <2 for >60 s, no catalog sync for >45 min, disk >85%, unhealthy clock/writer, or repeated upstream auth failure. Readiness DB checks bounded/read-only; metrics endpoints internal and scraper optional.

## Testing and milestones

| Milestone | Exit criteria |
|---|---|
| 0. Source and packaging spike | Compile pinned pure-Go SQLite + embedded shell on Linux amd64/arm64; verify API shapes, modern auth, omitted-user mode, dedicated-user alternative, fixtures for each source type, `MediaSources` selection/`mediaSourceId`, and the exact normalization query. Run the matching-codec matrix from the Decision section and record `Content-Type`, headers, sample rate, channels, bitrate and sample count; document output bitrates/channels/priming, range and cancellation behavior, and effective permission boundary. Release blocked on source formats, a failed matching-codec contract without an approved transcode-forcing path, or unapproved credential risk. |
| 1. Audio core | Golden parsers for malformed ADTS/MP3, bounded tags/bit reservoir, frame duration/LCM, HLS ID3/PDT/PTS wrap and ring eviction. Parse the byte-exact manifest skeleton and reject version/sequence/PDT/EXTINF/ENDLIST violations. Instrument fixture seams with silence and synthetic audio markers, including first/last 250 ms and track boundaries; across at least 30 boundaries no transport gaps, p95 measurable codec-induced gap ≤150 ms on marker fixtures and no unexpected audible clipping in listening review. Verify matching-codec stream-copy outputs either meet the strict contract or are rejected/quarantined, and that MP3 join anchors/preroll are reported correctly. If trim fails review, revise slot alignment before exposing both variants. Verify each transcode occurs once per tuple and reconnect never triggers upstream work. Inject stale files, upstream 302/401/404/5xx and mid-body EOF, kill mid-write/mid-transition and verify recovery. |
| 2. Live UI and compatibility | Real iOS Safari/PWA, Android Chrome, and desktop Safari/Chrome/Firefox on at least Linux plus one OS-backed AAC decoder. Test MP3 fallback including Linux AAC denial, p95 inter-client skew ≤3 s across native AAC HLS, hls.js AAC HLS and MP3 on the same delayed cursor, p95 cold Play-to-audio ≤8 s on a warm station and known test link, screen lock/background/return, autoplay denial and proxy disconnect. Test the manifest skeleton on Safari/hls.js, playlist reload behavior, under-run-to-bed and resume-above-six-segments recovery. Use independent captured marker/audio evidence in addition to telemetry; browser mocks do not pass sound or lock-screen gates. |
| 3. Queue and adaptive logic | Fake-clock/property tests for vote idempotency, caps, decay, single vote > all zero, ties, vote versus cutoff, withdraw/recast, `vote_expired`, the `expires_at_ms` clamp and predicate parity across SSE totals and promotion; slot suppression at 10 s, 20 s and 1 s before cutoff (including closure with `winner_reason='moderation'` or `'forced'`), short-slot rejection or bed wrap, and rejection of a planned start already past. Feedback upsert tests for monotonic `MAX` counters, sequence regression, stale delivery and handle/slot/user/epoch mismatch. Invite tests for member/device redeem, role and bound user, attempt cap, admin invite through the owner socket, lost-admin recovery, invite/session revocation and no user creation on device link. Test SSE register-first replay/dedupe/reset, unlike/re-like credit, `entries.revision`, scoped identity, mute/ban/revocation, and direct-Jellyfin header/route leakage. Validate schema migration from an empty DB and from a prior fixture. |
| 4. Homelab acceptance | 50 mixed clients for 2 h with churn, shaped links, concurrent Jellyfin work, zero listeners then rapid join, proxy TLS smoke, data-volume ownership, backup/restore and credential rotation. Include 50 clients × 2 audio handles plus reconnect churn against the 200-handle and 200-HLS-lease budgets, and verify oldest-idle eviction never drops an actively delivering entry while transcodes remain flat. Record measured CPU/RSS/audio latency/skew and compare with the estimates. Accept only with no transcode scaling with listeners and clean privacy/reliability probes. |
| 5. Optional visual analysis | Offline import writes versioned peaks/beat grids, invalidates by `media_revision` and passes BPM/offset fixtures and reduced-motion UX; deployment remains single binary without FFmpeg. Opus requires separate go/no-go. |

## Open decisions

1. **Owner decision:** permit a dedicated user's Jellyfin access token in place of a native API key, expressly accept the administrator-key risk, or change the upstream contract to a restricted gateway. The software's GET-only behavior alone is insufficient.
2. **Owner/configuration:** Homelab access via standalone invites or existing Tinyauth/OIDC, exact hostname/private scope, selected Jellyfin Music root and show genre mapping. Defaults above are implementable; catalog diversity and genres remain assumptions.
3. **Measured gates:** finalize native Safari mapping, joint AAC/MP3 trim/pacing, and very-small-library behavior after observed acceptance. If multi-format skew fails, fix delivery or bring the concrete tradeoff back; do not silently claim sync or disable the fallback.
4. **Audio contract:** if the matching-codec matrix shows Jellyfin stream-copy outside the strict 44.1 kHz/stereo/160 kb/s contract, approve a Jellyfin transcode profile or narrow gateway, or revisit the FFmpeg boundary; do not silently accept variable sample rates or channel layouts.

## Validation & cross-question

| Hard question | Answer and change following self-critique |
|---|---|
| **1. Are the advertised codecs literally a single encode, and can `/universal` guarantee them?** | No single bitstream can be AAC and MP3 simultaneously. The implementation serializes the two encodes per cold track and shares each result. Replaced explicit `/stream.{container}` normalization with the live-proven `/universal` route, removed two undocumented probe knobs from production parameters, and added strict frame/profile admission, deterministic source selection and a matching-codec admission gate. |
| **2. If AAC and MP3 have different frame/priming lengths, do listeners still hear the same station?** | A shared sample clock, a delayed playlist edge and common slot boundaries align the program; codec priming and browser buffering prevent sample-locked playback. Added 9,216-sample alignment, priming measurements, clear limits on trim/gap claims, a deterministic 9–10 s HLS/MP3 delay, and audible-playhead metadata. Raw MP3 joins can still have decoder startup artifacts; cross-transport skew remains a release test. |
| **3. What if one vote arrives during promotion or selects a slow track?** | Only prepared pairs are votable, and one transaction owns closure, winner and event. Exactly one valid vote wins over zero. Added sample-based cutoff checks and cutoff-at recomputation for shortened slots, a single active-vote predicate, replayable outbox, first-cast preservation, frozen fallback order, and an embedded bed rather than waiting on upstream I/O. |
| **4. Can the service actually have a read-only native Jellyfin API key with only URL and key?** | No supported read-only native key was found. The plan distinguishes app behavior from credential privilege and now gates deployment on credential choice. Dedicated user token permission granularity/streaming must be tested; a gateway changes the dependency contract. |
| **5. What survives upstream failure, client overload and a radio crash?** | Bounded prepared pairs and then an embedded bed cover upstream unavailability; slow consumers are disconnected. A crash starts a new epoch, preserving durable votes/decisions as history, not acting on old ballots. Added explicit readiness vs degraded-source status, disk limits, event-reset semantics and DB-consistent restore. |

**Review pass:** a second consistency review found and fixed these issues: one active-vote predicate with `cutoff_at_ms`; cutoff recomputation on shortened slots; REAL entry scores with revision; feedback identity/sequence fields; 200 audio handles plus a separate HLS lease budget; invite kinds and session revocation; publisher-first SSE replay and expiry/promotion event ordering; normalized artist/genre tables; artwork header limits; admin-socket and IP-trust rules; the 30 s slot floor; separate catalog/media revisions and `profile_version`; like credit timestamp; AUTOINCREMENT event sequence with epoch-scoped restore; volatile rate limiters with durable moderation/audit; HLS-versus-SSE DB-outage behavior; missing routes, mute and session fields; CSP/HSTS; and Jellyfin token provisioning. Intentionally left open: the owner credential choice, Jellyfin token scope/revocation verification on the installed version, Tinyauth versus invites and exact deployment values, whether acceptance keeps the stated HLS/SSE outage asymmetry or adds an auth cache, and the measured codec/skew gates. No new benchmarks or measurements were added.

**Audio review pass:** incorporated the delayed playlist-edge model and hls.js seconds-based latency settings, matching-codec stream-copy gate, deterministic `MediaSources` selection, byte-exact AAC manifest skeleton, AAC/MP3 URL and handle lifecycles, MP3 join anchors and priming reporting, under-run recovery, EXIF/alpha artwork handling, and link-only V1 on-demand. The matching-codec matrix and Jellyfin transcode-forcing path remain release gates; this edit ran no audio or browser benchmark.

**Validation performed:** inspected the official stable spec and mechanically matched the proposed catalog, image and normalization query names; checked supplemental controller/auth source and library docs; incorporated the live ADTS/MP3 and 256 kb/s evidence from the planning probe. Executed the original and revised DDL against in-memory SQLite 3.46.1: integrity, foreign-key checks and the one-open-round guard passed. Independently checked codec frame alignment arithmetic. The source fetch at a guessed `v12.4.0` tag returned 404; supplemental master source is not a version-pinned runtime guarantee. No production calls, app implementation, deployment, or device/audio tests were performed in this planning task. Capacity numbers are arithmetic estimates; thresholds are acceptance criteria.

**Unresolved/unverified:** revised `/universal` parameters and API-key-only access across matched/mono/multichannel inputs; matching-codec stream-copy behavior and the Jellyfin-side transcode-forcing path; scoped non-admin token permissions and stream behavior; encoder delay/tail distribution and actual clean joins; MP3 reservoir recovery, join anchoring and browser clock mapping, especially native Safari background and reconnect; native Safari versus hls.js delayed-edge behavior; Jellyfin cancellation and headroom under competing transcodes; upstream Opus output/container and playback viability; whether the actual catalog can sustain ten simultaneous eligible ready tracks. Failure of audio, alignment or credential gates requires resolving the issue before release.

## Appendix: configuration reference

Flags override env; secret file overrides raw secret only when explicitly selected (fail startup if both are set); startup validates scheme, path, ranges, mounts/permissions, timezone and TLS/identity consistency. All file paths local or operator-provisioned. Defaults are proposed, not observed runtime configuration.

| Environment | Flag | Default / purpose |
|---|---|---|
| `RADIO_LISTEN` | `--listen` | `127.0.0.1:8080`; internal app TCP or `unix:/path` |
| `RADIO_ADMIN_LISTEN` | `--admin-listen` | `127.0.0.1:9090`; metrics, health and readiness only; owner CLI/admin control uses a separate `0600` socket in data dir |
| `RADIO_PUBLIC_ORIGIN` | `--public-origin` | Required exact HTTPS origin for cookie/CSRF and player URLs |
| `RADIO_TLS_CERT_FILE`, `RADIO_TLS_KEY_FILE` | `--tls-cert-file`, `--tls-key-file` | Unset behind trusted edge; both required for direct TLS |
| `RADIO_DATA_DIR` | `--data-dir` | `./data`; `/data/apps/radio` host bind for Homelab |
| `RADIO_JELLYFIN_URL` | `--jellyfin-url` | Required; HTTPS or explicit operator opt-in for trusted private HTTP |
| `RADIO_JELLYFIN_ALLOW_HTTP` | `--jellyfin-allow-http` | `false`, requires explicit true for plaintext |
| `RADIO_JELLYFIN_API_KEY_FILE` / `RADIO_JELLYFIN_API_KEY` | `--jellyfin-api-key-file` | Required credential from one source; file preferred; dedicated user token subject to acceptance above. No raw secret flag. |
| `RADIO_JELLYFIN_USER_ID` | `--jellyfin-user-id` | Unset for key mode; required with dedicated user token |
| `RADIO_JELLYFIN_LIBRARY_ID` | `--jellyfin-library-id` | Required unless all-Audio explicitly allowed |
| `RADIO_JELLYFIN_ALL_AUDIO` | `--jellyfin-all-audio` | `false`; mutually exclusive with library filter |
| `RADIO_JELLYFIN_CA_FILE` | `--jellyfin-ca-file` | Unset; optional private CA, no skip-verify |
| `RADIO_SYNC_INTERVAL` | `--sync-interval` | `15m`; timeout profile fixed at first release |
| `RADIO_AUTH_MODE` | `--auth-mode` | `invite`; optional `forward-auth` for approved proxy mode |
| `RADIO_TRUSTED_PROXY` / `RADIO_IDENTITY_NAMESPACE` | `--trusted-proxy` / `--identity-namespace` | Unset; exact proxy peer/socket for proxy mode and the only source allowed to supply forwarded client IPs; required identity namespace for proxy mode |
| `RADIO_SHOW_TZ` / `RADIO_SCHEDULE_FILE` | `--show-tz` / `--schedule-file` | `Asia/Kolkata`; unset uses embedded blocks; optional bounded JSON for genres, weights, aliases and wall-time ranges |
| `RADIO_AUDIO_CACHE_MIB` / `RADIO_ART_CACHE_MIB` | `--audio-cache-mib` / `--art-cache-mib` | `1024` / `128` |
| `RADIO_MAX_PLAYBACK` / `RADIO_MAX_HLS_LEASES` / `RADIO_MAX_SSE` | `--max-playback` / `--max-hls-leases` / `--max-sse` | `200` / `200` / `150`; separate audio-handle and HLS-lease budgets, oldest-idle eviction, then 429 |
| `RADIO_LOG_LEVEL` | `--log-level` | `info`; debug also redacts |

Fixed initial protocol/profile settings: ten queue cards, two spares, 15 s cutoff before the next slot, 160 kb/s stereo AAC-LC and MP3 at 44.1 kHz, codec `profile_version=1`, no Opus advertised, one preparation worker, 12 delayed HLS segments with 4–5 withheld from encoder-live, 40 s post-eviction retention, hls.js `liveSyncDuration=0.75`/`liveMaxLatencyDuration=4.5`, and a 9–10 s shared delivery delay. Change protocol-affecting values via a versioned profile and epoch rollout, not per-client environment overrides.
