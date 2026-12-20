"""The Enable Banking client: JWT signing, error mapping, paging, key checks."""

from __future__ import annotations

import jwt
import pytest

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa

from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from custom_components.fibbers_bridge.enablebanking import (
    API_BASE,
    EnableBankingAuthError,
    EnableBankingClient,
    EnableBankingError,
    EnableBankingRateLimited,
    InvalidPrivateKey,
    load_private_key,
)

APP_ID = "11111111-2222-3333-4444-555555555555"


def _pem(key) -> str:
    return key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()


@pytest.fixture(scope="module")
def rsa_key():
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


def test_load_private_key(rsa_key) -> None:
    assert load_private_key(_pem(rsa_key)).key_size == 2048
    with pytest.raises(InvalidPrivateKey):
        load_private_key("-----BEGIN PRIVATE KEY-----\nnope\n-----END PRIVATE KEY-----\n")
    with pytest.raises(InvalidPrivateKey, match="RSA"):
        load_private_key(_pem(ec.generate_private_key(ec.SECP256R1())))
    encrypted = rsa_key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.BestAvailableEncryption(b"pw"),
    )
    with pytest.raises(InvalidPrivateKey):
        load_private_key(encrypted)


async def test_signed_jwt(hass: HomeAssistant, aioclient_mock, rsa_key) -> None:
    aioclient_mock.get(f"{API_BASE}/application", json={"name": "Mine", "active": True})
    client = EnableBankingClient(async_get_clientsession(hass), APP_ID, rsa_key)

    assert (await client.get_application())["name"] == "Mine"

    _, _, _, headers = aioclient_mock.mock_calls[0]
    token = headers["Authorization"].removeprefix("Bearer ")
    assert jwt.get_unverified_header(token) == {"alg": "RS256", "kid": APP_ID, "typ": "JWT"}
    claims = jwt.decode(
        token, rsa_key.public_key(), algorithms=["RS256"], audience="api.enablebanking.com"
    )
    assert claims["iss"] == "enablebanking.com"
    assert 0 < claims["exp"] - claims["iat"] <= 86400


@pytest.mark.parametrize(
    ("status", "body", "exc"),
    [
        (401, {"message": "Bad JWT"}, EnableBankingAuthError),
        (422, {"message": "Session expired", "error": "EXPIRED_SESSION"}, EnableBankingAuthError),
        (429, {"message": "slow down"}, EnableBankingRateLimited),
        (400, {"message": "x", "error": "ASPSP_RATE_LIMIT_EXCEEDED"}, EnableBankingRateLimited),
        (500, {"message": "bank down", "error": "ASPSP_ERROR"}, EnableBankingError),
        (502, None, EnableBankingError),
    ],
)
async def test_error_mapping(hass, aioclient_mock, rsa_key, status, body, exc) -> None:
    aioclient_mock.get(f"{API_BASE}/accounts/u1/balances", status=status, json=body)
    client = EnableBankingClient(async_get_clientsession(hass), APP_ID, rsa_key)
    with pytest.raises(exc) as info:
        await client.get_balances("u1")
    assert type(info.value) is exc


async def test_transactions_follow_continuation(hass, aioclient_mock, rsa_key) -> None:
    url = f"{API_BASE}/accounts/u1/transactions"
    aioclient_mock.get(
        url,
        params={"date_from": "2026-12-01", "date_to": "2026-12-20", "continuation_key": "k2"},
        json={"transactions": [{"transaction_id": "b"}], "continuation_key": None},
    )
    aioclient_mock.get(
        url,
        params={"date_from": "2026-12-01", "date_to": "2026-12-20"},
        json={"transactions": [{"transaction_id": "a"}], "continuation_key": "k2"},
    )
    from datetime import date

    client = EnableBankingClient(async_get_clientsession(hass), APP_ID, rsa_key)
    txs = await client.get_transactions(
        "u1", date_from=date(2026, 12, 1), date_to=date(2026, 12, 20)
    )
    assert [t["transaction_id"] for t in txs] == ["a", "b"]


async def test_start_authorization_payload(hass, aioclient_mock, rsa_key) -> None:
    aioclient_mock.post(f"{API_BASE}/auth", json={"url": "https://tilisy.enablebanking.com/x"})
    client = EnableBankingClient(async_get_clientsession(hass), APP_ID, rsa_key)
    url = await client.start_authorization(
        aspsp_name="ING",
        country="NL",
        valid_until="2027-06-01T00:00:00+00:00",
        redirect_url="https://my.home-assistant.io/redirect/oauth",
        state="signed",
    )
    assert url.startswith("https://")
    _, _, payload, _ = aioclient_mock.mock_calls[0]
    assert payload["aspsp"] == {"name": "ING", "country": "NL"}
    assert payload["access"]["valid_until"] == "2027-06-01T00:00:00+00:00"
    assert payload["state"] == "signed" and payload["psu_type"] == "personal"
