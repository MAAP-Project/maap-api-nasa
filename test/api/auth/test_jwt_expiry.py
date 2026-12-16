"""verify_jwt_token must enforce expiration (and still enforce signature and
audience), and the shared service secrets must never match when unset."""

import time
from types import SimpleNamespace
from unittest.mock import patch

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from api import settings
from api.auth import security
from api.maapapp import app

AUDIENCE = "maap-test-client"


@pytest.fixture(scope="module")
def keys():
    return (rsa.generate_private_key(public_exponent=65537, key_size=2048),
            rsa.generate_private_key(public_exponent=65537, key_size=2048))


@pytest.fixture
def jwks(keys):
    """Serve the first key pair's public key as the realm signing key."""
    client = SimpleNamespace(
        get_signing_key_from_jwt=lambda token: SimpleNamespace(key=keys[0].public_key()))
    with patch.object(security, "_get_jwks_client", return_value=client), \
            patch.object(settings, "JWT_AUDIENCE", AUDIENCE):
        yield


def _token(key, exp_offset=300, aud=AUDIENCE, include_exp=True):
    claims = {"preferred_username": "jdoe", "aud": aud}
    if include_exp:
        claims["exp"] = int(time.time()) + exp_offset
    return jwt.encode(claims, key, algorithm="RS256")


class TestVerifyJwtToken:

    def test_valid_token_is_accepted(self, keys, jwks):
        decoded = security.verify_jwt_token(_token(keys[0]))
        assert decoded["preferred_username"] == "jdoe"

    def test_jwt_prefix_is_accepted(self, keys, jwks):
        assert security.verify_jwt_token("jwt:" + _token(keys[0])) is not None

    def test_expired_token_is_rejected(self, keys, jwks):
        assert security.verify_jwt_token(_token(keys[0], exp_offset=-60)) is None

    def test_long_expired_token_is_rejected(self, keys, jwks):
        assert security.verify_jwt_token(_token(keys[0], exp_offset=-365 * 86400)) is None

    def test_token_without_exp_is_rejected(self, keys, jwks):
        assert security.verify_jwt_token(_token(keys[0], include_exp=False)) is None

    def test_wrong_audience_is_rejected(self, keys, jwks):
        assert security.verify_jwt_token(_token(keys[0], aud="someone-else")) is None

    def test_wrong_signing_key_is_rejected(self, keys, jwks):
        assert security.verify_jwt_token(_token(keys[1])) is None


class TestServiceSecrets:
    """CAS_SECRET_KEY and DPS_MACHINE_TOKEN default to ''. An empty header
    value must not authenticate against an unset secret."""

    @pytest.fixture
    def client(self):
        app.config['TESTING'] = True
        with app.test_client() as client:
            yield client

    def test_empty_cas_secret_never_matches(self, client):
        with patch.object(settings, "CAS_SECRET_KEY", ""):
            resp = client.get("/api/members", headers={"cas-authorization": ""})
        assert resp.status_code == 401

    def test_empty_dps_token_never_matches(self, client):
        with patch.object(settings, "DPS_MACHINE_TOKEN", ""):
            resp = client.get("/api/members", headers={"dps-token": ""})
        assert resp.status_code == 401

    def test_wrong_cas_secret_is_rejected(self, client):
        with patch.object(settings, "CAS_SECRET_KEY", "the-secret"):
            resp = client.get("/api/members", headers={"cas-authorization": "not-the-secret"})
        assert resp.status_code == 401

    def test_matching_secrets_are_service_requests(self):
        with patch.object(settings, "CAS_SECRET_KEY", "the-secret"), \
                patch.object(settings, "DPS_MACHINE_TOKEN", "the-dps-token"):
            with app.test_request_context(headers={"cas-authorization": "the-secret"}):
                assert security.is_service_request()
            with app.test_request_context(headers={"dps-token": "the-dps-token"}):
                assert security.is_service_request()
            # A member credential takes precedence over a service header, as
            # it does in login_required.
            with app.test_request_context(headers={"proxy-ticket": "x", "dps-token": "the-dps-token"}):
                assert not security.is_service_request()
            with app.test_request_context(headers={"dps-token": "wrong"}):
                assert not security.is_service_request()
