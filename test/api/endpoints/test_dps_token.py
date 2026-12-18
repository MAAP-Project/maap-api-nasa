"""Tests for the system-issued DPS job token returned as ``session_key`` by
``GET /members/<username>`` when the request carries the dps-token header."""

import hashlib
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest

from api import constants
from api import settings
from api.maapapp import app
from api.maap_database import db
from api.models import initialize_sql
from api.models.member import Member
from api.models.member_session import MemberSession
from api.models.personal_access_token import PersonalAccessToken
from api.models.role import Role
from api.auth.security import validate_personal_access_token
from api.utils.dps_token_util import get_or_create_dps_token, DPS_TOKEN_NAME, DPS_TOKEN_PREFIX
from api.utils.security_utils import ExternalServiceError


DPS_MACHINE_TOKEN = "test-dps-machine-token"
SELF_ENDPOINT = "/api/members/self"


@pytest.fixture(scope="module")
def test_app():
    app.config['TESTING'] = True
    return app


@pytest.fixture(scope="function")
def client(test_app):
    with test_app.test_client() as client:
        with test_app.app_context():
            initialize_sql(db.engine)
            db.create_all()
            _clean()
            _ensure_roles()
            with patch.object(settings, "DPS_MACHINE_TOKEN", DPS_MACHINE_TOKEN):
                yield client
            _clean()
            db.session.remove()


def _clean():
    db.session.query(PersonalAccessToken).delete()
    db.session.query(MemberSession).delete()
    db.session.query(Member).delete()
    db.session.commit()


def _ensure_roles():
    for role_id, name in [(Role.ROLE_GUEST, "guest"),
                          (Role.ROLE_MEMBER, "member"),
                          (Role.ROLE_ADMIN, "admin")]:
        if db.session.query(Role).filter_by(id=role_id).first() is None:
            db.session.add(Role(id=role_id, role_name=name))
    db.session.commit()


def _create_member(username, role_id=Role.ROLE_MEMBER, status=constants.STATUS_ACTIVE):
    member = Member(username=username,
                    email=f"{username}@example.org",
                    first_name="Test",
                    last_name="User",
                    role_id=role_id,
                    status=status,
                    creation_date=datetime.utcnow())
    db.session.add(member)
    db.session.commit()
    return member


def _system_tokens(email):
    return db.session.query(PersonalAccessToken) \
        .filter_by(user_identifier=email) \
        .filter(PersonalAccessToken.token_encrypted.isnot(None)) \
        .order_by(PersonalAccessToken.id).all()


def _dps_get(client, username):
    return client.get(f"/api/members/{username}", headers={"dps-token": DPS_MACHINE_TOKEN})


def _cas_down(*_args, **_kwargs):
    raise ExternalServiceError("CAS server connection failed")


