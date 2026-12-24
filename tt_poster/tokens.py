"""Where the TikTok credentials live.

TikTok access tokens last about 2 hours and refresh tokens about 180 days. Refresh tokens
ROTATE: each refresh hands back a new one and the old one stops working, so the new token is
saved the moment it arrives, before any other call. Lose it and the owner has to sign in again.

- KeychainTokenStore: macOS Keychain generic-password items (used on the build machine).
- FileTokenStore: environment variables for the app keys plus a 0600 JSON file for the tokens.
Token values are never printed, logged or put in an error message.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import time
from pathlib import Path
from typing import Optional, Protocol

PROFILES = ("default", "mooncub", "plainspoken", "caserecord", "builds")
SHARED = ("client_key", "client_secret")     # the app's own keys: one set for every account
KEYS = ("client_key", "client_secret", "access_token", "refresh_token", "expires_at",
        "refresh_expires_at", "open_id")
WRITABLE = KEYS[2:]
ENV_NAMES = {k: f"TIKTOK_{k.upper()}" for k in KEYS}
MODES = ("sandbox", "production")


def app_mode(profile: str = "default", environ=None) -> str:
    """Which TikTok app keys a profile signs in with. TikTok refuses real accounts on the sandbox
    keys ("non_sandbox_target"), so the four named accounts use the PRODUCTION keys and 'default'
    stays on the sandbox keys. TT_APP_MODE=sandbox|production overrides every profile."""
    env = os.environ if environ is None else environ
    forced = (env.get("TT_APP_MODE") or "").strip().lower()
    if forced:
        if forced not in MODES:
            raise TokenStoreError("TT_APP_MODE must be sandbox or production")
        return forced
    return "sandbox" if check_profile(profile) == "default" else "production"
SAFE_VALUE = re.compile(r"^[A-Za-z0-9._\-~+/=:!*]+$")


class TokenStoreError(RuntimeError):
    pass


class TokenStore(Protocol):
    def get(self, key: str) -> str: ...

    def save(self, **values: str) -> None: ...


def _check(key: str, value: str) -> None:
    if key not in WRITABLE:
        raise TokenStoreError(f"{key} is not something this tool writes")
    if not value or not SAFE_VALUE.match(value):
        raise TokenStoreError(f"refusing to store a {key} with unexpected characters")


def check_profile(profile: str) -> str:
    profile = (profile or "default").strip().lower()
    if profile not in PROFILES:
        raise TokenStoreError(f"unknown account {profile!r}; choose one of {', '.join(PROFILES)}")
    return profile


def profile_prefix(profile: str, prefix: str = "tiktok-") -> str:
    """Keychain item prefix for a profile's own tokens: 'default' keeps the original names."""
    profile = check_profile(profile)
    return prefix if profile == "default" else f"{prefix}{profile}-"


class KeychainTokenStore:
    """Each profile keeps its own tokens (tiktok-mooncub-access-token, ...); client_key and
    client_secret are the app's: tiktok-client-key / -secret in sandbox mode, and
    tiktok-prod-client-key / -secret in production mode (see app_mode)."""

    def __init__(self, account: str = "neo", prefix: str = "tiktok-", runner=subprocess.run,
                 profile: str = "default"):
        self.account = account
        self.profile = check_profile(profile)
        self.prefix = prefix
        self.token_prefix = profile_prefix(self.profile, prefix)
        self.run = runner
        self.mode = app_mode(self.profile)

    def item(self, key: str) -> str:
        if key in SHARED:
            return self.prefix + ("prod-" if self.mode == "production" else "") + key.replace("_", "-")
        return self.token_prefix + key.replace("_", "-")

    def get(self, key: str) -> str:
        proc = self.run(["security", "find-generic-password", "-a", self.account, "-s", self.item(key), "-w"],
                        capture_output=True, text=True)
        value = (proc.stdout or "").strip()
        if proc.returncode != 0 or not value:
            raise TokenStoreError(f"Keychain item {self.item(key)!r} (account {self.account!r}) not found")
        return value

    def save(self, **values: str) -> None:
        for key, value in values.items():
            _check(key, value)
        # The rotating refresh token goes first, so a failure part way never loses it.
        for key in sorted(values, key=lambda k: k != "refresh_token"):
            cmd = f'add-generic-password -U -a "{self.account}" -s "{self.item(key)}" -w "{values[key]}"\n'
            proc = self.run(["security", "-i"], input=cmd, capture_output=True, text=True)
            if proc.returncode != 0:
                raise TokenStoreError(f"could not write {key} to the Keychain")


class FileTokenStore:
    """One token file per profile (.tiktok_token.json for default, .tiktok_token.builds.json ...)."""

    def __init__(self, path: str | Path = ".tiktok_token.json", environ=None, profile: str = "default"):
        self.profile = check_profile(profile)
        path = Path(path)
        self.path = path if self.profile == "default" else path.with_name(f"{path.stem}.{self.profile}{path.suffix}")
        self.environ = os.environ if environ is None else environ
        self.mode = app_mode(self.profile, self.environ)

    def _file(self) -> dict:
        if self.path.exists():
            return json.loads(self.path.read_text())
        return {}

    def get(self, key: str) -> str:
        env_name = ENV_NAMES[key]
        if key in SHARED and self.mode == "production":
            env_name = env_name.replace("TIKTOK_", "TIKTOK_PROD_", 1)
        value = self._file().get(key) or self.environ.get(env_name, "")
        if not value:
            raise TokenStoreError(f"{env_name} is not set and {self.path} has no {key}")
        return value

    def save(self, **values: str) -> None:
        for key, value in values.items():
            _check(key, value)
        data = self._file()
        data.update(values)
        tmp = self.path.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as fh:
            json.dump(data, fh)
        os.replace(tmp, self.path)


def seconds_left(store: TokenStore, key: str = "expires_at", now: Optional[float] = None) -> float:
    try:
        return float(store.get(key)) - (time.time() if now is None else now)
    except (TokenStoreError, ValueError):
        return -1.0


def save_token_response(store: TokenStore, data: dict, now: Optional[float] = None) -> None:
    """Persist a /v2/oauth/token/ response (code exchange or refresh)."""
    now = time.time() if now is None else now
    store.save(refresh_token=data["refresh_token"], access_token=data["access_token"],
               expires_at=str(int(now + int(data["expires_in"]))),
               refresh_expires_at=str(int(now + int(data["refresh_expires_in"]))),
               open_id=data["open_id"])


def make_store(kind: str = "", profile: str = "default") -> TokenStore:
    kind = kind or os.environ.get("TIKTOK_TOKEN_STORE", "keychain")
    if kind == "keychain":
        return KeychainTokenStore(account=os.environ.get("TIKTOK_KEYCHAIN_ACCOUNT", "neo"), profile=profile)
    if kind == "file":
        return FileTokenStore(os.environ.get("TIKTOK_TOKEN_FILE", ".tiktok_token.json"), profile=profile)
    raise TokenStoreError("TIKTOK_TOKEN_STORE must be keychain or file")


def describe_profile(store: TokenStore, now: Optional[float] = None) -> dict:
    """Connected or not, and when the sign-in lapses. Never returns a token value."""
    left = seconds_left(store, "refresh_expires_at", now)
    return {"mode": getattr(store, "mode", "sandbox"), "connected": left > 0,
            "access_seconds_left": max(seconds_left(store, now=now), 0),
            "refresh_days_left": max(left, 0) / 86400}
