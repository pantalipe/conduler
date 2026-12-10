# conduler

Local scheduler for publishing short videos to Instagram Reels, YouTube Shorts and TikTok.

Companion project to [Rotman](../rotman) — Rotman generates the video, conduler schedules and publishes it.

## Requirements

- Python 3.8+
- No external dependencies (stdlib only)

## Getting started

### 1. Set credentials

Edit `config.py` or set environment variables before starting:

```
INSTAGRAM_APP_ID        INSTAGRAM_APP_SECRET
YOUTUBE_CLIENT_ID       YOUTUBE_CLIENT_SECRET
TIKTOK_CLIENT_KEY       TIKTOK_CLIENT_SECRET
```

### 2. Start the server

```bash
python main.py
```

Open: http://127.0.0.1:7071

### 3. Authenticate platforms

Go to the **Authentication** tab and click **Connect** for each platform.
The OAuth flow opens in the browser. Instagram/TikTok retain `auth/tokens.json`.
YouTube has separate **PandaPoints** and **BitcoinFacil** connections, saved in
`auth/youtube/pandapoints.json` and `auth/youtube/bitcoinfacil.json` (gitignored).
Each job uses only the connection selected by its `channel`.

### YouTube migration and verification

The old `youtube` entry in `auth/tokens.json` is preserved and ignored. Do not
move, copy or assign it to either channel. Reauthorize each channel separately;
no legacy or cross-channel fallback exists. A reconnect replaces only that
channel's saved authorization after its identity has been verified.

