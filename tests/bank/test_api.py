"""The Enable Banking client: JWT signing, error mapping, paging, key checks."""

from __future__ import annotations

import jwt
import pytest

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa

from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from custom_components.fibbers_bridge.bank import api as enablebanking
from custom_components.fibbers_bridge.bank.api import (
    API_BASE,
    EnableBankingAuthError,
    EnableBankingClient,
    EnableBankingError,
    EnableBankingKeyRejected,
    EnableBankingRateLimited,
    InvalidPrivateKey,
    load_private_key,
    private_key_pem,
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
    with pytest.raises(InvalidPrivateKey, match="2048"):
        load_private_key(_pem(rsa.generate_private_key(public_exponent=65537, key_size=1024)))


def test_oversized_key_is_refused(rsa_key, monkeypatch) -> None:
    monkeypatch.setattr(enablebanking, "MAX_KEY_BITS", 1024)
    with pytest.raises(InvalidPrivateKey, match="longer"):
        load_private_key(_pem(rsa_key))


def test_stored_key_is_the_key_alone(rsa_key) -> None:
    """Comments, a certificate or anything else in the upload doesn't reach the entry."""
    cert_noise = "-----BEGIN CERTIFICATE-----\nMIIB\n-----END CERTIFICATE-----\n"
    upload = "# my enable banking key\n" + _pem(rsa_key) + cert_noise
    stored = private_key_pem(load_private_key(upload))
    assert stored.startswith("-----BEGIN PRIVATE KEY-----")
    assert "CERTIFICATE" not in stored and "#" not in stored
    assert load_private_key(stored).private_numbers() == rsa_key.private_numbers()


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
        (401, {"message": "Session expired", "error": "EXPIRED_SESSION"}, EnableBankingAuthError),
        (422, {"message": "Session expired", "error": "EXPIRED_SESSION"}, EnableBankingAuthError),
        (400, {"message": "x", "error": "REVOKED_SESSION"}, EnableBankingAuthError),
        # Key or application problems: a new consent can't fix those.
        (401, {"message": "Bad JWT"}, EnableBankingKeyRejected),
        (403, None, EnableBankingKeyRejected),
        (403, {"message": "x", "error": "ACCESS_DENIED"}, EnableBankingKeyRejected),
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
    txs, complete = await client.get_transactions(
        "u1", date_from=date(2026, 12, 1), date_to=date(2026, 12, 20)
    )
    assert [t["transaction_id"] for t in txs] == ["a", "b"]
    assert complete


async def test_transactions_stop_at_the_page_cap(hass, aioclient_mock, rsa_key, monkeypatch) -> None:
    monkeypatch.setattr(enablebanking, "MAX_TRANSACTION_PAGES", 3)
    aioclient_mock.get(
        f"{API_BASE}/accounts/u1/transactions",
        json={"transactions": [{"entry_reference": "x"}], "continuation_key": "again"},
    )
    client = EnableBankingClient(async_get_clientsession(hass), APP_ID, rsa_key)
    txs, complete = await client.get_transactions("u1", longest=True)
    assert len(txs) == 3 and not complete
    assert aioclient_mock.call_count == 3


async def test_ids_are_escaped_in_paths(hass, aioclient_mock, rsa_key) -> None:
    aioclient_mock.get(f"{API_BASE}/accounts/a%2F..%2Fb/balances", json={"balances": []})
    client = EnableBankingClient(async_get_clientsession(hass), APP_ID, rsa_key)
    assert await client.get_balances("a/../b") == []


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
