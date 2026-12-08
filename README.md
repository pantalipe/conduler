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

### 4. Schedule a video

- Drop a video into the watch folder (default: `watch_input/`, configurable via `WATCH_FOLDER`)
- In the **Schedule** tab, select the file, fill in title/description and pick a publish time
- The scheduler checks the queue every 15 seconds and publishes when the time comes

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
in `POST /api/jobs`. Existing jobs and the watcher continue to default to public.
Do not start the normal watcher to rehearse a single private upload: it may
schedule other files independently. Use an isolated queue and confirm the account
and the resulting visibility in YouTube Studio before treating a pilot as validated.

**TikTok** requires app approval through the developer portal. The flow is fully implemented but only works with an approved app.

## Rotman integration

Rotman notifies conduler automatically via `conduler_bridge.py` when a pipeline
run completes. No changes are needed on the conduler side — the bridge calls
conduler's existing `POST /api/jobs` endpoint.

| Env var                  | Default                    | Description                                          |
|--------------------------|----------------------------|------------------------------------------------------|
| `CONDULER_URL`           | `http://127.0.0.1:7071`    | Base URL of this conduler instance                   |
| `CONDULER_DELAY_MINUTES` | `30`                       | Minutes from pipeline completion before publishing   |

Channel-to-platform mapping (defined in `conduler_bridge.py`):

| Channel         | Platforms                  |
|-----------------|----------------------------|
| bitcoinfacil    | YouTube, Instagram         |
| pandapoints     | YouTube, TikTok            |

If conduler is unreachable the pipeline still completes — a warning is logged
and the video remains on disk for manual scheduling via the UI.

## Roadmap

- [x] Rotman integration — rotman's `conduler_bridge.py` POSTs finished videos to
      `POST /api/jobs` on pipeline completion (HTTP handoff, not shared folder)
- [ ] Direct upload support for Instagram (no public URL required)
- [ ] Automatic token refresh on expiry
- [ ] Webhook notification after publishing