class TestDpsTokenEndpoint:

    def test_dps_request_returns_token_that_authenticates_as_user(self, client):
        email = _create_member("jobuser").email

        resp = _dps_get(client, "jobuser")
        assert resp.status_code == 200
        token = resp.get_json()["session_key"]
        assert token
        assert DPS_TOKEN_PREFIX == "job-"
        assert token.startswith(DPS_TOKEN_PREFIX)
        assert len(token) > len(DPS_TOKEN_PREFIX) + 40  # prefix + 32 random bytes, url-safe

        # The DPS job then presents it as MAAP_PGT (proxy-ticket header) —
        # which must work with CAS unreachable.
        with patch("api.auth.cas_auth.validate_cas_request", side_effect=_cas_down):
            job_resp = client.get(SELF_ENDPOINT, headers={"proxy-ticket": token})
        assert job_resp.status_code == 200
        assert job_resp.get_json()["username"] == "jobuser"

        tokens = _system_tokens(email)
        assert len(tokens) == 1
        assert tokens[0].token_name == DPS_TOKEN_NAME
        assert tokens[0].token_hash == hashlib.sha256(token.encode()).hexdigest()

    def test_repeated_dps_requests_reuse_the_same_token(self, client):
        email = _create_member("jobuser").email

        first = _dps_get(client, "jobuser").get_json()["session_key"]
        second = _dps_get(client, "jobuser").get_json()["session_key"]
        third = _dps_get(client, "jobuser").get_json()["session_key"]

        assert first == second == third
        assert len(_system_tokens(email)) == 1

    def test_prefixed_token_authenticates_in_every_header(self, client):
        _create_member("jobuser")
        token = _dps_get(client, "jobuser").get_json()["session_key"]
        assert token.startswith(DPS_TOKEN_PREFIX)

        for headers in ({"proxy-ticket": token}, {"cpticket": token},
                        {"Authorization": f"Bearer {token}"}):
            resp = client.get(SELF_ENDPOINT, headers=headers)
            assert resp.status_code == 200, headers
            assert resp.get_json()["username"] == "jobuser"

        # Without the prefix it is a different string and does not authenticate.
        with patch("api.auth.cas_auth.validate_cas_request", side_effect=_cas_down):
            resp = client.get(SELF_ENDPOINT, headers={"proxy-ticket": token[len(DPS_TOKEN_PREFIX):]})
        assert resp.status_code != 200

    def test_unprefixed_token_issued_before_the_prefix_keeps_working(self, client):
        """Tokens already issued without a prefix stay valid and are still
        reused until they roll over; only newly issued tokens are prefixed."""
        from cryptography.fernet import Fernet

        email = _create_member("jobuser").email
        legacy = "legacy-unprefixed-token-value"
        fernet = Fernet(settings.FERNET_KEY)
        db.session.add(PersonalAccessToken(
            user_identifier=email, user_origin=settings.NASA_CAS_OIDC_ORIGIN,
            token_name=DPS_TOKEN_NAME,
            token_hash=hashlib.sha256(legacy.encode()).hexdigest(),
            expires_at=datetime.now(timezone.utc) + timedelta(hours=47),
            token_encrypted=fernet.encrypt(legacy.encode()).decode()))
        db.session.commit()

        assert _dps_get(client, "jobuser").get_json()["session_key"] == legacy
        resp = client.get(SELF_ENDPOINT, headers={"proxy-ticket": legacy})
        assert resp.status_code == 200

    def _list_tokens(self, client, auth_token):
        resp = client.get("/api/gateway/members/self/tokens?include_esa=false",
                          headers={"proxy-ticket": auth_token})
        assert resp.status_code == 200
        return resp.get_json()

    def _add_token(self, email, name, expires_in_hours, system=False):
        from cryptography.fernet import Fernet

        raw = f"raw-{name}"
        db.session.add(PersonalAccessToken(
            user_identifier=email, user_origin=settings.NASA_CAS_OIDC_ORIGIN, token_name=name,
            token_hash=hashlib.sha256(raw.encode()).hexdigest(),
            expires_at=datetime.now(timezone.utc) + timedelta(hours=expires_in_hours),
            token_encrypted=Fernet(settings.FERNET_KEY).encrypt(raw.encode()).decode() if system else None))
        db.session.commit()
        return raw

    def test_token_list_flags_system_issued_tokens(self, client):
        email = _create_member("jobuser").email
        self._add_token(email, "my-own-token", expires_in_hours=24)
        job_token = _dps_get(client, "jobuser").get_json()["session_key"]

        listed = {t["token_name"]: t for t in self._list_tokens(client, job_token)}
        assert listed[DPS_TOKEN_NAME]["system_issued"] is True
        assert listed["my-own-token"]["system_issued"] is False

    def test_token_list_omits_expired_system_tokens_only(self, client):
        email = _create_member("jobuser").email
        own = self._add_token(email, "my-own-token", expires_in_hours=24)
        self._add_token(email, "my-expired-token", expires_in_hours=-1)
        self._add_token(email, "expired-system-token", expires_in_hours=-1, system=True)
        self._add_token(email, "live-system-token", expires_in_hours=30, system=True)

        names = [t["token_name"] for t in self._list_tokens(client, own)]
        assert "expired-system-token" not in names
        assert "live-system-token" in names
        # Expired tokens the user created are still listed (the Console's
        # "Show expired" toggle relies on that).
        assert "my-expired-token" in names
        assert "my-own-token" in names

    def test_undecryptable_stored_token_is_replaced(self, client):
        """If FERNET_KEY changes, the stored token can no longer be decrypted.
        DPS requests must get a new token instead of failing."""
        from cryptography.fernet import Fernet
        from api.utils import dps_token_util

        email = _create_member("jobuser").email
        original = _dps_get(client, "jobuser").get_json()["session_key"]

        with patch.object(dps_token_util, "_fernet", Fernet(Fernet.generate_key())):
            resp = _dps_get(client, "jobuser")
            assert resp.status_code == 200
            replacement = resp.get_json()["session_key"]
            assert replacement and replacement != original

            # The replacement is reused from then on: no new token per request.
            assert _dps_get(client, "jobuser").get_json()["session_key"] == replacement
            assert len(_system_tokens(email)) == 2

            # Both authenticate: jobs already running with the original keep working.
            for token in (original, replacement):
                job_resp = client.get(SELF_ENDPOINT, headers={"proxy-ticket": token})
                assert job_resp.status_code == 200
                assert job_resp.get_json()["username"] == "jobuser"

    def test_corrupt_stored_token_is_replaced(self, client):
        email = _create_member("jobuser").email
        original = _dps_get(client, "jobuser").get_json()["session_key"]
        _system_tokens(email)[0].token_encrypted = "not-a-fernet-token"
        db.session.commit()

        resp = _dps_get(client, "jobuser")
        assert resp.status_code == 200
        assert resp.get_json()["session_key"] != original

    def test_self_request_does_not_return_a_session_key(self, client):
        """A user reading their own record is never handed the stored session
        (nor a DPS token): only a DPS request receives a session_key."""
        member = _create_member("selfuser")
        email = member.email
        db.session.add(MemberSession(member_id=member.id, session_key="PGT-1-old",
                                     creation_date=datetime.utcnow()))
        db.session.add(MemberSession(member_id=member.id, session_key="PGT-2-latest",
                                     creation_date=datetime.utcnow()))
        db.session.commit()

        with patch("api.auth.security.validate_proxy") as mock_proxy:
            session = db.session.query(MemberSession).filter_by(session_key="PGT-2-latest").first()
            mock_proxy.return_value = session
            resp = client.get("/api/members/selfuser", headers={"proxy-ticket": "PGT-2-latest"})

        assert resp.status_code == 200
        assert "session_key" not in resp.get_json()
        assert "PGT-2-latest" not in resp.get_data(as_text=True)
        assert len(_system_tokens(email)) == 0
        assert _system_tokens(email) == []

    def test_dps_request_for_unknown_member_is_404(self, client):
        resp = _dps_get(client, "nobody")
        assert resp.status_code == 404


