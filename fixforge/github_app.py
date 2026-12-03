"""Repository-scoped GitHub App authentication and signed webhook intake."""
from __future__ import annotations

import base64
import hashlib
import hmac
import http.client
import json
import re
import time
import uuid
from datetime import datetime, timezone
from threading import RLock

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from .config import GitHubTarget, Settings

WEBHOOK_PATH = "/api/github/webhook"
MAX_WEBHOOK_BYTES = 256 * 1024
EVENTS = {"ping", "installation", "installation_repositories", "issues", "pull_request", "push"}
PERMISSIONS = {"issues": {"issues": "read"}, "publish": {"contents": "write", "pull_requests": "write"},
               "check": {"contents": "read"}}


class GitHubRateLimited(ValueError):
    def __init__(self, retry_after: int):
        super().__init__(f"GitHub rate limit reached. Retry in {retry_after} seconds.")
        self.retry_after = retry_after


def rate_limit(response) -> int | None:
    header = getattr(response, "getheader", lambda _: None)
    retry, remaining = header("Retry-After"), header("X-RateLimit-Remaining")
    if response.status != 429 and not (response.status == 403 and (retry is not None or remaining == "0")):
        return None
    if retry and re.fullmatch(r"[0-9]{1,10}", retry):
        return max(1, int(retry))
    reset = header("X-RateLimit-Reset")
    return max(1, int(reset) - int(time.time()) + 1) if reset and re.fullmatch(r"[0-9]{1,10}", reset) else 60


def _app_request(method: str, path: str, jwt: str, payload: dict | None = None) -> dict:
    headers = {"Accept": "application/vnd.github+json", "Authorization": f"Bearer {jwt}",
               "X-GitHub-Api-Version": "2026-03-10", "User-Agent": "FixForge", "Content-Type": "application/json"}
    connection = http.client.HTTPSConnection("api.github.com", timeout=15)
    try:
        connection.request(method, path, headers=headers,
                           body=None if payload is None else json.dumps(payload).encode())
        with connection.getresponse() as response:
            if (wait := rate_limit(response)) is not None:
                raise GitHubRateLimited(wait)
            if response.status != (201 if method == "POST" else 200):
                raise ValueError(f"GitHub App request returned HTTP {response.status}. Check the installation and permissions.")
            raw = response.read(256_001)
            value = json.loads(raw) if len(raw) <= 256_000 else None
            if not isinstance(value, dict):
                raise ValueError("GitHub returned invalid App installation data.")
            return value
    except (OSError, http.client.HTTPException):
        raise ValueError("GitHub did not confirm the App authentication request. Try again.") from None
    except (UnicodeError, json.JSONDecodeError):
        raise ValueError("GitHub returned invalid App installation data.") from None
    finally:
        connection.close()


