"""The companion for the web app: `python -m tt_poster serve`.

The web app is the website itself (https://parishsynthmind.github.io/short-video-publishing-client/app/).
The website is static, so the parts that need the app's client secret or the creator's tokens run
here, on the creator's own computer, and the page talks to them over http://127.0.0.1 only:

- sign-in: the page asks for TikTok's authorize address, TikTok sends the creator back to the
  site's /callback/ page, and that page hands the one-time code to /api/auth/finish, which swaps
  it for tokens (the client secret never leaves this computer and is never sent to the browser);
- the review: drafts from the approval queue, the video preview and the caption, with the checks;
- the send: after the creator ticks the consent box and presses Send, the approved video is
  uploaded to their TikTok inbox as a draft (scope video.upload) and the page shows the status;
- Direct Post (only when started with TIKTOK_DIRECT_POST=true, scope video.publish): the page shows
  the creator's nickname from a fresh creator_info, a privacy chooser with no default, comment /
  duet / stitch boxes that are off unless ticked (and greyed out when the creator disabled them),
  the commercial content disclosure and TikTok's consent line, as the Content Sharing Guidelines ask.

Only pages from ALLOWED_ORIGINS may call it (checked on every request, not just by CORS), and it
listens on 127.0.0.1, so nothing on the network can reach it.
"""
from __future__ import annotations

import dataclasses
import json
import mimetypes
import os
import re
import secrets
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Callable, Dict, Optional
from urllib.parse import parse_qs, urlparse

from .brief import load_brief
from .draft import Caption
from .publisher import PostedLog, publish_approved
from .queue import ApprovalQueue, QueueError, consent_line
from .tiktok import (DIRECT_POST_SCOPE, SCOPES, AuthError, TikTokError, authorization_url, exchange_code,
                     revoke)
from .tokens import PROFILES, TokenStoreError, check_profile, describe_profile, make_store, save_token_response
from .validate import validate

DEFAULT_ORIGINS = ("https://parishsynthmind.github.io",)
MUSIC_TERMS = "https://www.tiktok.com/legal/page/global/music-usage-confirmation/en"
BRANDED_POLICY = "https://www.tiktok.com/legal/page/global/bc-policy/en"
STATE_TTL = 600
ID_RE = re.compile(r"^[0-9a-f]{8}$")


