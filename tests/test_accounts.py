"""Multi-account: four TikTok accounts, one app, tokens that never overwrite each other."""
import json
import time

import pytest
import responses

from tt_poster import cli, server
from tt_poster.tiktok import UserInfo
from tt_poster.tokens import (FileTokenStore, KeychainTokenStore, TokenStoreError, describe_profile, make_store,
                              save_token_response)

from .conftest import API, USER, ok
from .test_video_tokens import TOKEN_RESPONSE, FakeSecurity


@pytest.fixture(autouse=True)
def _prod_app_keys(monkeypatch):
    monkeypatch.setenv("TIKTOK_PROD_CLIENT_KEY", "ck")
    monkeypatch.setenv("TIKTOK_PROD_CLIENT_SECRET", "cs")


def test_default_profile_keeps_the_original_keychain_names():
    sec = FakeSecurity()
    store = KeychainTokenStore(runner=sec)
    save_token_response(store, TOKEN_RESPONSE, now=1000)
    assert "tiktok-refresh-token" in sec.items and "tiktok-access-token" in sec.items


def test_each_profile_has_its_own_keychain_items_and_shares_the_app_keys():
    sec = FakeSecurity()
    sec.items["tiktok-prod-client-key"], sec.items["tiktok-prod-client-secret"] = "ck", "cs"
    stores = {n: KeychainTokenStore(runner=sec, profile=n) for n in ("mooncub", "plainspoken", "caserecord", "builds")}
    for i, (name, store) in enumerate(stores.items()):
        save_token_response(store, dict(TOKEN_RESPONSE, access_token=f"act.{name}", refresh_token=f"rft.{name}",
                                        open_id=f"oid-{i}"), now=1000)
    assert sec.items["tiktok-mooncub-access-token"] == "act.mooncub"
    assert sec.items["tiktok-builds-refresh-token"] == "rft.builds"
    for name, store in stores.items():
        assert store.get("refresh_token") == f"rft.{name}"
        assert store.get("client_key") == "ck" and store.get("client_secret") == "cs"
    assert "tiktok-mooncub-client-key" not in sec.items and "tiktok-access-token" not in sec.items


def test_unknown_profile_is_refused():
    with pytest.raises(TokenStoreError, match="unknown account"):
        KeychainTokenStore(runner=FakeSecurity(), profile="x; rm")
    with pytest.raises(TokenStoreError):
        make_store("file", "nope")


def test_file_store_one_file_per_profile(tmp_path):
    path = tmp_path / "tok.json"
    env = {"TIKTOK_PROD_CLIENT_KEY": "ck"}
    a, b = (FileTokenStore(path, environ=env, profile=p) for p in ("mooncub", "builds"))
    save_token_response(a, dict(TOKEN_RESPONSE, refresh_token="rft.a"))
    save_token_response(b, dict(TOKEN_RESPONSE, refresh_token="rft.b"))
    assert a.get("refresh_token") == "rft.a" and b.get("refresh_token") == "rft.b"
    assert (tmp_path / "tok.mooncub.json").exists() and (tmp_path / "tok.builds.json").exists()
    assert a.get("client_key") == "ck"
    assert describe_profile(a)["connected"] and "rft" not in json.dumps(describe_profile(a))


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("QUEUE_DIR", str(tmp_path / "queue"))
    monkeypatch.setenv("TIKTOK_TOKEN_STORE", "file")
    monkeypatch.setenv("TIKTOK_TOKEN_FILE", str(tmp_path / "tok.json"))
    monkeypatch.setenv("TIKTOK_CLIENT_KEY", "ck")
    monkeypatch.setenv("TIKTOK_CLIENT_SECRET", "cs")
    monkeypatch.delenv("TIKTOK_ACCOUNT", raising=False)
    return tmp_path


def sign_in(path, now=None, **extra):
    now = int(now or time.time())
    path.write_text(json.dumps(dict({"access_token": "act.valid", "refresh_token": "rft.one", "open_id": "oid",
                                     "expires_at": str(now + 3600),
                                     "refresh_expires_at": str(now + 86400 * 100)}, **extra)))


def test_accounts_command_lists_each_profile_without_token_values(env, capsys):
    sign_in(env / "tok.builds.json")
    (env / "queue" / "builds").mkdir(parents=True)
    (env / "queue" / "builds" / "account.json").write_text(json.dumps({"display_name": "Synthetic AI"}))
    assert cli.main(["accounts"]) == 0
    out = capsys.readouterr().out
    lines = {ln.split()[0]: ln for ln in out.splitlines()[1:]}
    assert set(lines) == {"mooncub", "plainspoken", "caserecord", "builds"}   # unused default is hidden
    assert "yes" in lines["builds"] and "Synthetic AI" in lines["builds"] and "100 days" in lines["builds"]
    assert "no" in lines["mooncub"] and "rft" not in out and "act." not in out
    assert cli.main(["accounts", "--all"]) == 0
    assert "default" in capsys.readouterr().out


def test_account_flag_picks_the_store_and_the_queue_folder(env):
    args = cli.build_parser().parse_args(["list", "--account", "builds"])
    assert cli._acct(args) == "builds"
    assert cli._queue_dir("builds") == env / "queue" / "builds" and cli._queue_dir() == env / "queue"
    assert cli.build_parser().parse_args(["whoami"]).account == "default"
    with pytest.raises(SystemExit):
        cli.build_parser().parse_args(["whoami", "--account", "nope"])


