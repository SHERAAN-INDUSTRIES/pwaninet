#!/usr/bin/env python3
"""VMS-04B — playback grant reference implementation (Python/Django side).

OWNER-GATED: this module is NOT wired into any Django view yet. It exists
so the issuer (future `posts` playback endpoint) and the Cloudflare Worker
(`edge/media-worker/src/grant.ts`) implement the identical token format.

Grant format (must match grant.ts exactly):
    v1.<base64url(payloadJson)>.<base64url(hmacSha256)>

Payload claims: v, kid, iss='vasto-api', aud='vasto-media', sid (post
share_id UUID), scope ('hls'|'mp4'|'media'), root (R2 key prefix),
ver (opaque media version), iat, exp (unix seconds).

Stdlib only — no new dependencies. HMAC-SHA256, constant-time compare.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import time
from dataclasses import dataclass
from typing import Mapping

ISSUER = "vasto-api"
AUDIENCE = "vasto-media"
MAX_GRANT_TTL_S = 300  # 5 min — owner-mandated initial lifetime
CLOCK_SKEW_S = 60
_UUID_RE = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
    r"[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
)


def _b64e(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64d(text: str) -> bytes | None:
    if not re.fullmatch(r"[A-Za-z0-9_-]+", text or ""):
        return None
    try:
        return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
    except Exception:
        return None


@dataclass(frozen=True)
class GrantPayload:
    kid: str
    sid: str
    scope: str
    root: str
    ver: str
    iat: int
    exp: int


def sign_grant(
    payload: GrantPayload,
    keys: Mapping[str, bytes],
) -> str:
    """Sign with keys[payload.kid]. Raises KeyError on unknown kid."""
    secret = keys[payload.kid]
    body = {
        "v": 1,
        "kid": payload.kid,
        "iss": ISSUER,
        "aud": AUDIENCE,
        "sid": payload.sid,
        "scope": payload.scope,
        "root": payload.root,
        "ver": payload.ver,
        "iat": payload.iat,
        "exp": payload.exp,
    }
    body_b64 = _b64e(json.dumps(body, separators=(",", ":")).encode())
    sig = hmac.new(secret, body_b64.encode(), hashlib.sha256).digest()
    return f"v1.{body_b64}.{_b64e(sig)}"


def _claims_valid(c: dict) -> bool:
    return (
        c.get("v") == 1
        and isinstance(c.get("kid"), str)
        and c.get("iss") == ISSUER
        and c.get("aud") == AUDIENCE
        and isinstance(c.get("sid"), str)
        and bool(_UUID_RE.match(c["sid"]))
        and c.get("scope") in ("hls", "mp4", "media")
        and isinstance(c.get("root"), str)
        and isinstance(c.get("ver"), str)
        and isinstance(c.get("iat"), int)
        and isinstance(c.get("exp"), int)
    )


def _root_valid(root: str) -> bool:
    return (
        bool(root)
        and not root.startswith("/")
        and ".." not in root
        and "//" not in root
        and "%" not in root
        and "://" not in root
    )


def verify_grant(
    token: str,
    keys: Mapping[str, bytes],
    now: int | None = None,
) -> GrantPayload | None:
    """Return payload on success, None on ANY failure (no oracle)."""
    now = int(time.time()) if now is None else now
    parts = token.split(".")
    if len(parts) != 3 or parts[0] != "v1" or not parts[1] or not parts[2]:
        return None
    body_b64, sig_b64 = parts[1], parts[2]
    sig = _b64d(sig_b64)
    body = _b64d(body_b64)
    if sig is None or body is None:
        return None
    try:
        claims = json.loads(body)
    except Exception:
        return None
    if not isinstance(claims, dict) or not _claims_valid(claims):
        return None
    secret = keys.get(claims["kid"])
    if secret is None:
        return None
    expected = hmac.new(secret, body_b64.encode(), hashlib.sha256).digest()
    if not hmac.compare_digest(sig, expected):
        return None
    iat, exp = claims["iat"], claims["exp"]
    if exp <= now - CLOCK_SKEW_S or iat > now + CLOCK_SKEW_S:
        return None
    if exp - iat > MAX_GRANT_TTL_S or exp <= iat:
        return None
    if not _root_valid(claims["root"]):
        return None
    return GrantPayload(
        kid=claims["kid"],
        sid=claims["sid"],
        scope=claims["scope"],
        root=claims["root"],
        ver=claims["ver"],
        iat=iat,
        exp=exp,
    )


def edge_url(edge_base: str, grant: str, rel_path: str) -> str:
    """Build a worker URL. edge_base e.g. 'https://media.pwaninet.app'."""
    return f"{edge_base.rstrip('/')}/p/{grant}/{rel_path.lstrip('/')}"


if __name__ == "__main__":
    # Self-test: sign → verify round-trip and tamper rejection.
    keys = {"k1": b"x" * 32}
    now = int(time.time())
    p = GrantPayload("k1", "123e4567-e89b-42d3-a456-426614174000",
                     "hls", "dev-uploads/media/posts/videos/253/hls/",
                     "1234-5678", now - 10, now + 240)
    tok = sign_grant(p, keys)
    assert verify_grant(tok, keys) == p
    assert verify_grant(tok + "x", keys) is None
    assert verify_grant(tok, {"k2": b"y" * 32}) is None
    assert verify_grant(tok, keys, now=now + 7200) is None
    print("grant_spec self-test OK")