class GitHubApp:
    def __init__(self, settings: Settings):
        self.settings = settings
        self._lock = RLock()
        self._tokens: dict[tuple[str, str], tuple[str, datetime, int]] = {}
        self._generation = 0

    def jwt(self) -> str:
        def b64(value: bytes) -> str:
            return base64.urlsafe_b64encode(value).decode().rstrip("=")

        path = self.settings.github_app_key
        try:
            with path.open("rb") as stream:
                key_data = stream.read(16_385)
            if len(key_data) > 16_384:
                raise ValueError()
            key = serialization.load_pem_private_key(key_data, password=None)
        except (AttributeError, OSError, TypeError, ValueError):
            raise ValueError("Could not read the configured GitHub App private key.") from None
        if not isinstance(key, rsa.RSAPrivateKey) or key.key_size < 2048:
            raise ValueError("The GitHub App private key must be RSA with at least 2048 bits.")
        stamp = int(time.time())
        body = json.dumps({"iat": stamp - 60, "exp": stamp + 480, "iss": self.settings.github_app_id})
        message = b64(b'{"alg":"RS256","typ":"JWT"}') + "." + b64(body.encode())
        return message + "." + b64(key.sign(message.encode(), padding.PKCS1v15(), hashes.SHA256()))

    def token(self, target: GitHubTarget, purpose: str) -> str:
        key = (target.repo.lower(), purpose)
        with self._lock:
            cached = self._tokens.get(key)
            if cached and (cached[1] - datetime.now(timezone.utc)).total_seconds() > 300:
                return cached[0]
            generation = self._generation
        jwt = self.jwt()
        installation = _app_request("GET", f"/repos/{target.repo}/installation", jwt)
        installation_id = installation.get("id")
        if (type(installation_id) is not int or installation_id <= 0 or installation.get("suspended_at")
                or installation.get("app_id") != int(self.settings.github_app_id)):
            raise ValueError("The configured GitHub App is not installed for this repository.")
        permissions = PERMISSIONS[purpose]
        response = _app_request("POST", f"/app/installations/{installation_id}/access_tokens", jwt,
                                {"repositories": [target.repo.split("/")[1]], "permissions": permissions})
        token = response.get("token")
        try:
            expiry = datetime.fromisoformat(response["expires_at"].replace("Z", "+00:00"))
            lifetime = (expiry - datetime.now(timezone.utc)).total_seconds()
        except (KeyError, TypeError, ValueError, AttributeError):
            raise ValueError("GitHub did not return an installation token expiration.") from None
        granted = response.get("permissions")
        allowed = {**permissions, "metadata": "read"}
        if (not isinstance(token, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,8192}", token)
                or not 0 < lifetime <= 3700 or not isinstance(granted, dict)
                or any(granted.get(name) != level for name, level in permissions.items())
                or any(allowed.get(name) != level for name, level in granted.items())):
            raise ValueError("GitHub did not return a repository-scoped token with the requested permissions.")
        repositories = response.get("repositories")
        if repositories is not None and (not isinstance(repositories, list) or len(repositories) != 1
                or not isinstance(repositories[0], dict) or not isinstance(repositories[0].get("full_name"), str)
                or repositories[0]["full_name"].lower() != key[0]):
            raise ValueError("GitHub returned a different repository in the token scope.")
        with self._lock:
            if generation != self._generation:
                raise ValueError("A GitHub installation changed during authentication. Try again.")
            self._tokens[key] = (token, expiry, installation_id)
        return token

    def invalidate(self, installation_id: int) -> None:
        with self._lock:
            self._generation += 1
            self._tokens = {key: value for key, value in self._tokens.items() if value[2] != installation_id}


def signed_event(settings: Settings, headers, raw: bytes) -> dict:
    signature = headers.get("x-hub-signature-256", "")
    expected = "sha256=" + hmac.new(settings.github_webhook_secret.encode(), raw, hashlib.sha256).hexdigest()
    if not re.fullmatch(r"sha256=[a-f0-9]{64}", signature) or not hmac.compare_digest(signature, expected):
        raise PermissionError("GitHub webhook signature is invalid.")
    delivery, event = headers.get("x-github-delivery", ""), headers.get("x-github-event", "")
    try:
        delivery_id = str(uuid.UUID(delivery))
        payload = json.loads(raw)
        if delivery_id != delivery.lower() or not isinstance(payload, dict):
            raise ValueError()
    except (ValueError, UnicodeError, RecursionError):
        raise ValueError("Invalid GitHub delivery identifier or JSON payload.") from None
    if event not in EVENTS:
        raise ValueError("Unsupported GitHub webhook event.")
    installation = payload.get("installation")
    installation_id = installation.get("id") if isinstance(installation, dict) else None
    if event != "ping" and (type(installation_id) is not int or not 0 < installation_id < 2**63):
        raise ValueError("GitHub webhook installation ID is missing or invalid.")
    if (isinstance(installation, dict) and settings.github_app_id
            and installation.get("app_id", int(settings.github_app_id)) != int(settings.github_app_id)):
        raise ValueError("Webhook installation belongs to a different GitHub App.")
    repo = payload.get("repository")
    if event in {"issues", "pull_request", "push"}:
        full_name = repo.get("full_name") if isinstance(repo, dict) else None
        if not isinstance(full_name, str) or full_name.lower() not in {
            target.repo.lower() for target in (settings.github_targets or {}).values()
        }:
            raise ValueError("Webhook repository is not registered in FixForge.")
    else:
        full_name = None
    action = payload.get("action")
    if not isinstance(action, str) or not re.fullmatch(r"[a-z_]{1,40}", action):
        action = None
    return dict(delivery_id=delivery_id, payload_sha256=hashlib.sha256(raw).hexdigest(), event=event,
                installation_id=installation_id if event != "ping" else None, repo=full_name, action=action)
