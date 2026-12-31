"""verify_jwt_token must bound how long an expired token is honoured (and
still enforce signature and audience), and the shared service secrets must
never match when unset."""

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

    def test_grace_window_is_fifteen_days(self):
        assert security.JWT_EXPIRED_GRACE_SECONDS == 15 * 86400

    def test_recently_expired_token_is_accepted(self, keys, jwks):
        assert security.verify_jwt_token(_token(keys[0], exp_offset=-60)) is not None

    def test_token_expired_inside_grace_window_is_accepted(self, keys, jwks):
        assert security.verify_jwt_token(_token(keys[0], exp_offset=-(15 * 86400 - 60))) is not None

    def test_token_expired_past_grace_window_is_rejected(self, keys, jwks):
        assert security.verify_jwt_token(_token(keys[0], exp_offset=-(15 * 86400 + 60))) is None

    def test_long_expired_token_is_rejected(self, keys, jwks):
        assert security.verify_jwt_token(_token(keys[0], exp_offset=-365 * 86400)) is None

    def test_strict_mode_accepts_unexpired_token(self, keys, jwks):
        assert security.verify_jwt_token(_token(keys[0]), allow_expired_grace=False) is not None

    def test_strict_mode_rejects_expired_token(self, keys, jwks):
        assert security.verify_jwt_token(_token(keys[0], exp_offset=-60), allow_expired_grace=False) is None

    def test_non_numeric_exp_is_rejected(self, keys, jwks):
        token = jwt.encode({"preferred_username": "jdoe", "aud": AUDIENCE, "exp": "soon"},
                           keys[0], algorithm="RS256")
        assert security.verify_jwt_token(token) is None

    def test_grace_does_not_extend_to_not_before(self, keys, jwks):
        now = int(time.time())
        token = jwt.encode({"preferred_username": "jdoe", "aud": AUDIENCE,
                            "exp": now + 7200, "nbf": now + 3600},
                           keys[0], algorithm="RS256")
        assert security.verify_jwt_token(token) is None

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


