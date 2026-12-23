import json
import threading
import time
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from types import SimpleNamespace

import pytest

from tt_poster import server
from tt_poster.draft import Caption
from tt_poster.publisher import Outcome, PublishRun
from tt_poster.queue import ApprovalQueue
from tt_poster.tiktok import AuthError, UserInfo
from tt_poster.video import file_digest

from .conftest import BRIEF_TEXT, GOOD_CAPTION

ORIGIN = "https://parishsynthmind.github.io"


class FakeClient:
    def __init__(self, signed_in=True):
        self.signed_in = signed_in

    def user_info(self):
        if not self.signed_in:
            raise AuthError("access_token_invalid")
        return UserInfo(open_id="oid", display_name="Desk Shop", avatar_url="https://example/a.jpg", union_id="u")


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setenv("TIKTOK_TOKEN_STORE", "file")
    monkeypatch.setenv("TIKTOK_TOKEN_FILE", str(tmp_path / "tok.json"))
    monkeypatch.setenv("TIKTOK_CLIENT_KEY", "ck")
    monkeypatch.setenv("TIKTOK_CLIENT_SECRET", "cs")
    (tmp_path / "tok.json").write_text(json.dumps({"access_token": "act.valid", "refresh_token": "rft.one"}))
    brief = tmp_path / "desk.md"
    brief.write_text(BRIEF_TEXT)
    video = tmp_path / "clip.mp4"
    video.write_bytes(b"\x00" * 4096)
    q = ApprovalQueue(tmp_path / "queue" / "queue.json")
    cap = Caption(text=GOOD_CAPTION, hashtags=["standingdesk"])
    item = q.add(str(brief), cap, [], True, video=str(video), video_digest=file_digest(video))
    state = SimpleNamespace(signed_in=True, exchanged=[], published=[], revoked=[])

    def exchange(code, ck, cs, redirect):
        state.exchanged.append((code, ck, cs, redirect))
        return {"access_token": "act.x", "refresh_token": "rft.x", "open_id": "oid", "expires_in": 86400,
                "refresh_expires_in": 86400 * 365, "scope": "user.info.basic,video.upload"}

    def publisher(queue, log, load_brief, client, only=None, say=print, **kw):
        state.published.append(only)
        say("  status: SEND_TO_USER_INBOX")
        queue.mark_result(only, "sent_to_inbox", "pub1")
        return PublishRun([Outcome(only, "sent_to_inbox", "publish_id pub1")])

    app = server.App(tmp_path / "queue", "https://example.github.io/cb/",
                     make_client=lambda store: FakeClient(state.signed_in), exchange=exchange,
                     revoker=lambda *a: state.revoked.append(a), publisher=publisher)
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.make_handler(app, [ORIGIN]))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    yield SimpleNamespace(app=app, base=base, state=state, item=item, queue=q, video=video)
    httpd.shutdown()


def req(base, path, body=None, origin=ORIGIN, headers=None):
    h = dict(headers or {})
    if origin:
        h["Origin"] = origin
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        h["Content-Type"] = "application/json"
    r = urllib.request.Request(base + path, data=data, headers=h, method="POST" if body is not None else "GET")
    try:
        with urllib.request.urlopen(r) as resp:
            raw = resp.read()
            return resp.status, dict(resp.headers), raw
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers), e.read()


def js(base, path, body=None, **kw):
    code, headers, raw = req(base, path, body, **kw)
    return code, json.loads(raw)


def test_health_open_but_api_needs_our_origin(setup):
    assert js(setup.base, "/health", origin=None)[0] == 200
    code, body = js(setup.base, "/api/status", origin="https://evil.example")
    assert code == 403
    code, body = js(setup.base, "/api/status", origin=None)
    assert code == 403


def test_cors_preflight_allows_private_network_for_our_origin(setup):
    r = urllib.request.Request(setup.base + "/api/send", method="OPTIONS",
                               headers={"Origin": ORIGIN, "Access-Control-Request-Private-Network": "true"})
    with urllib.request.urlopen(r) as resp:
        assert resp.status == 204
        assert resp.headers["Access-Control-Allow-Origin"] == ORIGIN
        assert resp.headers["Access-Control-Allow-Private-Network"] == "true"


