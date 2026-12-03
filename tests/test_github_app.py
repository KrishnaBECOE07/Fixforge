import base64
import hashlib
import hmac
import json
import time
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from fastapi.testclient import TestClient

from fixforge.api import create_app
from fixforge.config import GitHubTarget, Settings
from fixforge.github_app import GitHubApp


def test_app_signs_jwts_and_refreshes_repository_and_purpose_scoped_tokens(tmp_path, monkeypatch):
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = tmp_path / "app-key.pem"
    pem.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                      serialization.NoEncryption()))
    settings = Settings(data_dir=tmp_path, github_app_id="42", github_app_slug="fixforge-test", github_app_key=pem)
    app = GitHubApp(settings)
    calls = []
    lifetime = 3600

    def decode(text):
        return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))

    def request(method, path, jwt, body=None):
        first, payload, signature = jwt.split(".")
        key.public_key().verify(decode(signature), f"{first}.{payload}".encode(), padding.PKCS1v15(), hashes.SHA256())
        claims = json.loads(decode(payload))
        assert claims["iss"] == "42" and claims["iat"] < time.time() < claims["exp"]
        calls.append((method, path, body))
        if method == "GET":
            return {"id": 97, "app_id": 42, "suspended_at": None}
        assert path == "/app/installations/97/access_tokens"
        return {"token": "ghs_42_fixture." + uuid.uuid4().hex + "." + "x" * 400,
                "expires_at": (datetime.now(timezone.utc) + timedelta(seconds=lifetime)).isoformat(),
                "repositories": [{"full_name": f"owner/{body['repositories'][0]}"}],
                "permissions": {**body["permissions"], "metadata": "read"}}

    monkeypatch.setattr("fixforge.github_app._app_request", request)
    target = GitHubTarget("owner/project", "main")
    initial = app.token(target, "issues")
    assert app.token(target, "issues") == initial
    publish = app.token(target, "publish")
    assert initial != publish
    assert calls == [("GET", "/repos/owner/project/installation", None),
                     ("POST", "/app/installations/97/access_tokens",
                      {"repositories": ["project"], "permissions": {"issues": "read"}}),
                     ("GET", "/repos/owner/project/installation", None),
                     ("POST", "/app/installations/97/access_tokens",
                      {"repositories": ["project"], "permissions": {"contents": "write", "pull_requests": "write"}})]
    app.invalidate(97)
    lifetime = 299
    expiring = app.token(target, "publish")
    assert expiring != publish and expiring != app.token(target, "publish")
    assert app.token(GitHubTarget("owner/other", "main"), "publish") != expiring
    assert initial not in repr(app) and str(pem) not in repr(settings)


@pytest.mark.parametrize("change", ["suspended", "broadened", "different_repo"])
def test_app_fails_closed_for_invalid_installation_or_token_scope(tmp_path, monkeypatch, change):
    app = GitHubApp(Settings(data_dir=tmp_path, github_app_id="42", github_app_slug="fixforge-test",
                             github_app_key=tmp_path / "not-opened"))
    monkeypatch.setattr(app, "jwt", lambda: "test-token")

    def request(method, *args):
        if method == "GET":
            return {"id": 97, "app_id": 42, "suspended_at": "2026-01-01" if change == "suspended" else None}
        return {"token": "installation_token_for_fixture",
                "expires_at": (datetime.now(timezone.utc) + timedelta(seconds=3300)).isoformat(),
                "repositories": [{"full_name": "owner/other" if change == "different_repo" else "owner/project"}],
                "permissions": {"issues": "read", **({"contents": "write"} if change == "broadened" else {})}}

    monkeypatch.setattr("fixforge.github_app._app_request", request)
    with pytest.raises(ValueError, match="not installed|repository-scoped|different repository"):
        app.token(GitHubTarget("owner/project", "main"), "issues")


def test_webhook_signature_replay_protection_and_pending_delivery_survive_restart(tmp_path):
    secret = "fixture-signed-test-token"
    settings = Settings(data_dir=tmp_path, github_targets={"pilot": GitHubTarget("owner/project", "main")},
                        github_webhook_secret=secret)
    first = TestClient(create_app(settings))
    raw = b'{ "action": "opened", "installation": {"id": 97}, "repository": {"full_name": "owner/project"},' \
          b' "issue": {"body": "private issue text"} }'
    signature = "sha256=" + hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()
    delivery = str(uuid.uuid4())
    headers = {"content-type": "application/json", "x-github-event": "issues", "x-github-delivery": delivery,
               "x-hub-signature-256": signature}
    path = "/api/github/webhook"
    assert first.post(path, content=raw + b" ", headers=headers).status_code == 401
    assert first.post(path, content=raw, headers={**headers, "x-github-delivery": "bad"}).status_code == 422
    assert first.post(path, content=raw, headers={**headers, "host": "public.example"}).status_code == 403
    assert first.post(path, content=raw, headers=headers).status_code == 202
    second = TestClient(create_app(settings))
    assert second.post(path, content=raw, headers=headers).status_code == 409
    assert second.post(path, content=raw, headers={**headers, "x-github-delivery": str(uuid.uuid4())}).status_code == 409
    assert second.get("/api/github/deliveries").json()[0]["processed_at"] is None
    with second:
        deadline = time.monotonic() + 5
        while True:
            reply = second.get("/api/github/deliveries")
            row = reply.json()[0]
            if row["processed_at"] is not None:
                break
            assert time.monotonic() < deadline
            time.sleep(.05)
        assert row["delivery_id"] == delivery and row["repo"] == "owner/project"
        assert secret not in reply.text and "private issue text" not in reply.text
        assert second.get("/api/runs").json() == []
