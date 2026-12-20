"""Async client for the Enable Banking API (PSD2 account information).

Authentication is a short-lived JWT the application signs itself (RS256) with the
private key it got at registration; there is no client secret or refresh token.
Access to a bank is a *session*, which the account holder authorises once at their
bank and which lasts up to the bank's maximum consent (usually 90-180 days).

Security notes:
* the private key never leaves this process: it is only used to sign JWTs that
  live for `JWT_LIFETIME` seconds, and nothing here logs it, the JWT, the session
  id or account identifiers;
* every request goes to the fixed `API_BASE` over HTTPS with a timeout;
* API errors are typed: re-authorise (`EnableBankingAuthError`), fix the key or
  application (`EnableBankingKeyRejected`), back off (`EnableBankingRateLimited`),
  or try again later (`EnableBankingError`).
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import date
import logging
import time
from typing import Any
from urllib.parse import quote

import aiohttp
import jwt

_LOGGER = logging.getLogger(__name__)

API_BASE = "https://api.enablebanking.com"
JWT_ISSUER = "enablebanking.com"
JWT_AUDIENCE = "api.enablebanking.com"
JWT_LIFETIME = 3600  # seconds; the API accepts up to 24 h, shorter is safer
REQUEST_TIMEOUT = 60  # banks can be slow; Enable Banking proxies them live
MAX_TRANSACTION_PAGES = 50

MAX_KEY_BITS = 4096  # RS256 signs on the event loop; bigger keys only cost time

# The consent is gone: a new authorisation at the bank fixes it.
SESSION_ERRORS = frozenset(
    {
        "EXPIRED_SESSION",
        "CLOSED_SESSION",
        "REVOKED_SESSION",
        "SESSION_DOES_NOT_EXIST",
        "WRONG_SESSION_STATUS",
        "ASPSP_PSU_ACTION_REQUIRED",
    }
)
# The application or its key is refused: a new consent with the same key won't help.
# Enable Banking's FAQ: decide on the error code, not the status.
KEY_ERRORS = frozenset({"ACCESS_DENIED", "UNAUTHORIZED_ACCESS"})


class EnableBankingError(Exception):
    """A request failed for a reason that may go away (bank down, rate limit…)."""

    def __init__(self, message: str, *, code: str | None = None, status: int | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.status = status


class EnableBankingAuthError(EnableBankingError):
    """The bank session is no longer accepted; authorise again."""


class EnableBankingKeyRejected(EnableBankingError):
    """The application id or its key is refused."""


class EnableBankingRateLimited(EnableBankingError):
    """The bank's PSD2 rate limit (typically 4 unattended reads a day) was hit."""


class InvalidPrivateKey(ValueError):
    """The uploaded key is not a usable RSA private key in PEM format."""


def load_private_key(pem: str | bytes) -> Any:
    """Parse and check a PEM RSA private key. Raises InvalidPrivateKey."""
    from cryptography.hazmat.primitives.asymmetric import rsa  # noqa: PLC0415
    from cryptography.hazmat.primitives.serialization import (  # noqa: PLC0415
        load_pem_private_key,
    )

    data = pem.encode() if isinstance(pem, str) else pem
    try:
        key = load_pem_private_key(data, password=None)
    except (ValueError, TypeError) as err:
        # Never include the key material in the message.
        raise InvalidPrivateKey("not a PEM private key (or it is password protected)") from err
    if not isinstance(key, rsa.RSAPrivateKey):
        raise InvalidPrivateKey("Enable Banking needs an RSA key")
    if key.key_size < 2048:
        raise InvalidPrivateKey("RSA key is shorter than 2048 bits")
    if key.key_size > MAX_KEY_BITS:
        raise InvalidPrivateKey(f"RSA key is longer than {MAX_KEY_BITS} bits")
    return key


def private_key_pem(key: Any) -> str:
    """The key alone as unencrypted PKCS8 PEM: whatever else the upload held is dropped."""
    from cryptography.hazmat.primitives import serialization  # noqa: PLC0415

    return key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()


@dataclass(slots=True)
class Session:
    """The bank consent returned by POST /sessions."""

    session_id: str
    valid_until: str | None
    accounts: list[dict[str, Any]]
    aspsp: dict[str, Any]


