# Hookwright

An AI model writes a TikTok caption and hashtags from a short brief. The caption is checked and then waits in an **approval queue**. **Nothing is sent until a person approves it.** Approved videos go to the creator's own TikTok inbox **as a draft** through TikTok's official **Content Posting API** (upload, scope `video.upload`); the creator chooses privacy, comments, duet, stitch and any branded-content settings in the TikTok app when they finish and post it.

- Login Kit OAuth sign-in (`user.info.basic`, `video.upload`)
- the signed-in creator's name and avatar from the Display API's `/v2/user/info/`
- upload to the TikTok inbox as a draft
- chunked file upload
- status polling until TikTok finishes processing

**Status (24 Dec 2026):** the app is live in Production (approved 23 Dec 2026) and the four named accounts connect with the production client key; only the `default` profile keeps the sandbox key. Multi-account support added: named account profiles (`mooncub`, `plainspoken`, `caserecord`, `builds`), each with its own tokens, queue and sign-in, chosen on the web app page or with `--account`. Tested against the mock API only; connecting the four real accounts is pending each account owner's own TikTok consent screen. See [Accounts](#accounts).

**Earlier status (23 Dec 2026):** there is now a web app on the website ([parishsynthmind.github.io/hookwright/app/](https://parishsynthmind.github.io/hookwright/app/)). Tested end to end on 23 Dec 2026 on that live address with a TikTok **sandbox** account: Connect with TikTok, TikTok's consent screen, back to the site, video and caption review, music-usage consent, upload, and the "Your content from Hookwright is ready" notice in the TikTok inbox. TikTok approved the app (Production, Live) on 23 Dec 2026 after a rejection that day for a stale demo video.

![The web app: the connected TikTok account, a preview of the video, the caption with its checks, the consent box and the Send to my TikTok inbox button](media/web-app.png)

*The web app on 23 Dec 2026, connected to a sandbox account.*

**Direct Post in the web app (24 Dec 2026):** with `TIKTOK_DIRECT_POST=true` the companion asks for `video.publish` too, and the web app shows the Direct Post page the Content Sharing Guidelines ask for: the creator's nickname from a fresh `creator_info`, the maximum video length, a "Who can view this video" chooser with no default (only "Only me" until TikTok audits the app), Comment / Duet / Stitch off unless ticked and greyed out when the creator turned them off, the "Disclose video content" switch with Your brand / Branded content and TikTok's labels, the AI-generated label, TikTok's consent line before the Post button, and the processing notice. The companion checks every choice again against a fresh `creator_info` before posting. Tested with mocks (7 tests); the Content Posting audit is TikTok's decision.

## TikTok's rules, and how this tool keeps to them

- **Official API only:** Login Kit, the Display API's user info and the Content Posting API. No browser automation, no unofficial endpoints.
- **Upload-only by default.** `inbox/video/init` takes the video and nothing else: no caption, privacy or interaction settings. So the tool asks for none of them, and tells the creator to finish the post in the TikTok app (as TikTok's upload guide asks: users are told to open the inbox notification to finish).
- **Direct Post is optional and off.** It needs the separate `video.publish` scope, so it only runs with `TIKTOK_DIRECT_POST=true`. Everything below about privacy, interactions, consent and `creator_info` applies to Direct Post only. `creator_info` belongs to Direct Post too: called with an upload-only token, TikTok answers `scope_not_authorized` (HTTP 401).
- **Unaudited apps can only Direct Post privately.** Until TikTok audits an app, every post must be `SELF_ONLY`, to an account set to private, and at most 5 accounts can use it in 24 hours.
  - The tool knows this (`TIKTOK_APP_AUDITED=false` by default). It stops a public post **before** calling TikTok, with a plain explanation instead of a 403.
  - If TikTok's `unaudited_client_can_only_post_to_private_accounts` error comes back anyway, it gets the same plain message.
- **Sandbox mode** exists for testing with up to 10 of your own accounts. It also only allows private posts.
- **In Direct Post mode, the Content Sharing Guidelines are followed:**
  - `creator_info` is fetched fresh before every post, and if the creator can't post right now the tool stops.
  - The privacy level must be chosen by the person, from the options TikTok offers that creator. **There is no default.**
  - Comments, duets and stitches are **off unless ticked**, and stay off when the creator has disabled them in TikTok.
  - The video must fit the creator's `max_video_post_duration_sec`.
  - Approving a direct post needs consent to TikTok's **Music Usage Confirmation**. Branded content adds the **Branded Content Policy** and can't be set to private.
  - Commercial content disclosure (Your brand / Branded content) maps to `brand_organic_toggle` / `brand_content_toggle`.
  - AI-generated videos are marked with `is_aigc`.
- **Own account only.** No scraping, no automated comments, likes, follows or messages. Those are not built and will not be.

## What it does

- **Brief in, caption out.** A brief is a small text file: topic, video file, audience, tone, call to action, length, hashtag limit, whether the video is AI-generated, and a list of **facts**. The AI returns `{text, hashtags, facts_used}` as strict JSON (structured outputs). If the checks fail, it gets one more try with the list of problems.
- **Checks.** Errors block approval, and the checks run again at post time:
  - length, counted in UTF-16 units the way TikTok counts its 2,200 limit
  - no em or en dashes
  - **no invented figures** (every number must be in the facts)
  - no "studies show" claims
  - banned claims
  - no links or @mentions
  - a hashtag limit, valid hashtags, no duplicates, none in the body
  - **no reach-bait tags** (#fyp, #foryou, #viral...)
- **Approval queue.** `queue/queue.json` plus a read-only `queue/review.html`. Approval is pinned to a hash of the caption **and the video file**, so changing either sends it back to pending.
- **Video handling.**
  - MP4, MOV or WebM content type.
  - `ffprobe` check against TikTok's limits: 23 to 60 fps, 360 to 4096 px, H.264/H.265/VP8/VP9, and the creator's maximum duration.
  - **The chunk plan follows the Media Transfer Guide.** Chunks are 5 to 64 MB, the last one takes the remainder (up to 128 MB), files under 5 MB go in one piece, and `total_chunk_count = video_size // chunk_size`.
  - Each PUT goes to the full `upload_url` with `Content-Type`, `Content-Length` and `Content-Range: bytes first-last/total`. Earlier chunks expect 206 and the last expects 201.
- **Uploading.**
  - `POST /v2/post/publish/inbox/video/init/` with `source_info` only (Direct Post mode: `/v2/post/publish/video/init/` with `post_info` too).
  - Upload, then poll `/v2/post/publish/status/fetch/` (30 a minute allowed) until `SEND_TO_USER_INBOX`, `FAILED` (with `fail_reason`) or, for Direct Post, `PUBLISH_COMPLETE`.
  - Moderation can take hours, so a timeout leaves the item as `processing`. `status <publish_id>` checks it later.
- **Duplicate protection.** A hash of the caption plus the video goes into `queue/posted-log.jsonl`, and a match is skipped.
- **Dry run.** `publish --dry-run` prints the exact init body and every chunk's `Content-Range`, and sends nothing.
- **Errors.** Every documented `error.code` maps to a clear message and exit code:
  - `access_token_invalid`: refreshes the token once, then exit 3
  - `scope_not_authorized`: exit 3, naming the scope the call needed
  - `rate_limit_exceeded` / 429: retried with backoff, then exit 4
  - `spam_risk_*` / `reached_active_user_cap`: exit 6. These come back as HTTP 200 from creator_info and 403 from init, and both are handled.
  - `unaudited_client...` / `privacy_level_option_mismatch`: exit 7
  - upload 400 / 403 expired URL / 404 / 416 / 5xx: exit 8 (5xx retries the same chunk first)
  - **A network error mid-post is never retried blindly.**
- **Tokens.** Access tokens last about 2 hours and are refreshed automatically. **Refresh tokens rotate**: each refresh returns a new one and kills the old one, so the new refresh token is saved first, before anything else.
  - Stored in the macOS Keychain (`tiktok-client-key`, `tiktok-access-token`, ...) or a 0600 JSON file.
  - Never printed or logged. Keychain writes go through stdin. `revoke` removes the app's access.
- **No private data in logs.** The posted log keeps id, hash, publish_id, status, privacy, mode and approver. It has no caption text and no tokens.

## The web app

Open [the web app](https://parishsynthmind.github.io/hookwright/app/) with the companion running (`python -m tt_poster serve`). The website is static, so the parts that need the app's client secret and the creator's tokens run in the companion on the creator's own computer; it listens on `127.0.0.1:8787` only and answers only pages from the website's origin (checked on every request, not just by CORS). Chrome asks once whether the site may talk to apps on this device.

1. **Connect with TikTok.** The page asks the companion for TikTok's authorize address (a fresh `state` each time) and goes there. TikTok shows its own consent screen with the two permissions.
2. **Back on the site.** TikTok returns to `/callback/`, which hands the one-time code to the companion. The companion checks `state`, refuses if `video.upload` was unticked, swaps the code for tokens and keeps them. The page shows the creator's display name and avatar.
3. **Review.** A preview of the video, the AI caption (editable; an edit is checked again), the checks, and what happens next.
4. **Consent and send.** The Send button stays off until the creator ticks "I agree to TikTok's Music Usage Confirmation". Send approves the draft (pinned to the caption and video hash) and uploads it to the TikTok inbox; the page shows the status until `SEND_TO_USER_INBOX`.

Without the companion, the callback page still shows the address to paste into `python -m tt_poster auth`, so the command line works as before.

## Accounts

One TikTok app can serve several accounts. Each account is a named profile: `mooncub`, `plainspoken`, `caserecord` and `builds`. The old single-account setup still works unchanged as the profile `default`.

- **Tokens.** Every profile has its own access token, refresh token, expiry times and open id. In the Keychain they are `tiktok-<profile>-access-token` and so on (`tiktok-mooncub-refresh-token`); with `--store file` they are `.tiktok_token.<profile>.json`. The app's own `client_key` and `client_secret` are shared (`tiktok-client-key`, `tiktok-client-secret`), so there is one app and several sign-ins. Refresh tokens rotate per profile, and each new one is saved before any other call.
- **Queue.** Each profile has its own queue folder (`queue/builds/`), review page and posted log, so one account's captions can never be sent to another account.
- **Web app.** The page asks which account first (a button per account, with a tick once connected). The companion remembers the choice in the OAuth `state`, so the callback saves the tokens under that profile only. The page then shows "Posting as" with the account's TikTok display name.
- **Command line.** `--account NAME` on `auth`, `whoami`, `draft`, `review`, `list`, `approve`, `reject`, `edit`, `publish`, `status` and `revoke`. `python -m tt_poster accounts` lists each profile: connected or not, display name, days until the sign-in lapses (never a token value).

```bash
python -m tt_poster auth --account builds
python -m tt_poster whoami --account builds
python -m tt_poster accounts
python -m tt_poster draft briefs/x.md --video clip.mp4 --account builds
```

Each account owner signs in on TikTok's own consent screen; nothing here can connect an account without that.

### Sandbox vs Production keys

TikTok issues two sets of app keys. Sandbox keys only work for the sandbox target users you list in the portal; a real account signing in with them gets `non_sandbox_target`. So the profile decides the keys:

- `mooncub`, `plainspoken`, `caserecord`, `builds` use **production**: Keychain `tiktok-prod-client-key` / `tiktok-prod-client-secret` (file store: `TIKTOK_PROD_CLIENT_KEY` / `TIKTOK_PROD_CLIENT_SECRET`).
- `default` keeps the **sandbox** keys (`tiktok-client-key` / `tiktok-client-secret`).
- `TT_APP_MODE=sandbox|production` overrides every profile. A token is refreshed with the same keys as the profile that holds it.
- `accounts` (command line and `/api/accounts`) shows each profile's app mode.


`python -m tt_poster review --open` builds a page that shows "Posting as" with the creator's TikTok display name and avatar (from user info), a preview of the video, the caption with a copy button, the checks, and the line "This sends the video to your TikTok inbox as a DRAFT. You choose privacy, comments, duet, stitch and any branded-content settings in the TikTok app when you finish and post it." It shows the `approve` and `reject` commands for the person to run. The page itself never sends anything.

## How it works

```mermaid
flowchart LR
    A[brief.md + video] --> B[AI model<br/>strict JSON]
    B --> C{Checks}
    C -->|errors| B
    C -->|pass| Q[(queue.json<br/>pending)]
    Q --> H{Person approves<br/>on the review page}
    H --> G{hash same? checks pass?<br/>not posted? ffprobe limits?}
    G --> UI[user/info:<br/>who it goes to]
    UI --> I[inbox/video/init]
    I --> U[PUT chunks<br/>Content-Range]
    U --> S[status/fetch until done]
    S --> PL[(posted-log.jsonl)]
    PL --> T[Creator finishes the draft<br/>in the TikTok app]
```

| File | Job |
|---|---|
| `tt_poster/brief.py` | reads the brief |
| `tt_poster/drafter.py` | AI model with a JSON schema, retry with problems, `OfflineDrafter` |
| `tt_poster/validate.py` | caption checks |
| `tt_poster/queue.py` | approval queue, post-settings rules from the Content Sharing Guidelines, `review.html` |
| `tt_poster/video.py` | chunk plan, content type, ffprobe limits |
| `tt_poster/tiktok.py` | Login Kit OAuth (authorize URL, paste-back, exchange, refresh, revoke), user info and the Content Posting API |
| `tt_poster/tokens.py` | Keychain and file stores, rotating refresh token |
| `tt_poster/publisher.py` | the post gate, dry run, upload, polling, posted log |
| `tt_poster/server.py` | the web app's companion: sign-in, drafts, video preview, consent and send (127.0.0.1 only) |
| `tt_poster/cli.py` | `serve`, `accounts`, `auth`, `whoami`, `draft`, `review`, `list`, `approve`, `reject`, `edit`, `publish`, `status`, `revoke` |
| `docs/` | GitHub Pages: the website, the web app (`docs/app/`), the OAuth callback page, privacy policy and terms |

## Setup

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt     # ffmpeg/ffprobe optional, for the video checks
cp .env.example .env
```

TikTok side (free): create an app at https://developers.tiktok.com/apps/, add **Login Kit** (with the https redirect URI) and **Content Posting API** (Direct Post off), with the scopes `user.info.basic` and `video.upload` (drafts land in the creator's TikTok inbox). Use **Sandbox** to test right away. Step by step, with the live test, is in [ACCOUNT-NEEDS.md](ACCOUNT-NEEDS.md).

## How to run

```bash
python -m tt_poster serve                             # then open the web app on the website
# or the command line:
python -m tt_poster auth                              # sign in, paste back the address you land on
python -m tt_poster whoami                            # who you are signed in as (TikTok display name)
python -m tt_poster accounts                          # every account profile: connected or not (add --account NAME to any command)
python -m tt_poster draft briefs/compound-interest.md --video briefs/demo-clip.mp4     # AI writes the caption into the queue (briefs/standing-desk.md is a second example)
python -m tt_poster review --open                     # Posting as, video preview, caption
python -m tt_poster approve 4efe4528 --by "Your Name"
python -m tt_poster publish --dry-run
python -m tt_poster publish                           # draft arrives in your TikTok inbox; finish it in the app
```

Direct Post (optional, needs `video.publish` on the app and `TIKTOK_DIRECT_POST=true`): `whoami --creator-info`, then `approve ID --by NAME --mode direct --privacy SELF_ONLY --agree-music-terms [--allow-comment ...]`.

`scripts/make_demo_clip.sh` makes the 12-second demo clip with ffmpeg. `draft --offline` works with no API key.

## Tests

```bash
pip install -r requirements-dev.txt
ruff check . && pytest -q      # 128 tests, no network, no keys, a few seconds
```

All TikTok HTTP is mocked with `responses`, using the request and response shapes from developers.tiktok.com. The tests cover:

- **OAuth:** the authorize URL with comma-separated scopes, the paste-back state check, cancelled sign-in, a missing `video.upload`, the form-encoded token exchange and refresh, the token error shape, and revoke.
- **User info:** the GET with `fields`, the response shape, and a scope error naming the missing scope.
- **creator_info (Direct Post):** the request and response, spam errors arriving as HTTP 200, and `scope_not_authorized` for an upload-only token.
- **Init:** the exact direct-post and inbox init bodies (including the docs' own 50,000,123-byte example), and every documented init error code.
- **Retries:** 429 retry and give-up, 5xx retry, a one-time token refresh.
- **Upload:** chunked PUT headers and byte-exact bodies, plus 403/404/416/400/5xx.
- **Status:** polling, failure and timeout.
- **Rules and storage:** inbox upload as the default with no creator_info call, Direct Post off unless switched on, the Direct Post queue rules (privacy required, music consent, branded content not private, disclosure needs a choice), the unaudited guard, the interaction flags, the creator's privacy options and duration limit, inbox mode, the duplicate guard, a video changed after approval, the rotating refresh token being saved, and the Keychain and file stores.

CI runs lint and tests on every push with no secrets.

## Tested live on 2026-11-05

- **Third-party AI model, real API:** one caption from the standing-desk brief, 290 characters. It passed every check on the first try for 796 input and 134 output tokens, and used only the brief's three facts.
- **Real 27.5 MB, 12-second 1080x1920 H.264 clip** made with ffmpeg. `ffprobe` passed it against TikTok's limits.
  - Approving without a privacy level was refused.
  - A `PUBLIC_TO_EVERYONE` approval was stopped by the unaudited guard.
  - The `SELF_ONLY` approval's dry run printed the init body and a 2-chunk plan.
- **Rehearsal against a local fake of the API** (`scripts/rehearsal_mock_server.py`, **not TikTok**). It answers with the documented shapes and returns 416 on any wrong `Content-Range`. The real publisher uploaded the real 27.5 MB file in 2 PUTs over real HTTP, polled to `PUBLISH_COMPLETE`, and the file rebuilt on the server matched the original SHA-256.

![Live run](media/terminal-live-run.png)
![Dry run](media/terminal-dry-run.png)
![Rehearsal against a local fake API](media/terminal-rehearsal.png)

## TikTok app review status

- **Submitted 6 Nov 2026** (Login Kit `user.info.basic` + Content Posting API `video.upload`, upload-to-inbox only).
- **Rejected 17 Nov 2026** for two fields: the app icon did not match the website favicon, and the website was a bare landing page.
- **Fixed 17 Nov 2026:** the website ([parishsynthmind.github.io/hookwright](https://parishsynthmind.github.io/hookwright/)) is now a full product site, and its favicon and header logo are generated from the exact icon on the app.
- **Rejected 1 Dec 2026:** the website, privacy and terms addresses contained "tiktok". Fixed the same day by renaming the repo and site to `short-video-publishing-client`.
- **Rejected 25 Dec 2026:** the app name was a generic description and did not match the website address, and the privacy policy and terms did not say who "we" are. Fixed 26 Dec 2026: the app, repo and site are now called Hookwright (`hookwright`), and both policies open by naming the app and who "we", "us" and "our" are.
- **Rejected 23 Dec 2026:** the demo video still showed the old address and name, skipped TikTok's consent screen and showed a terminal instead of a web UI. Fixed 23 Dec: the web app above, and a new end-to-end demo recorded in the sandbox on the submitted address. Resubmitted 23 Dec 2026 and approved (Production, Live) on 23 Dec 2026.

## Not proven yet

- Proven on a real TikTok account in the sandbox: Login Kit sign-in, `whoami` from user info (1 Dec 2026), and an approved caption uploaded in inbox mode (arrived as a draft in the TikTok inbox, 5 Nov 2026).
- 1 Dec 2026: with an upload-only token (`user.info.basic,video.upload`), the old `whoami` called Direct Post's `creator_info` and TikTok answered `scope_not_authorized` (HTTP 401), because that endpoint needs `video.publish`. Fixed: `whoami` and the review page now use `/v2/user/info/`.
- TikTok's docs contradict themselves in places; what the live sandbox run showed:
  - the token lifetimes: the docs say 24 h / 1 year in one place and 2 h / 180 days in another; the live sign-in returned 24 h / 365 days. The tool reads `expires_in` and `refresh_expires_in` rather than assuming either.
  - the upload host (`open-upload` against `upload.us`). The tool always uses the `upload_url` it is given.
- Whether inbox mode is allowed for an unaudited app on a public account.
- The app review and Content Posting audit themselves. TikTok decides those.

## Limitations

- Video posts from a local file (FILE_UPLOAD). PULL_FROM_URL needs a verified domain and is not wired into the CLI. Photo posts are not built.
- No scheduler. Run `publish` when you want approved posts to go out.
- The figures check is strict on purpose: any number not in the facts blocks the caption.

## Licence

MIT

## Troubleshooting (accounts)

- **TikTok says "Something went wrong ... non_sandbox_target"**: the sign-in address carried the sandbox client key, which only accepts sandbox target users. Real accounts must use the production key (see Sandbox vs Production keys above); check `accounts` shows `production` for the profile and that the two `tiktok-prod-client-*` items exist, then restart `serve`.
- **`unknown account`**: the name must be one of `default`, `mooncub`, `plainspoken`, `caserecord`, `builds`.
- **"refresh token has expired or was never saved ... run `auth --account NAME`"**: that account has no sign-in yet (or it lapsed). Connect it again; the other accounts are untouched.
- **The page says "Not connected yet"**: pick the account, press Connect, and sign in on TikTok's page **as that account**. If the browser is signed in to a different TikTok account, TikTok's page offers to switch; check the name before pressing Authorize.
- **Tokens landed under the wrong account**: run `revoke --account NAME` for it, then connect again as the right account.
