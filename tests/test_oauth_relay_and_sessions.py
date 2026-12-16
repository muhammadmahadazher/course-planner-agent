"""Security & functional tests for Hosted OAuth Relay, localhost callback validation, and multi-user session isolation."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

from fastapi.testclient import TestClient

from gui.server import create_app
from services.calendar_service import CalendarManager, validate_local_relay_callback
from services.config import AppConfig


def test_relay_callback_strictly_allows_loopback_only():
    assert validate_local_relay_callback("http://127.0.0.1:8000/auth/google/relay-callback")[0] is True
    assert validate_local_relay_callback("http://localhost:8000/auth/google/relay-callback")[0] is True

    # must reject external domains, https non-localhost, wrong paths, and query injection
    for bad in (
        "https://evil.com/auth/google/relay-callback",
        "http://evil.com/auth/google/relay-callback",
        "http://127.0.0.1.evil.com/auth/google/relay-callback",
        "http://127.0.0.1:8000/wrong/path",
        "http://127.0.0.1:8000/auth/google/relay-callback?foo=bar",
        "javascript:alert(1)",
        "",
    ):
        ok, _ = validate_local_relay_callback(bad)
        assert ok is False, f"Should have rejected unsafe relay callback: {bad}"


def test_relay_server_rejects_external_callback_via_http(tmp_path: Path):
    cfg = AppConfig(
        project_root=tmp_path,
        google_client_id="fake-client.apps.googleusercontent.com",
        google_client_secret="fake-secret",
    )
    app = create_app(cfg)
    client = TestClient(app)

    resp = client.get(
        "/oauth/relay/start",
        params={"local_callback": "https://attacker.example/steal", "nonce": "valid_nonce_12345678"},
        follow_redirects=False,
    )
    assert resp.status_code == 400
    assert "localhost" in resp.text.lower() or "127.0.0.1" in resp.text.lower()


def test_full_relay_exchange_and_replay_protection(tmp_path: Path):
    # 1. hosted relay server with google oauth credentials
    server_cfg = AppConfig(
        project_root=tmp_path / "server",
        google_client_id="fake-client.apps.googleusercontent.com",
        google_client_secret="fake-secret",
    )
    server_mgr = CalendarManager(server_cfg)

    # 2. local desktop client with zero client_secret, only oauth_relay_url
    client_cfg = AppConfig(
        project_root=tmp_path / "client",
        oauth_relay_url="https://course-planner.example.onrender.com",
    )
    client_mgr = CalendarManager(client_cfg)
    assert client_mgr.has_local_google_oauth() is False
    assert client_mgr.has_oauth_relay() is True
    assert client_mgr.has_google_credentials_file() is True

    # client generates relay start url with csrf nonce
    start_res = client_mgr.start_relay_client_oauth("http://127.0.0.1:8000/auth/google/relay-callback")
    assert start_res["ok"] is True
    nonce = start_res["nonce"]
    assert "oauth/relay/start" in start_res["auth_url"]

    # hosted server starts flow and records a fake flow object
    class _FakeFlow:
        def fetch_token(self, authorization_response: str):
            self.credentials = SimpleNamespace(
                token="ya29.fake_access_token",
                refresh_token="1//fake_refresh_token",
                expiry=(datetime.now(timezone.utc) + timedelta(hours=1)).replace(tzinfo=None),
                scopes=["https://www.googleapis.com/auth/calendar"],
            )

    server_mgr._pending_relay_flows["google_state_abc"] = {
        "flow": _FakeFlow(),
        "local_callback": "http://127.0.0.1:8000/auth/google/relay-callback",
        "nonce": nonce,
        "created_at": 1e18,  # far future monotonic sentinel won't expire in test; use real monotonic below
    }
    import time

    server_mgr._pending_relay_flows["google_state_abc"]["created_at"] = time.monotonic()

    fin_server = server_mgr.finish_relay_server_oauth(
        state="google_state_abc",
        authorization_response_url="https://course-planner.example.onrender.com/oauth/relay/callback?state=google_state_abc&code=xyz",
    )
    assert fin_server["ok"] is True
    assert fin_server["redirect_url"].startswith("http://127.0.0.1:8000/auth/google/relay-callback?")
    assert "ya29.fake_access_token" not in fin_server["redirect_url"]  # NEVER put access token in URL!

    # extract exchange_code from redirect url
    import urllib.parse

    q = urllib.parse.parse_qs(urllib.parse.urlparse(fin_server["redirect_url"]).query)
    exchange_code = q["exchange_code"][0]
    returned_nonce = q["nonce"][0]
    assert returned_nonce == nonce

    # hosted server consumes exchange_code once
    exchanged = server_mgr.consume_relay_exchange_code(exchange_code)
    assert exchanged["ok"] is True
    assert exchanged["token"] == "ya29.fake_access_token"
    assert "client_secret" not in exchanged  # NEVER expose client_secret!

    # replay attempt of same exchange_code must fail
    replay = server_mgr.consume_relay_exchange_code(exchange_code)
    assert replay["ok"] is False

    # wrong csrf nonce must fail on local client
    bad_nonce = client_mgr.finish_relay_client_oauth(exchange_code, "wrong_nonce_000", token_payload_override=exchanged)
    assert bad_nonce["ok"] is False

    # valid csrf nonce saves relay token locally without client_secret
    saved_res = client_mgr.finish_relay_client_oauth(exchange_code, nonce, token_payload_override=exchanged)
    assert saved_res["ok"] is True
    saved_json = json.loads(client_mgr._token_file.read_text(encoding="utf-8"))
    assert saved_json["relay_mode"] is True
    assert saved_json["token"] == "ya29.fake_access_token"
    assert "client_secret" not in saved_json


def test_hosted_multi_user_session_isolation(tmp_path: Path):
    cfg = AppConfig(project_root=tmp_path, multi_user_sessions=True)
    app = create_app(cfg)

    client_a = TestClient(app)
    client_b = TestClient(app)

    # first requests mint distinct session cookies
    r_a = client_a.get("/api/health")
    r_b = client_b.get("/api/health")
    assert r_a.status_code == 200 and r_b.status_code == 200
    assert r_a.json()["hosted_mode"] is True
    assert client_a.cookies.get("cp_uid") != client_b.cookies.get("cp_uid")

    # inject conflict in user a's sandbox -> user b's sandbox must remain unaffected
    before_b = client_b.get("/api/calendar/events?mode=sandbox").json()["count"]
    client_a.post("/api/calendar/sandbox/inject-conflict")
    after_a = client_a.get("/api/calendar/events?mode=sandbox").json()["count"]
    after_b = client_b.get("/api/calendar/events?mode=sandbox").json()["count"]
    assert after_a == before_b + 1
    assert after_b == before_b


def test_proxy_https_redirect_uri_detection(tmp_path: Path):
    cfg = AppConfig(
        project_root=tmp_path,
        google_client_id="test-client.apps.googleusercontent.com",
        google_client_secret="test-secret",
    )
    app = create_app(cfg)
    client = TestClient(app)

    resp = client.get(
        "/auth/google/start",
        headers={"x-forwarded-proto": "https", "host": "course-planner-agent.onrender.com"},
        follow_redirects=False,
    )
    assert resp.status_code in (302, 307)
    loc = resp.headers["location"]
    assert "https%3A%2F%2Fcourse-planner-agent.onrender.com%2Fauth%2Fgoogle%2Fcallback" in loc


def test_hf_space_https_and_default_relay_url(tmp_path: Path, monkeypatch):
    monkeypatch.delenv("OAUTH_RELAY_URL", raising=False)
    monkeypatch.delenv("SPACE_ID", raising=False)
    local_cfg = AppConfig(project_root=tmp_path)
    assert local_cfg.oauth_relay_url == "https://mma08-course-planner-agent.hf.space"

    monkeypatch.setenv("SPACE_ID", "mma08/course-planner-agent")
    space_cfg = AppConfig(
        project_root=tmp_path,
        google_client_id="test-client.apps.googleusercontent.com",
        google_client_secret="test-secret",
    )
    assert space_cfg.multi_user_sessions is True
    assert space_cfg.oauth_relay_url == ""

    app = create_app(space_cfg)
    client = TestClient(app)
    resp = client.get(
        "/auth/google/start",
        headers={"host": "mma08-course-planner-agent.hf.space"},
        follow_redirects=False,
    )
    assert resp.status_code in (302, 307)
    assert "https%3A%2F%2Fmma08-course-planner-agent.hf.space%2Fauth%2Fgoogle%2Fcallback" in resp.headers["location"]