class TestGraceWindowEndToEnd:
    """A JWT inside the grace window keeps ordinary API access (what hub
    workspaces rely on) but can never be traded for a personal access token."""

    @pytest.fixture
    def client(self, jwks):
        from datetime import datetime

        from api import constants
        from api.maap_database import db
        from api.models import initialize_sql
        from api.models.member import Member
        from api.models.member_session import MemberSession
        from api.models.personal_access_token import PersonalAccessToken
        from api.models.role import Role

        def clean():
            db.session.query(PersonalAccessToken).filter(PersonalAccessToken.user_identifier.in_(
                ["jdoe@example.org", "victim@example.org"])).delete(synchronize_session=False)
            db.session.query(MemberSession).delete()
            db.session.query(Member).delete()
            db.session.commit()

        app.config['TESTING'] = True
        with app.test_client() as client:
            with app.app_context():
                initialize_sql(db.engine)
                db.create_all()
                clean()
                for role_id, name in [(Role.ROLE_GUEST, "guest"),
                                      (Role.ROLE_MEMBER, "member"),
                                      (Role.ROLE_ADMIN, "admin")]:
                    if db.session.query(Role).filter_by(id=role_id).first() is None:
                        db.session.add(Role(id=role_id, role_name=name))
                db.session.add(Member(username="jdoe", email="jdoe@example.org",
                                      first_name="J", last_name="Doe",
                                      role_id=Role.ROLE_MEMBER, status=constants.STATUS_ACTIVE,
                                      creation_date=datetime.utcnow()))
                db.session.commit()
                with patch("api.auth.cas_auth.refresh_urs_token"):
                    yield client
                clean()
                db.session.remove()

    def _create_token(self, client, headers):
        return client.post("/api/gateway/members/self/tokens",
                           headers={**headers, "Content-Type": "application/json"},
                           data='{"token_name": "t", "expires_in": 0}')

    def test_expired_token_in_grace_keeps_api_access_via_proxy_ticket(self, keys, client):
        # How the hub's s3fs sidecar and maap-py authenticate from a workspace.
        expired = "jwt:" + _token(keys[0], exp_offset=-3 * 86400)
        resp = client.get("/api/members/self", headers={"proxy-ticket": expired})
        assert resp.status_code == 200
        assert resp.get_json()["username"] == "jdoe"

    def test_expired_token_in_grace_keeps_api_access_via_bearer(self, keys, client):
        expired = _token(keys[0], exp_offset=-3 * 86400)
        resp = client.get("/api/members/self", headers={"Authorization": f"Bearer {expired}"})
        assert resp.status_code == 200

    def test_token_past_grace_is_unauthorized(self, keys, client):
        expired = "jwt:" + _token(keys[0], exp_offset=-16 * 86400)
        resp = client.get("/api/members/self", headers={"proxy-ticket": expired})
        assert resp.status_code == 401

    def test_expired_token_in_grace_cannot_mint_a_personal_access_token(self, keys, client):
        from api.maap_database import db
        from api.models.personal_access_token import PersonalAccessToken

        expired = _token(keys[0], exp_offset=-60)
        for headers in ({"Authorization": f"Bearer {expired}"}, {"proxy-ticket": f"jwt:{expired}"}):
            resp = self._create_token(client, headers)
            assert resp.status_code == 403
        assert db.session.query(PersonalAccessToken).filter_by(
            user_identifier="jdoe@example.org").count() == 0

    def test_unexpired_token_can_mint_a_personal_access_token(self, keys, client):
        resp = self._create_token(client, {"Authorization": f"Bearer {_token(keys[0])}"})
        assert resp.status_code == 201

    def test_unexpired_token_can_mint_via_proxy_ticket(self, keys, client):
        resp = self._create_token(client, {"proxy-ticket": "jwt:" + _token(keys[0])})
        assert resp.status_code == 201

    def _victim_with_personal_access_token(self):
        """Another active member, plus a personal access token of theirs that
        the caller (jdoe) has somehow obtained, e.g. a DPS job token."""
        import hashlib
        from datetime import datetime

        from api import constants
        from api.maap_database import db
        from api.models.member import Member
        from api.models.personal_access_token import PersonalAccessToken
        from api.models.role import Role

        db.session.add(Member(username="victim", email="victim@example.org",
                              first_name="V", last_name="Ictim",
                              role_id=Role.ROLE_MEMBER, status=constants.STATUS_ACTIVE,
                              creation_date=datetime.utcnow()))
        raw = "victims-personal-access-token"
        db.session.add(PersonalAccessToken(user_identifier="victim@example.org",
                                           user_origin="test", token_name="victims",
                                           token_hash=hashlib.sha256(raw.encode()).hexdigest()))
        db.session.commit()
        return raw

    def _tokens_owned_by(self, email):
        from api.maap_database import db
        from api.models.personal_access_token import PersonalAccessToken
        return db.session.query(PersonalAccessToken).filter_by(user_identifier=email).count()

    @pytest.mark.parametrize("identity_header", ["proxy-ticket", "cpticket"])
    def test_own_jwt_in_another_header_cannot_mint_for_someone_else(self, keys, client, identity_header):
        # The request authenticates as the victim (proxy-ticket / cpticket win
        # over Authorization). The caller's own fresh JWT in Authorization
        # must not make that count as JWT authentication.
        victims_token = self._victim_with_personal_access_token()
        resp = self._create_token(client, {identity_header: victims_token,
                                           "Authorization": f"Bearer {_token(keys[0])}"})
        assert resp.status_code == 403
        assert self._tokens_owned_by("victim@example.org") == 1  # only the pre-existing one
        assert self._tokens_owned_by("jdoe@example.org") == 0

    def test_own_jwt_in_another_header_cannot_revoke_for_someone_else(self, keys, client):
        from api.maap_database import db
        from api.models.personal_access_token import PersonalAccessToken

        victims_token = self._victim_with_personal_access_token()
        token_id = db.session.query(PersonalAccessToken).filter_by(
            user_identifier="victim@example.org").first().token_id
        resp = client.delete(f"/api/gateway/members/self/tokens/{token_id}",
                             headers={"proxy-ticket": victims_token,
                                      "Authorization": f"Bearer {_token(keys[0])}"})
        assert resp.status_code == 403
        db.session.expire_all()
        assert db.session.query(PersonalAccessToken).filter_by(
            token_id=token_id).first().revoked_at is None