@responses.activate
def test_whoami_uses_that_accounts_tokens_only(env, capsys):
    sign_in(env / "tok.plainspoken.json", access_token="act.plain")
    responses.get(API + "/v2/user/info/", json=ok(USER))
    assert cli.main(["whoami", "--account", "plainspoken"]) == 0
    assert responses.calls[0].request.headers["Authorization"] == "Bearer act.plain"
    assert (env / "queue" / "plainspoken" / "account.json").exists()
    assert cli.main(["whoami", "--account", "builds"]) != 0        # nothing saved for builds
    assert "auth --account builds" in capsys.readouterr().err


@responses.activate
def test_refresh_rotation_is_saved_per_profile(env):
    now = int(time.time())
    sign_in(env / "tok.mooncub.json", access_token="act.m", refresh_token="rft.m1")
    sign_in(env / "tok.builds.json", now=now, access_token="act.b", refresh_token="rft.b1", expires_at="100")
    responses.post(API + "/v2/oauth/token/", json={
        "access_token": "act.b2", "expires_in": 86400, "open_id": "oid", "refresh_expires_in": 31536000,
        "refresh_token": "rft.b2", "scope": "user.info.basic,video.upload", "token_type": "Bearer"})
    cli.make_client(make_store("file", "builds"))
    assert json.loads((env / "tok.builds.json").read_text())["refresh_token"] == "rft.b2"
    assert json.loads((env / "tok.mooncub.json").read_text())["refresh_token"] == "rft.m1"


# ---------- the web app companion ----------
class Fake:
    def __init__(self, store):
        self.name = store.profile

    def user_info(self):
        return UserInfo(open_id="oid", display_name=f"Name of {self.name}", avatar_url="", union_id="u")


@pytest.fixture
def app(env):
    exchanged = []

    def exchange(code, ck, cs, redirect):
        exchanged.append(code)
        return dict(TOKEN_RESPONSE, access_token=f"act.{code}", refresh_token=f"rft.{code}")

    a = server.App(env / "queue", "https://example.github.io/cb/", make_client=Fake, exchange=exchange)
    a.exchanged = exchanged
    return a


def state_of(url):
    return dict(p.split("=", 1) for p in url.split("?", 1)[1].split("&"))["state"]


def test_callback_saves_tokens_under_the_account_chosen_on_the_page(app, env):
    url = app.auth_start("caserecord")["url"]
    body = app.auth_finish({"code": "c1", "state": state_of(url), "scopes": "user.info.basic,video.upload"})
    assert body["profile"] == "caserecord" and body["account"]["display_name"] == "Name of caserecord"
    saved = json.loads((env / "tok.caserecord.json").read_text())
    assert saved["refresh_token"] == "rft.c1"
    assert not (env / "tok.json").exists() and not (env / "tok.builds.json").exists()


def test_two_accounts_connect_one_after_the_other_without_overwriting(app, env):
    for name, code in (("mooncub", "m"), ("builds", "b")):
        app.auth_finish({"code": code, "state": state_of(app.auth_start(name)["url"]),
                         "scopes": "user.info.basic,video.upload"})
    assert FileTokenStore(env / "tok.json", profile="mooncub").get("refresh_token") == "rft.m"
    assert FileTokenStore(env / "tok.json", profile="builds").get("refresh_token") == "rft.b"
    rows = {r["profile"]: r for r in app.accounts()["accounts"]}
    assert rows["mooncub"]["connected"] and rows["mooncub"]["display_name"] == "Name of mooncub"
    assert rows["builds"]["connected"] and not rows["plainspoken"]["connected"]
    assert app.status("builds")["account"]["display_name"] == "Name of builds"
    assert app.status("builds")["profile"] == "builds"


def test_unknown_account_is_refused_by_the_companion(app):
    with pytest.raises(TokenStoreError):
        app.auth_start("evil")
    with pytest.raises(TokenStoreError):
        app.status("../x")


def test_default_profile_uses_sandbox_keys_and_named_profiles_use_production(monkeypatch):
    monkeypatch.delenv("TT_APP_MODE", raising=False)
    sec = FakeSecurity()
    sec.items.update({"tiktok-client-key": "sbk", "tiktok-client-secret": "sbs",
                      "tiktok-prod-client-key": "pk", "tiktok-prod-client-secret": "ps"})
    d = KeychainTokenStore(runner=sec)
    m = KeychainTokenStore(runner=sec, profile="mooncub")
    assert (d.mode, d.get("client_key"), d.get("client_secret")) == ("sandbox", "sbk", "sbs")
    assert (m.mode, m.get("client_key"), m.get("client_secret")) == ("production", "pk", "ps")
    assert describe_profile(m)["mode"] == "production" and describe_profile(d)["mode"] == "sandbox"


def test_app_mode_override_and_bad_value(monkeypatch):
    sec = FakeSecurity()
    sec.items.update({"tiktok-client-key": "sbk", "tiktok-prod-client-key": "pk"})
    monkeypatch.setenv("TT_APP_MODE", "sandbox")
    assert KeychainTokenStore(runner=sec, profile="mooncub").get("client_key") == "sbk"
    monkeypatch.setenv("TT_APP_MODE", "production")
    assert KeychainTokenStore(runner=sec).get("client_key") == "pk"
    monkeypatch.setenv("TT_APP_MODE", "live")
    with pytest.raises(TokenStoreError, match="TT_APP_MODE"):
        KeychainTokenStore(runner=sec)


def test_file_store_production_env_names(monkeypatch, tmp_path):
    monkeypatch.delenv("TT_APP_MODE", raising=False)
    env = {"TIKTOK_CLIENT_KEY": "sbk", "TIKTOK_PROD_CLIENT_KEY": "pk"}
    assert FileTokenStore(tmp_path / "t.json", environ=env, profile="builds").get("client_key") == "pk"
    assert FileTokenStore(tmp_path / "t.json", environ=env).get("client_key") == "sbk"