def test_status_shows_account_without_secrets(setup):
    code, body = js(setup.base, "/api/status")
    assert code == 200 and body["signed_in"] and body["account"]["display_name"] == "Desk Shop"
    assert "union_id" not in body["account"]
    setup.state.signed_in = False
    assert js(setup.base, "/api/status")[1]["signed_in"] is False


def test_sign_in_round_trip_checks_state_and_never_returns_the_secret(setup):
    code, body = js(setup.base, "/api/auth/start", {})
    assert code == 200
    url = body["url"]
    assert "scope=user.info.basic%2Cvideo.upload" in url and "cs" not in url.split("client_key")[0]
    state = dict(p.split("=", 1) for p in url.split("?", 1)[1].split("&"))["state"]
    code, body = js(setup.base, "/api/auth/finish", {"code": "abc", "state": "forged"})
    assert code == 401 and not setup.state.exchanged
    code, body = js(setup.base, "/api/auth/finish", {"code": "abc", "state": state,
                                                     "scopes": "user.info.basic,video.upload"})
    assert code == 200 and body["account"]["display_name"] == "Desk Shop"
    assert setup.state.exchanged == [("abc", "ck", "cs", "https://example.github.io/cb/")]
    assert "cs" not in json.dumps(body) and "act.x" not in json.dumps(body)
    # a state works once only
    assert js(setup.base, "/api/auth/finish", {"code": "abc", "state": state})[0] == 401


def test_finish_refuses_when_upload_scope_was_unticked(setup):
    url = js(setup.base, "/api/auth/start", {})[1]["url"]
    state = dict(p.split("=", 1) for p in url.split("?", 1)[1].split("&"))["state"]
    code, body = js(setup.base, "/api/auth/finish", {"code": "abc", "state": state, "scopes": "user.info.basic"})
    assert code == 401 and "video.upload" in body["error"] and not setup.state.exchanged


def test_drafts_and_video_with_range(setup):
    code, body = js(setup.base, "/api/drafts")
    assert code == 200 and body["drafts"][0]["id"] == setup.item["id"]
    assert body["drafts"][0]["video_name"] == "clip.mp4" and "video" not in body["drafts"][0]
    code, headers, raw = req(setup.base, f"/api/video/{setup.item['id']}", headers={"Range": "bytes=0-99"})
    assert code == 206 and len(raw) == 100 and headers["Content-Range"] == "bytes 0-99/4096"
    assert req(setup.base, "/api/video/../../etc")[0] == 404


def test_send_needs_consent_then_approves_and_uploads(setup):
    iid = setup.item["id"]
    code, body = js(setup.base, "/api/send", {"id": iid, "music_consent": False})
    assert code == 400 and "Music Usage Confirmation" in body["error"]
    assert setup.queue.get(iid)["status"] == "pending"
    code, body = js(setup.base, "/api/send", {"id": iid, "music_consent": True})
    assert code == 200
    for _ in range(50):
        job = js(setup.base, f"/api/job/{iid}")[1]
        if job["done"]:
            break
        time.sleep(0.05)
    assert job["result"] == "sent_to_inbox" and setup.state.published == [iid]
    item = setup.queue.get(iid)
    assert item["approved_by"] == "Desk Shop" and item["post_settings"]["music_consent"] is True


def test_send_with_edited_caption_rechecks_it(setup):
    iid = setup.item["id"]
    code, body = js(setup.base, "/api/send", {"id": iid, "music_consent": True,
                                              "text": "The cheapest standing desk anywhere."})
    assert code == 400 and "failed its checks" in body["error"]
    assert setup.queue.get(iid)["status"] == "failed" and not setup.state.published


def test_send_refused_when_not_signed_in(setup):
    setup.state.signed_in = False
    code, body = js(setup.base, "/api/send", {"id": setup.item["id"], "music_consent": True})
    assert code == 401 and setup.queue.get(setup.item["id"])["status"] == "pending"


def test_sign_out_revokes(setup):
    code, body = js(setup.base, "/api/signout", {})
    assert code == 200 and body == {"signed_in": False} and setup.state.revoked