class App:
    """Everything the HTTP handler calls. Kept separate so the tests can drive it directly."""

    def __init__(self, queue_dir: Path, redirect_uri: str, store_kind: str = "",
                 make_client: Optional[Callable] = None, exchange: Callable = exchange_code,
                 revoker: Callable = revoke, publisher: Callable = publish_approved,
                 clock: Callable[[], float] = time.time, direct: Optional[bool] = None,
                 audited: Optional[bool] = None):
        from .cli import make_client as default_make_client
        self.queue_dir = Path(queue_dir)
        self.redirect_uri = redirect_uri
        self.store_kind = store_kind
        self.make_client = make_client or default_make_client
        self.exchange = exchange
        self.revoker = revoker
        self.publisher = publisher
        self.clock = clock
        env = lambda name: os.environ.get(name, "false").lower() == "true"     # noqa: E731
        self.direct = env("TIKTOK_DIRECT_POST") if direct is None else direct      # Direct Post: off by default
        self.audited = env("TIKTOK_APP_AUDITED") if audited is None else audited
        self.states: Dict[str, tuple] = {}      # state -> (started at, account it was started for)
        self.jobs: Dict[str, dict] = {}
        self.lock = threading.Lock()

    # ---------- helpers ----------
    def store(self, account: str = "default"):
        return make_store(self.store_kind, account)

    def dir(self, account: str = "default") -> Path:
        account = check_profile(account)
        return self.queue_dir if account == "default" else self.queue_dir / account

    def queue(self, account: str = "default") -> ApprovalQueue:
        return ApprovalQueue(self.dir(account) / "queue.json")

    def account(self, account: str = "default") -> Optional[dict]:
        try:
            info = dataclasses.asdict(self.make_client(self.store(account)).user_info())
        except (TikTokError, TokenStoreError, KeyError, ValueError):
            return None
        info.pop("union_id", None)
        cache = self.dir(account) / "account.json"
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_text(json.dumps(info), encoding="utf-8")
        return info

    # ---------- sign-in ----------
    def status(self, account: str = "default") -> dict:
        check_profile(account)
        acct = self.account(account)
        return {"signed_in": bool(acct), "account": acct, "profile": account, "scopes": list(self.scopes()),
                "direct": self.direct, "audited": self.audited}

    def scopes(self) -> tuple:
        return SCOPES + ((DIRECT_POST_SCOPE,) if self.direct else ())

    def accounts(self) -> dict:
        """The chooser on the page: every profile and whether it is connected (cached name, no tokens)."""
        rows = []
        for name in PROFILES:
            info = describe_profile(self.store(name))
            if name == "default" and not info["connected"]:
                continue
            try:
                shown = json.loads((self.dir(name) / "account.json").read_text(encoding="utf-8"))
            except (OSError, ValueError):
                shown = {}
            rows.append({"profile": name, "mode": info["mode"], "connected": info["connected"],
                         "display_name": shown.get("display_name", ""),
                         "refresh_days_left": round(info["refresh_days_left"])})
        return {"accounts": rows}

    def auth_start(self, account: str = "default") -> dict:
        account = check_profile(account)
        now = self.clock()
        self.states = {s: v for s, v in self.states.items() if now - v[0] < STATE_TTL}
        state = secrets.token_urlsafe(24)
        self.states[state] = (now, account)       # the callback saves the tokens under THIS account only
        return {"url": authorization_url(self.store(account).get("client_key"), self.redirect_uri, state,
                                         self.scopes()),
                "profile": account}

    def auth_finish(self, body: dict) -> dict:
        state = str(body.get("state", ""))
        started, account = self.states.pop(state, (None, "default"))
        if started is None or self.clock() - started > STATE_TTL:
            raise AuthError("this sign-in link has expired or was not started here; press Connect again")
        if body.get("error"):
            raise AuthError(f"TikTok returned {body['error']}: {body.get('error_description', '')}".strip())
        code = str(body.get("code", ""))
        if not code:
            raise AuthError("TikTok sent no code back; press Connect again")
        granted = set(filter(None, str(body.get("scopes", "")).split(",")))
        if granted and "video.upload" not in granted:
            raise AuthError("video.upload was not allowed on TikTok's screen, so nothing can be sent; "
                            "press Connect again and allow it")
        if granted and self.direct and DIRECT_POST_SCOPE not in granted:
            raise AuthError("video.publish was not allowed on TikTok's screen, so nothing can be posted directly; "
                            "press Connect again and allow it")
        store = self.store(account)
        data = self.exchange(code, store.get("client_key"), store.get("client_secret"), self.redirect_uri)
        save_token_response(store, data)
        return {"signed_in": True, "scopes": data.get("scope", ""), "profile": account,
                "account": self.account(account)}

    def sign_out(self, account: str = "default") -> dict:
        store = self.store(check_profile(account))
        try:
            self.revoker(store.get("access_token"), store.get("client_key"), store.get("client_secret"))
        except (TikTokError, TokenStoreError):
            pass
        (self.dir(account) / "account.json").unlink(missing_ok=True)
        return {"signed_in": False}

    # ---------- drafts ----------
    @staticmethod
    def public_item(item: dict) -> dict:
        return {"id": item["id"], "status": item["status"], "caption": item["commentary"],
                "text": item["draft"].get("text", ""), "hashtags": item["draft"].get("hashtags", []),
                "checks": item["checks"], "video_name": Path(item.get("video") or "").name,
                "publish_id": item.get("publish_id"), "error": item.get("error"),
                "created_at": item["created_at"], "ai_generated": _ai_generated(item)}

    def drafts(self, account: str = "default") -> dict:
        items = [self.public_item(i) for i in self.queue(account).load()
                 if i["status"] in ("pending", "approved", "processing", "sent_to_inbox", "failed")]
        items.sort(key=lambda i: (i["status"] != "pending", i["created_at"]), reverse=False)
        return {"drafts": items, "music_terms": MUSIC_TERMS, "branded_policy": BRANDED_POLICY}

    def creator(self, account: str = "default") -> dict:
        """Direct Post only: a FRESH creator_info, called every time the post page is shown."""
        if not self.direct:
            raise QueueError("Direct Post is switched off: this companion sends drafts to the TikTok inbox")
        c = self.make_client(self.store(check_profile(account))).creator_info()
        return dataclasses.asdict(c)

    def video_path(self, item_id: str, account: str = "default") -> Path:
        if not ID_RE.match(item_id):
            raise QueueError("bad draft id")
        video = self.queue(account).get(item_id).get("video") or ""
        if not video or not Path(video).is_file():
            raise QueueError("the video file for this draft is missing")
        return Path(video)

    def send(self, body: dict, account: str = "default") -> dict:
        """The creator's consent and send, in one step: optional caption edit (checked again),
        approval pinned to the caption and video, then the upload to the TikTok inbox."""
        item_id = str(body.get("id", ""))
        if not ID_RE.match(item_id):
            raise QueueError("bad draft id")
        mode = "direct" if body.get("mode") == "direct" else "inbox"
        if mode == "direct" and not self.direct:
            raise QueueError("Direct Post is switched off: this companion sends drafts to the TikTok inbox")
        if body.get("music_consent") is not True:
            raise QueueError("tick the box to agree to TikTok's Music Usage Confirmation before sending")
        settings = {"mode": "inbox", "music_consent": True}
        if mode == "direct":
            settings = self.direct_settings(body, account)
        acct = self.account(account)
        if not acct:
            raise AuthError(f"connect the {account} TikTok account first")
        queue = self.queue(account)
        item = queue.get(item_id)
        if item["status"] != "pending":
            raise QueueError(f"this draft is {item['status']}, only a pending draft can be sent")
        old = Caption.from_dict(item["draft"])
        text = str(body.get("text", old.text)).strip()
        if text != old.text.strip():
            cap = Caption(text=text, hashtags=old.hashtags, facts_used=old.facts_used)
            report = validate(cap, load_brief(item["brief"]))
            queue.edit(item_id, cap, report.to_list(), report.ok)
            if not report.ok:
                raise QueueError("the edited caption failed its checks: "
                                 + "; ".join(f.message for f in report.errors))
        queue.approve(item_id, acct.get("display_name") or "creator", settings)
        job = {"id": item_id, "lines": [f"Approved by {acct.get('display_name') or 'the creator'}; uploading"],
               "done": False, "result": None, "detail": ""}
        with self.lock:
            self.jobs[(account, item_id)] = job
        threading.Thread(target=self._run_publish, args=(item_id, account), daemon=True).start()
        return {"started": True, "id": item_id}

    def direct_settings(self, body: dict, account: str) -> dict:
        """What the creator chose on the Direct Post page, checked against a fresh creator_info."""
        creator = self.make_client(self.store(account)).creator_info()
        privacy = str(body.get("privacy_level") or "")
        if not privacy:
            raise QueueError("choose who can view this video; there is no default")
        if privacy not in creator.privacy_level_options:
            raise QueueError(f"{privacy} is not one of this account's privacy options")
        if not self.audited and privacy != "SELF_ONLY":
            raise QueueError("until TikTok audits this app, posts can only be 'Only me' (SELF_ONLY)")
        disclose = body.get("disclose_commercial") is True
        settings = {"mode": "direct", "privacy_level": privacy, "music_consent": True,
                    "allow_comment": body.get("allow_comment") is True and not creator.comment_disabled,
                    "allow_duet": body.get("allow_duet") is True and not creator.duet_disabled,
                    "allow_stitch": body.get("allow_stitch") is True and not creator.stitch_disabled,
                    "disclose_commercial": disclose,
                    "your_brand": disclose and body.get("your_brand") is True,
                    "branded_content": disclose and body.get("branded_content") is True}
        if settings["branded_content"] and body.get("branded_consent") is not True:
            raise QueueError(consent_line(settings).rstrip(".") + " is needed to post branded content")
        return settings

    def _run_publish(self, item_id: str, account: str = "default") -> None:
        job = self.jobs[(account, item_id)]

        def say(line: str) -> None:
            with self.lock:
                job["lines"].append(line)
        try:
            client = self.make_client(self.store(account))
            run = self.publisher(self.queue(account), PostedLog(self.dir(account) / "posted-log.jsonl"),
                                 load_brief, client, direct_enabled=self.direct, audited=self.audited,
                                 only=item_id, say=say)
            outcome = run.outcomes[-1] if run.outcomes else None
            with self.lock:
                job["result"] = outcome.result if outcome else "nothing_sent"
                job["detail"] = outcome.detail if outcome else ""
        except (TikTokError, TokenStoreError, QueueError) as exc:
            with self.lock:
                job["result"], job["detail"] = "failed", str(exc)
        finally:
            with self.lock:
                job["done"] = True

    def job(self, item_id: str, account: str = "default") -> dict:
        with self.lock:
            job = self.jobs.get((account, item_id))
            if not job:
                raise QueueError("no send in progress for this draft")
            return json.loads(json.dumps(job))