class EnableBankingClient:
    """Signed, typed access to the Enable Banking REST API."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        application_id: str,
        private_key: Any,
        *,
        base_url: str = API_BASE,
    ) -> None:
        self._http = session
        self._app_id = application_id
        self._key = private_key  # a cryptography RSAPrivateKey (see load_private_key)
        self._base = base_url.rstrip("/")
        self._jwt: str | None = None
        self._jwt_exp = 0.0

    # --- auth --------------------------------------------------------------

    def _token(self) -> str:
        """A cached RS256 JWT, renewed a few minutes before it expires."""
        now = time.time()
        if self._jwt is None or now > self._jwt_exp - 300:
            iat = int(now)
            self._jwt = jwt.encode(
                {
                    "iss": JWT_ISSUER,
                    "aud": JWT_AUDIENCE,
                    "iat": iat,
                    "exp": iat + JWT_LIFETIME,
                },
                self._key,
                algorithm="RS256",
                headers={"kid": self._app_id},
            )
            self._jwt_exp = iat + JWT_LIFETIME
        return self._jwt

    # --- transport -----------------------------------------------------------

    async def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        url = f"{self._base}{path}"
        headers = {"Authorization": f"Bearer {self._token()}", "Accept": "application/json"}
        try:
            async with asyncio.timeout(REQUEST_TIMEOUT):
                async with self._http.request(
                    method, url, params=params, json=json, headers=headers
                ) as resp:
                    try:
                        body = await resp.json(content_type=None)
                    except (aiohttp.ContentTypeError, ValueError):
                        body = None
                    if resp.status < 400:
                        return body if isinstance(body, dict) else {}
                    self._raise(resp.status, body, method, path)
        except TimeoutError as err:
            raise EnableBankingError(f"Enable Banking did not answer in {REQUEST_TIMEOUT}s") from err
        except aiohttp.ClientError as err:
            raise EnableBankingError(f"Could not reach Enable Banking: {err}") from err
        raise AssertionError("unreachable")  # pragma: no cover

    @staticmethod
    def _raise(status: int, body: Any, method: str, path: str) -> None:
        body = body if isinstance(body, dict) else {}
        code = body.get("error") if isinstance(body.get("error"), str) else None
        message = str(body.get("message") or f"HTTP {status}")
        # Path templates only (no ids) in logs: an account uid is not a secret, but
        # there is no reason to spread it around.
        _LOGGER.debug("Enable Banking %s %s → %s %s", method, path.split("/")[1], status, code)
        text = f"{message} ({code})" if code else message
        if status == 429 or code == "ASPSP_RATE_LIMIT_EXCEEDED":
            raise EnableBankingRateLimited(text, code=code, status=status)
        if code in SESSION_ERRORS:
            raise EnableBankingAuthError(text, code=code, status=status)
        if code in KEY_ERRORS or (code is None and status in (401, 403)):
            raise EnableBankingKeyRejected(text, code=code, status=status)
        raise EnableBankingError(text, code=code, status=status)

    # --- endpoints -----------------------------------------------------------

    async def get_application(self) -> dict[str, Any]:
        """The application the key belongs to (name, environment, redirect_urls…)."""
        return await self._request("GET", "/application")

    async def get_aspsps(self, country: str, psu_type: str = "personal") -> list[dict[str, Any]]:
        """Banks available in a country for this PSU type."""
        body = await self._request(
            "GET", "/aspsps", params={"country": country, "psu_type": psu_type, "service": "AIS"}
        )
        return [a for a in body.get("aspsps", []) if isinstance(a, dict) and a.get("name")]

    async def start_authorization(
        self,
        *,
        aspsp_name: str,
        country: str,
        valid_until: str,
        redirect_url: str,
        state: str,
        psu_type: str = "personal",
        language: str | None = None,
    ) -> str:
        """Start a consent at the bank; returns the URL to send the user to."""
        payload: dict[str, Any] = {
            "access": {"valid_until": valid_until, "balances": True, "transactions": True},
            "aspsp": {"name": aspsp_name, "country": country},
            "state": state,
            "redirect_url": redirect_url,
            "psu_type": psu_type,
        }
        if language:
            payload["language"] = language
        body = await self._request("POST", "/auth", json=payload)
        url = body.get("url")
        if not isinstance(url, str) or not url.startswith("https://"):
            raise EnableBankingError("Enable Banking returned no authorisation URL")
        return url

    async def create_session(self, code: str) -> Session:
        """Exchange the code from the bank redirect for a session."""
        body = await self._request("POST", "/sessions", json={"code": code})
        session_id = body.get("session_id")
        if not isinstance(session_id, str):
            raise EnableBankingError("Enable Banking returned no session")
        access = body.get("access") or {}
        return Session(
            session_id=session_id,
            valid_until=access.get("valid_until"),
            accounts=[a for a in body.get("accounts") or [] if isinstance(a, dict)],
            aspsp=body.get("aspsp") or {},
        )

    async def get_session(self, session_id: str) -> dict[str, Any]:
        return await self._request("GET", f"/sessions/{quote(session_id, safe='')}")

    async def delete_session(self, session_id: str) -> None:
        """Close the session; the bank consent is revoked where the bank allows."""
        await self._request("DELETE", f"/sessions/{quote(session_id, safe='')}")

    async def get_account_details(self, account_uid: str) -> dict[str, Any]:
        return await self._request("GET", f"/accounts/{quote(account_uid, safe='')}/details")

    async def get_balances(self, account_uid: str) -> list[dict[str, Any]]:
        body = await self._request("GET", f"/accounts/{quote(account_uid, safe='')}/balances")
        return [b for b in body.get("balances") or [] if isinstance(b, dict)]

    async def get_transactions(
        self,
        account_uid: str,
        *,
        date_from: date | None = None,
        date_to: date | None = None,
        longest: bool = False,
    ) -> tuple[list[dict[str, Any]], bool]:
        """(transactions in the window, complete), following continuation keys."""
        params: dict[str, Any] = {}
        if date_from:
            params["date_from"] = date_from.isoformat()
        if date_to and not longest:
            params["date_to"] = date_to.isoformat()
        if longest:
            params["strategy"] = "longest"
        path = f"/accounts/{quote(account_uid, safe='')}/transactions"
        out: list[dict[str, Any]] = []
        for _ in range(MAX_TRANSACTION_PAGES):
            body = await self._request("GET", path, params=params)
            out.extend(t for t in body.get("transactions") or [] if isinstance(t, dict))
            key = body.get("continuation_key")
            if not key:
                return out, True
            params = {**params, "continuation_key": key}
        _LOGGER.warning("Stopped after %s pages of transactions", MAX_TRANSACTION_PAGES)
        return out, False
