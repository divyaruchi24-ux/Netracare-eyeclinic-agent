"""Preview → confirm tokens for writes over MCP (Phase 6, Q1).

An MCP client may be any agent, so no write tool takes its arguments directly. A `preview_*`
tool writes nothing, returns the read-back and a confirmation token; `confirm(token)` performs
exactly the previewed action. The token is an HMAC over

    {action, canonical args, user id, expiry, jti}

with a key derived from the JWT secret, so it cannot be forged, altered, replayed by another
user or used after `MCP_CONFIRM_TTL_S`. The `jti` is the write's idempotency key: confirming
twice returns the first result instead of writing again.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from netracare.config import Settings

_PURPOSE = b"netracare-mcp-confirm-v1:"


class ConfirmationError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class Confirmation:
    action: str
    args: dict[str, Any]
    user_id: str
    expires_at: int
    jti: str


def _key(settings: Settings) -> bytes:
    return hashlib.sha256(_PURPOSE + settings.jwt_secret.get_secret_value().encode()).digest()


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def issue(
    settings: Settings, now: datetime, *, action: str, args: dict[str, Any], user_id: str
) -> tuple[str, Confirmation]:
    c = Confirmation(
        action=action,
        args=args,
        user_id=user_id,
        expires_at=int((now + timedelta(seconds=settings.mcp_confirm_ttl_s)).timestamp()),
        jti=uuid.uuid4().hex,
    )
    body = json.dumps(
        {"a": c.action, "g": c.args, "u": c.user_id, "e": c.expires_at, "j": c.jti},
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    ).encode()
    sig = hmac.new(_key(settings), body, hashlib.sha256).digest()
    return f"{_b64(body)}.{_b64(sig)}", c


def verify(settings: Settings, now: datetime, token: str, *, user_id: str) -> Confirmation:
    try:
        body_b64, sig_b64 = token.split(".", 1)
        body, sig = _unb64(body_b64), _unb64(sig_b64)
    except (ValueError, TypeError):
        raise ConfirmationError("invalid_confirmation", "confirmation token is malformed") from None
    good = hmac.new(_key(settings), body, hashlib.sha256).digest()
    if not hmac.compare_digest(sig, good):
        raise ConfirmationError("invalid_confirmation", "confirmation token is not valid")
    data = json.loads(body)
    if data["u"] != user_id:  # someone else's preview
        raise ConfirmationError("invalid_confirmation", "confirmation token is not valid")
    if int(now.timestamp()) >= int(data["e"]):
        raise ConfirmationError("confirmation_expired", "please preview again; it expired")
    return Confirmation(data["a"], dict(data["g"]), data["u"], int(data["e"]), data["j"])