class TestDpsTokenRollover:

    def test_token_inside_renewal_window_is_replaced_but_kept(self, client):
        member = _create_member("jobuser")
        first = get_or_create_dps_token(member.email)

        # Age the token so that less than the renewal threshold remains.
        tok = _system_tokens(member.email)[0]
        tok.expires_at = datetime.now(timezone.utc) + timedelta(
            seconds=settings.DPS_TOKEN_RENEWAL_THRESHOLD_SECONDS - 60)
        db.session.commit()

        second = get_or_create_dps_token(member.email)

        assert second != first
        tokens = _system_tokens(member.email)
        # Old token is left for running jobs; new token is the one handed out.
        assert len(tokens) == 2
        assert validate_personal_access_token(first) is not None
        assert validate_personal_access_token(second) is not None

        # A further request reuses the new token rather than minting again.
        assert get_or_create_dps_token(member.email) == second
        assert len(_system_tokens(member.email)) == 2

    def test_expired_and_revoked_system_tokens_are_pruned(self, client):
        member = _create_member("jobuser")
        get_or_create_dps_token(member.email)
        tok = _system_tokens(member.email)[0]
        tok.expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
        db.session.commit()

        get_or_create_dps_token(member.email)
        tok = _system_tokens(member.email)[-1]
        tok.revoked_at = datetime.now(timezone.utc)
        db.session.commit()

        fresh = get_or_create_dps_token(member.email)

        tokens = _system_tokens(member.email)
        assert len(tokens) == 1
        assert tokens[0].token_hash == hashlib.sha256(fresh.encode()).hexdigest()
        assert validate_personal_access_token(fresh) is not None

    def test_user_created_tokens_are_untouched(self, client):
        member = _create_member("jobuser")
        user_pat = PersonalAccessToken(
            user_identifier=member.email,
            user_origin=settings.NASA_CAS_OIDC_ORIGIN,
            token_name="my laptop",
            token_hash="hash-of-user-token",
            expires_at=datetime.now(timezone.utc) - timedelta(days=1),  # expired
        )
        db.session.add(user_pat)
        db.session.commit()

        get_or_create_dps_token(member.email)

        remaining = db.session.query(PersonalAccessToken) \
            .filter_by(user_identifier=member.email).all()
        names = sorted(t.token_name for t in remaining)
        assert names == sorted(["my laptop", DPS_TOKEN_NAME])

    def test_token_expiry_matches_setting(self, client):
        member = _create_member("jobuser")
        before = datetime.now(timezone.utc)
        get_or_create_dps_token(member.email)
        tok = _system_tokens(member.email)[0]
        expected = before + timedelta(seconds=settings.DPS_TOKEN_EXPIRY_SECONDS)
        assert abs((tok.expires_at - expected).total_seconds()) < 5