def _ai_generated(item: dict) -> bool:
    try:
        return bool(load_brief(item["brief"]).ai_generated)
    except Exception:       # a missing or broken brief only hides the label; the send checks the brief again
        return False


def make_handler(app: App, allowed_origins) -> type:
    allowed = set(allowed_origins)

    class Handler(BaseHTTPRequestHandler):
        server_version = "ContentPostingClient"

        def log_message(self, fmt, *args):      # no request log: URLs can carry one-time codes
            pass

        def _origin_ok(self) -> bool:
            return self.headers.get("Origin", "") in allowed

        def _cors(self) -> None:
            origin = self.headers.get("Origin", "")
            if origin in allowed:
                self.send_header("Access-Control-Allow-Origin", origin)
                self.send_header("Vary", "Origin")
                self.send_header("Access-Control-Allow-Headers", "Content-Type, Range")
                self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
                self.send_header("Access-Control-Allow-Private-Network", "true")
                self.send_header("Access-Control-Expose-Headers", "Content-Range, Accept-Ranges, Content-Length")

        def _json(self, code: int, payload: dict) -> None:
            data = json.dumps(payload).encode("utf-8")
            self.send_response(code)
            self._cors()
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        def _body(self) -> dict:
            n = int(self.headers.get("Content-Length") or 0)
            if n > 100_000:
                raise QueueError("request too large")
            raw = self.rfile.read(n) if n else b"{}"
            try:
                data = json.loads(raw.decode("utf-8") or "{}")
            except ValueError:
                raise QueueError("request body is not JSON")
            return data if isinstance(data, dict) else {}

        def _account(self, body: Optional[dict] = None) -> str:
            """The account the page is working on: ?account=NAME, or "account" in a POST body."""
            name = (body or {}).get("account") or parse_qs(urlparse(self.path).query).get("account", ["default"])[0]
            return str(name).lower()

        def _guard(self) -> bool:
            if not self._origin_ok():
                self._json(403, {"error": "this page is not allowed to use the companion"})
                return False
            return True

        def _run(self, fn) -> None:
            try:
                self._json(200, fn())
            except AuthError as exc:
                self._json(401, {"error": str(exc)})
            except (QueueError, TokenStoreError) as exc:
                self._json(400, {"error": str(exc)})
            except TikTokError as exc:
                self._json(502, {"error": str(exc)})

        def do_OPTIONS(self):
            self.send_response(204 if self._origin_ok() else 403)
            self._cors()
            self.send_header("Content-Length", "0")
            self.end_headers()

        def do_GET(self):
            path = urlparse(self.path).path
            if path == "/health":                     # no data, so any page may check it is running
                self._json(200, {"ok": True, "app": "Content Posting Client companion"})
                return
            if not self._guard():
                return
            account = self._account()
            if path == "/api/status":
                self._run(lambda: app.status(account))
            elif path == "/api/accounts":
                self._run(app.accounts)
            elif path == "/api/creator":
                self._run(lambda: app.creator(account))
            elif path == "/api/drafts":
                self._run(lambda: app.drafts(account))
            elif path.startswith("/api/job/"):
                self._run(lambda: app.job(path.rsplit("/", 1)[-1], account))
            elif path.startswith("/api/video/"):
                self._video(path.rsplit("/", 1)[-1], account)
            else:
                self._json(404, {"error": "not found"})

        def do_POST(self):
            path = urlparse(self.path).path
            if not self._guard():
                return
            try:
                body = self._body()
            except QueueError as exc:
                self._json(400, {"error": str(exc)})
                return
            account = self._account(body)
            routes = {"/api/auth/start": lambda: app.auth_start(account),
                      "/api/auth/finish": lambda: app.auth_finish(body),
                      "/api/signout": lambda: app.sign_out(account), "/api/send": lambda: app.send(body, account)}
            if path in routes:
                self._run(routes[path])
            else:
                self._json(404, {"error": "not found"})

        def _video(self, item_id: str, account: str = "default") -> None:
            try:
                path = app.video_path(item_id, account)
            except (QueueError, TokenStoreError) as exc:
                self._json(404, {"error": str(exc)})
                return
            size = path.stat().st_size
            start, end = 0, size - 1
            m = re.match(r"bytes=(\d*)-(\d*)$", self.headers.get("Range", ""))
            if m and (m.group(1) or m.group(2)):
                if m.group(1):
                    start = int(m.group(1))
                    end = min(int(m.group(2)), size - 1) if m.group(2) else size - 1
                else:
                    start = max(0, size - int(m.group(2)))
                self.send_response(206)
                self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            else:
                self.send_response(200)
            self._cors()
            self.send_header("Content-Type", mimetypes.guess_type(path.name)[0] or "video/mp4")
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", str(end - start + 1))
            self.end_headers()
            with open(path, "rb") as fh:
                fh.seek(start)
                self.wfile.write(fh.read(end - start + 1))

    return Handler


def serve(app: App, port: int = 8787, origins=None) -> None:
    origins = origins or [o.strip() for o in os.environ.get("TT_ALLOWED_ORIGINS", "").split(",") if o.strip()] \
        or list(DEFAULT_ORIGINS)
    httpd = ThreadingHTTPServer(("127.0.0.1", port), make_handler(app, origins))
    print(f"Companion running on http://127.0.0.1:{port} for {', '.join(origins)}. "
          "Open the web app on the website; press Ctrl+C to stop.")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
