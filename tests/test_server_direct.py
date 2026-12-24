"""Direct Post on the web app's companion: only when switched on, and only with the choices TikTok's
Content Sharing Guidelines say the creator must make on the page (checked again on the server)."""
import time

import pytest

from tt_poster.tiktok import CreatorInfo, PostingBlocked, UserInfo

from .test_server import js, setup  # noqa: F401  (the fixture)


class DirectClient:
    def __init__(self, options=("FOLLOWER_OF_CREATOR", "MUTUAL_FOLLOW_FRIENDS", "SELF_ONLY"),
                 comment_off=False, blocked=False):
        self.options, self.comment_off, self.blocked = list(options), comment_off, blocked

    def user_info(self):
        return UserInfo(open_id="oid", display_name="Desk Shop", avatar_url="", union_id="u")

    def creator_info(self):
        if self.blocked:
            raise PostingBlocked("spam_risk_too_many_posts")
        return CreatorInfo(username="deskshop", nickname="Desk Shop", privacy_level_options=self.options,
                           comment_disabled=self.comment_off, duet_disabled=False, stitch_disabled=False,
                           max_video_post_duration_sec=600, avatar_url="https://example/a.jpg")


@pytest.fixture
def direct(setup):  # noqa: F811
    setup.app.direct = True
    setup.client = DirectClient()
    setup.app.make_client = lambda store: setup.client
    return setup


def wait(base, iid):
    for _ in range(50):
        job = js(base, f"/api/job/{iid}")[1]
        if job["done"]:
            return job
        time.sleep(0.05)
    raise AssertionError("job never finished")


def test_direct_is_off_by_default(setup):  # noqa: F811
    status = js(setup.base, "/api/status")[1]
    assert status["direct"] is False and "video.publish" not in status["scopes"]
    assert "video.publish" not in js(setup.base, "/api/auth/start", {})[1]["url"]
    code, body = js(setup.base, "/api/creator")
    assert code == 400 and "switched off" in body["error"]
    code, body = js(setup.base, "/api/send", {"id": setup.item["id"], "music_consent": True, "mode": "direct",
                                              "privacy_level": "SELF_ONLY"})
    assert code == 400 and "switched off" in body["error"] and setup.queue.get(setup.item["id"])["status"] == "pending"


def test_direct_asks_for_video_publish_and_refuses_if_unticked(direct):
    assert "video.publish" in js(direct.base, "/api/status")[1]["scopes"]
    url = js(direct.base, "/api/auth/start", {})[1]["url"]
    assert "scope=user.info.basic%2Cvideo.upload%2Cvideo.publish" in url
    state = dict(p.split("=", 1) for p in url.split("?", 1)[1].split("&"))["state"]
    code, body = js(direct.base, "/api/auth/finish", {"code": "c", "state": state,
                                                      "scopes": "user.info.basic,video.upload"})
    assert code == 401 and "video.publish" in body["error"] and not direct.state.exchanged


def test_creator_info_is_fresh_and_has_the_nickname(direct):
    code, body = js(direct.base, "/api/creator")
    assert code == 200 and body["nickname"] == "Desk Shop" and body["max_video_post_duration_sec"] == 600
    direct.client.blocked = True
    code, body = js(direct.base, "/api/creator")
    assert code == 502 and "spam_risk" in body["error"]


def test_privacy_has_no_default_and_must_be_offered(direct):
    iid = direct.item["id"]
    base = {"id": iid, "music_consent": True, "mode": "direct"}
    code, body = js(direct.base, "/api/send", base)
    assert code == 400 and "no default" in body["error"]
    code, body = js(direct.base, "/api/send", {**base, "privacy_level": "PUBLIC_TO_EVERYONE"})
    assert code == 400 and "not one of" in body["error"]
    code, body = js(direct.base, "/api/send", {**base, "privacy_level": "FOLLOWER_OF_CREATOR"})
    assert code == 400 and "Only me" in body["error"]          # unaudited app
    assert direct.queue.get(iid)["status"] == "pending" and not direct.state.published


def test_interactions_off_unless_ticked_and_greyed_ones_stay_off(direct):
    direct.client.comment_off = True
    iid = direct.item["id"]
    code, _ = js(direct.base, "/api/send", {"id": iid, "music_consent": True, "mode": "direct",
                                            "privacy_level": "SELF_ONLY", "allow_comment": True, "allow_duet": True})
    assert code == 200
    assert wait(direct.base, iid)["done"]
    s = direct.queue.get(iid)["post_settings"]
    assert s["mode"] == "direct" and s["privacy_level"] == "SELF_ONLY"
    assert s["allow_comment"] is False and s["allow_duet"] is True and s["allow_stitch"] is False
    assert s["disclose_commercial"] is False and s["branded_content"] is False


def test_disclosure_rules(direct):
    iid = direct.item["id"]
    base = {"id": iid, "music_consent": True, "mode": "direct"}
    code, body = js(direct.base, "/api/send", {**base, "privacy_level": "SELF_ONLY", "disclose_commercial": True})
    assert code == 400 and "promotes yourself, a third party, or both" in body["error"]
    code, body = js(direct.base, "/api/send", {**base, "privacy_level": "SELF_ONLY", "disclose_commercial": True,
                                               "branded_content": True, "branded_consent": True})
    assert code == 400 and "cannot be set to private" in body["error"]
    direct.app.audited = True
    direct.client.options = ["PUBLIC_TO_EVERYONE", "SELF_ONLY"]
    code, body = js(direct.base, "/api/send", {**base, "privacy_level": "PUBLIC_TO_EVERYONE",
                                               "disclose_commercial": True, "branded_content": True})
    assert code == 400 and "Branded Content Policy" in body["error"]
    code, _ = js(direct.base, "/api/send", {**base, "privacy_level": "PUBLIC_TO_EVERYONE", "disclose_commercial": True,
                                            "your_brand": True, "branded_content": True, "branded_consent": True})
    assert code == 200 and wait(direct.base, iid)["done"]
    s = direct.queue.get(iid)["post_settings"]
    assert s["your_brand"] and s["branded_content"] and s["privacy_level"] == "PUBLIC_TO_EVERYONE"


def test_publisher_gets_direct_and_audit_flags(direct):
    seen = {}
    old = direct.app.publisher

    def spy(*a, **kw):
        seen.update(kw)
        return old(*a, **kw)
    direct.app.publisher = spy
    iid = direct.item["id"]
    js(direct.base, "/api/send", {"id": iid, "music_consent": True, "mode": "direct", "privacy_level": "SELF_ONLY"})
    wait(direct.base, iid)
    assert seen["direct_enabled"] is True and seen["audited"] is False