1. As the channel's primary owner, sign in to YouTube, open the profile menu →
   Settings → Advanced settings, and obtain the stable channel ID using Google's
   [official instructions](https://support.google.com/youtube/answer/3250431).
   Set
   `YOUTUBE_PANDAPOINTS_CHANNEL_ID` in the server environment. It is intentionally
   pending by default; a display name or handle is insufficient.
2. BitcoinFacil defaults to the operator-confirmed pilot channel
   `UCL6vWlG0XfQeAoUEznBRbbw`. Confirm ownership/expected destination before
   connecting; `YOUTUBE_BITCOINFACIL_CHANNEL_ID` can explicitly override it.
   The two configured IDs must be distinct. Restart the server after config changes.
3. In Authentication, connect each YouTube card independently and choose that
   channel in Google's account/channel selector. Alternatively use
   `python auth_cli.py youtube pandapoints` and
   `python auth_cli.py youtube bitcoinfacil` with the configured environment
   (`auth_cli.py` also loads `.env`). A wrong or unverifiable channel is rejected
   without saving the new authorization. `clear youtube <channel>` removes only
   the selected new connection; `clear youtube` is refused.
4. `python auth_cli.py status` / `GET /api/auth/status` report local saved state
   without credentials or network calls. A saved connection is not a live health
   guarantee. The UI uses `POST /api/auth/youtube/pandapoints` or
   `/api/auth/youtube/bitcoinfacil`; the unqualified YouTube route is refused.
   HTTP 202 means the OAuth flow started, not that authorization succeeded.
5. Before every upload, refresh that channel's credentials if applicable, then
   call `GET https://youtube.googleapis.com/youtube/v3/channels?part=id&mine=true`
   and require exactly one channel with the configured ID. Missing tokens, refresh
   errors, insufficient scopes, mismatches, ambiguous/empty results or identity
   request failures block before starting the resumable upload. Old jobs without
   a valid `channel` are also blocked. No queue is migrated automatically.

OAuth requests `youtube.upload` for publishing and `youtube.readonly` for the
channel check. Google's [channels.list reference](https://developers.google.com/youtube/data/reference/rest/v3/channels/list)
documents `mine=true`, `part=id`, and the accepted read scope; upload-only is not
among its accepted scopes. The [videos.insert reference](https://developers.google.com/youtube/data/reference/rest/v3/videos/insert)
documents `youtube.upload`. Existing upload-only grants therefore need reauthorization.
Tokens and HTTP error bodies are never printed by the YouTube path. Existing file
permissions are retained on renewal; new files use owner-only mode where the OS
supports it, and Windows inherits the existing auth directory's access controls.

Offline regression checks (temporary credentials/queues, no OAuth or uploads):
`panda py run-project conduler test_offline.py`. The shipped UI functions also
have a synthetic DOM/fetch check: `node test_youtube_ui.cjs` (Node required only
for that optional check). These do not verify real Google consent or live channel
ownership; those require the manual connections above.

### 4. Review a new video, approve as Felipe, then schedule

Set `CONDULER_APPROVAL_KEY` to a strong private secret known to Felipe in the
server environment. An unset key disables approvals. The key is checked only on
the separate approval endpoint, never returned by HTTP or stored in the browser.
This is a trusted local operator credential, not a remote identity provider.
Keep the service bound to loopback; do not expose it through a tunnel/proxy.

On its **first start with this gate**, Conduler records a durable cutover baseline
in the existing `jobs.json`: all video bytes already present in the watch
folder (including archived subfolders) and readable paths from the legacy queue are legacy. The original files
stay in place. Their SHA-256 hashes remain ineligible even if copied or renamed.
Pending legacy jobs become `review_required`; interrupted `running` jobs also
remain blocked rather than retrying a possibly completed upload. This cutover
runs before HTTP, watcher or scheduler threads. No existing videos are promoted.
New means a completed version first received **after this baseline**, whose bytes
are not in that legacy set. This is a local intake boundary, not a proof of a
video's creation date. Do not delete/reset the ledger to make old videos eligible.

1. Render a new video and deliver it to `watch_input/` (or `WATCH_FOLDER`) with
   `bitcoinfacil_` or `pandapoints_` prefix. Watcher registration creates only an
   `awaiting_review` candidate. It never moves a video, chooses a slot or schedules.
2. In **Schedule**, select one candidate/version. Review its local preview, exact
   path, SHA-256, title, description and tags (taken from the optional JSON sidecar).
   Legacy candidates are visibly disabled. Metadata is read-only for that version.
3. Choose its matching channel, **one platform** and YouTube visibility. Felipe
   enters the local key, checks the explicit version/destination confirmation and
   clicks **Approve this version and destination**. No batch approval exists.
4. Separately click **Schedule approved version** to use the next configured slot
   from the existing `next_slot(channel, platform)` policy. The optional publish
   time field retains the UI's explicit manual override. Each other platform needs
   its own explicit review/approval/job. `schedules.json` and slot policy are unchanged;
   slot selection occurs only after approval, when scheduling is requested.

**Novelas da Toca.** Use its separate YouTube authorization and files
prefixed "novelasdatoca_". Select YouTube and the intended visibility (the
panel defaults to Private), approve that exact file and destination, then
select "Upload privately now" or "Publish publicly now". This channel has no
automatic slots or other platforms; the API requires explicit visibility
and rejects a scheduled time. It does not append a PandaPoints link.

Approval binds the exact file identity and SHA-256, channel, platform, visibility
and metadata. Replacing/touching the file invalidates scheduling/dispatch; the
watcher records a fresh candidate for review. A restart preserves approvals and
the duplicate ledger. Each approval can consume only one job, and the same bytes
cannot create another job for the same channel/platform, including after failure
or cancellation. There is no automatic retry. Investigate ambiguous/failed uploads
with the operator instead of editing queue state or calling a publisher manually.

Before dispatch, the queue revalidates approval, durably claims the job once, then
copies the approved bytes into a temporary snapshot and verifies its hash. The
publisher reads that snapshot, so a late replacement cannot change uploaded bytes.
The router independently checks the persisted claim/approval. Persistence/read
errors fail closed. `jobs.json` is replaced atomically and contains both queue and
review ledger; retain it together. Run one Conduler instance per queue. The baseline binds its watch folder; changing
that folder requires a separately configured queue, not resetting this ledger.

## Project structure

```
conduler/
├── main.py              # HTTP server + entrypoint
├── watcher.py           # watches the video input folder
├── scheduler.py         # job queue + scheduling engine
├── publisher_router.py  # dispatches jobs to each platform
├── config.py            # central configuration
├── publishers/
│   ├── instagram.py     # Graph API v21
│   ├── youtube.py       # Data API v3
│   └── tiktok.py        # Content Posting API v2
├── auth/
│   └── oauth_flow.py    # OAuth flow via urllib
├── ui/
│   └── index.html       # web interface
├── watch_input/         # monitored folder (gitignored)
└── jobs.example.json    # sample jobs.json
```

## Ports

| Service                      | Port |
|------------------------------|------|
| conduler (UI / API)          | 7071 |
| Rotman                       | 7070 |
| OAuth callback (temporary)   | 7072 |

## API notes

**Instagram** requires the video to be available at a public URL at publish time (the `video_url` field on the job). For local testing, use ngrok or a temporary hosting service.

**YouTube** uploads directly from the local file — no public URL needed.
For a private upload, select **YouTube** as the only platform and choose
**Private** under **YouTube visibility**, or send `"youtube_privacy": "private"`
when explicitly approving a new version. `POST /api/jobs` requires the resulting
`approval_id` and identical approved metadata/destination. Missing visibility
defaults to public only when that exact public destination was approved. A private
upload also requires Felipe approval; the watcher cannot initiate one.

**TikTok** requires app approval through the developer portal. The flow is fully implemented but only works with an approved app.

## Rotman integration and local HTTP contract

The actual Rotman `conduler_bridge.py:schedule_video` **copies** the rendered MP4
to the watch folder and writes a sidecar JSON with title, description, tags and
CTA. It does not call `/api/jobs`. A repeated render can overwrite the destination,
which invalidates an earlier approval. No Rotman change is required for the gate.
Sidecar fields such as `approved`, `approved_by` or `approval_id` have no authority.

- `GET /api/candidates`: per-version candidates, including blocked legacy versions.
- `GET /api/candidates/{id}/video`: no-cache local preview; replaced files fail.
- `POST /api/candidates`: register a completed file directly in the watch folder,
  with matching channel prefix and optional metadata. Registration never approves.
- `POST /api/candidates/{id}/approve`: requires `X-Approval-Key`, the selected
  `fingerprint`, `channel`, single-element `platforms`, `youtube_privacy`, and
  `confirmation: "Felipe approves this version and destination"`.
- `POST /api/jobs`: requires `approval_id`, `video_path`, `channel`, one platform,
  optional `scheduled_at` with timezone (otherwise the next configured slot), and
  metadata exactly matching approval. Generic
  approval flags are ignored. Repeating a consumed approval returns the same job,
  without changing its time/state or scheduling another publication.

HTTP mutations accept only loopback callers with local Host and same local Origin
(when supplied); wildcard CORS is disabled. The UI uses its own origin. A browser
tab from another website cannot use a cross-origin approval request.

The regression harness uses temporary files/queues, fake publishing and mocked
platform HTTP only. It covers legacy/new unapproved candidates, valid versions,
wrong channel/platform/visibility, substituted files, restart, duplicates, intake
and alternate route attempts. It does not initialize the operator's baseline or
start a normal service, worker, OAuth session or real platform publication.

## Roadmap

- [x] Rotman shared-folder intake with individual Felipe approval before scheduling
- [ ] Direct upload support for Instagram (no public URL required)
- [ ] Automatic token refresh on expiry
- [ ] Webhook notification after publishing

## On-demand read-only Shorts pilot report

`shorts_report.py` is a CLI, not a scheduler or background job. It never starts
OAuth, publishes, edits metadata, applies editorial suggestions, or changes the
active `schedules.json`. Copy `shorts_pilot.example.json`, choose the intended
channel and actual pilot start date, and list published YouTube IDs under
`videos: [{"video_id":"..."}]`. The example 2099 date is illustrative only.
One invocation/manifest/credential set covers exactly one channel; video ownership
is verified via Data API and Analytics `creatorContentType=SHORTS` rows. Duration
or a hashtag is not treated as proof that a video is a Short.

The proposal is three weeks Wednesday/Friday/Sunday at 18:00 America/Sao_Paulo,
followed by three weeks daily at 18:00. **Do not start a phase before having two
weeks of finalized, explicitly approved public YouTube videos in reserve**: 6 for
the first phase, 14 for daily. `--reserve-ledger <jobs.json>` reads the existing
ledger and validates exact files/hashes/approvals, deduplicating content and
excluding consumed/scheduled/claimed/cancelled approvals. An omitted ledger
means readiness is unverified, not permission to start. This readiness report is
an operational start gate; it does not modify the active scheduler's dispatch.

Future manual connection (not required for offline tests): enable YouTube
Analytics and Data APIs, configure a **separate** OAuth client with
`YOUTUBE_ANALYTICS_CLIENT_ID` / `YOUTUBE_ANALYTICS_CLIENT_SECRET`, callback
`http://localhost:7073/callback`, and the existing stable expected channel IDs.
Then explicitly authorize the intended channel. Use `panda py code "import analytics_auth_cli; raise SystemExit(analytics_auth_cli.main(['authorize','bitcoinfacil']))" --cwd conduler`
for BitcoinFacil (replace it with `pandapoints` for the other channel). `status <channel>` is local only.
Tokens live only in `auth/analytics/<channel>.json`, never in upload stores, with
exact `yt-analytics.readonly` and `youtube.readonly` scopes. Each live report verifies
channel identity; refresh, when needed, updates only that separate token file.

Report invocations (project Python environment):

```text
python shorts_report.py --channel bitcoinfacil --pilot my-pilot.json --live --reserve-ledger jobs.json
python shorts_report.py --channel bitcoinfacil --pilot my-pilot.json --fixture my-fixture.json --as-of 2026-02-25T00:00:00+00:00
```

Offline checks: `panda py run-project conduler test_offline.py`. Fixtures and
entrypoint mocks cover reports, readiness, OAuth code/state/identity/scopes,
missing authorization and read-only request construction; no connection is opened.

Each video's window is the first **seven Pacific API calendar dates including
publication date**, not exact 168 hours or Brasília days. Publication dates from
Data API determine phase in Brasília. A full final date must elapse, then daily
rows for both metrics must cover all seven dates before comparison. Suppressed,
missing or late rows remain incomplete/unknown, never zero. Aggregate
`averageViewPercentage` comes directly from the window API query, never from an
unweighted average of days. Phase medians describe per-video results; incomplete
windows and videos published outside the proposed slot minute are listed separately,
and phases are not pooled or claimed causal.

Traffic queries use supported `engagedViews,views` with `YT_SEARCH` versus
`SHORTS` (Shorts feed), separately from retention. Missing source rows remain null.
Phase traffic totals use only fully available same-window videos and disclose
coverage. Search detail requests use `YT_SEARCH`, `maxResults=25`, `sort=-views`;
returned real terms yield **future editorial suggestions for human review only**.
Privacy suppression/API unavailability does not trigger invented terms.
Stayed-to-watch is not approximated: verify it in YouTube Studio.

Contracts verified against official [channel reports](https://developers.google.com/youtube/analytics/channel_reports),
[metrics](https://developers.google.com/youtube/analytics/metrics) and
[dimensions/timezones](https://developers.google.com/youtube/analytics/dimensions).
