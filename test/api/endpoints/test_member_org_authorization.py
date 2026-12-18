"""Authorization on the member and organization endpoints:

- GET /members/<username> and GET /members/self never return a member's
  stored session credential. Only the DPS worker receives a session_key, and
  that is a system-issued token rather than the stored session.
- PUT /members/<username> is limited to the member themself or an admin, and
  only an admin can change a role.
- Creating, editing and deleting organizations requires an admin.
"""

import json
from datetime import datetime
from unittest.mock import MagicMock, patch

import pytest

from api import constants, settings
from api.maapapp import app
from api.maap_database import db
from api.models import initialize_sql
from api.models.member import Member
from api.models.member_session import MemberSession
from api.models.organization import Organization
from api.models.organization_membership import OrganizationMembership
from api.models.personal_access_token import PersonalAccessToken
from api.models.role import Role

SESSION_KEYS = {
    "alice": "PGT-alice-session",
    "bob": "PGT-bob-session",
    "admin1": "PGT-admin-session",
}


def _clean():
    db.session.query(PersonalAccessToken).filter(
        PersonalAccessToken.user_identifier.in_([f"{u}@example.org" for u in SESSION_KEYS])
    ).delete(synchronize_session=False)
    db.session.query(OrganizationMembership).delete()
    db.session.query(MemberSession).delete()
    db.session.query(Member).delete()
    db.session.query(Organization).delete()
    db.session.commit()


def _add_member(username, role_id):
    member = Member(username=username, email=f"{username}@example.org",
                    first_name=username.title(), last_name="User",
                    role_id=role_id, status=constants.STATUS_ACTIVE,
                    creation_date=datetime.utcnow())
    db.session.add(member)
    db.session.commit()
    db.session.add(MemberSession(member_id=member.id, session_key=SESSION_KEYS[username],
                                 creation_date=datetime.utcnow()))
    db.session.commit()
    return member


@pytest.fixture
def client():
    app.config['TESTING'] = True
    with app.test_client() as client:
        with app.app_context():
            initialize_sql(db.engine)
            db.create_all()
            _clean()
            for role_id, name in [(Role.ROLE_GUEST, "guest"),
                                  (Role.ROLE_MEMBER, "member"),
                                  (Role.ROLE_ADMIN, "admin")]:
                if db.session.query(Role).filter_by(id=role_id).first() is None:
                    db.session.add(Role(id=role_id, role_name=name))
            db.session.commit()
            _add_member("alice", Role.ROLE_GUEST)
            _add_member("bob", Role.ROLE_MEMBER)
            _add_member("admin1", Role.ROLE_ADMIN)

            def fake_validate_proxy(ticket, *args, **kwargs):
                member = db.session.query(Member).filter_by(username=ticket).first()
                return MagicMock(member=member) if member is not None else None

            # The proxy-ticket header value is the acting member's username.
            with patch("api.auth.security.validate_proxy", side_effect=fake_validate_proxy):
                yield client
            _clean()
            db.session.remove()


def _as(username):
    return {"proxy-ticket": username}


def _role_of(username):
    db.session.expire_all()
    return db.session.query(Member).filter_by(username=username).first().role_id


# ---------------------------------------------------------------------------
# GET /members/<username>
# ---------------------------------------------------------------------------

class TestMemberGet:

    def test_other_member_does_not_receive_session_key(self, client):
        resp = client.get("/api/members/bob", headers=_as("alice"))
        assert resp.status_code == 200
        body = resp.get_json()
        assert body["username"] == "bob"
        assert "session_key" not in body
        assert SESSION_KEYS["bob"] not in resp.get_data(as_text=True)

    def test_admin_does_not_receive_another_members_session_key(self, client):
        resp = client.get("/api/members/bob", headers=_as("admin1"))
        assert resp.status_code == 200
        assert "session_key" not in resp.get_json()

    def test_member_does_not_receive_own_session_key(self, client):
        resp = client.get("/api/members/bob", headers=_as("bob"))
        assert resp.status_code == 200
        body = resp.get_json()
        assert "session_key" not in body
        assert SESSION_KEYS["bob"] not in resp.get_data(as_text=True)
        # The rest of the member's own private profile is still returned.
        assert "public_ssh_key_name" in body

    def test_self_endpoint_does_not_return_session_key(self, client):
        resp = client.get("/api/members/self", headers=_as("bob"))
        assert resp.status_code == 200
        body = resp.get_json()
        assert body["username"] == "bob"
        assert "session_key" not in body
        assert SESSION_KEYS["bob"] not in resp.get_data(as_text=True)

    def test_job_token_cannot_read_the_stored_session(self, client):
        # What job code can do with the MAAP_PGT a DPS job is started with.
        with patch.object(settings, "DPS_MACHINE_TOKEN", "the-dps-token"):
            job_token = client.get("/api/members/bob",
                                   headers={"dps-token": "the-dps-token"}).get_json()["session_key"]
        for path in ("/api/members/self", "/api/members/bob"):
            resp = client.get(path, headers={"proxy-ticket": job_token})
            assert resp.status_code == 200
            assert "session_key" not in resp.get_json()
            assert SESSION_KEYS["bob"] not in resp.get_data(as_text=True)

    def test_dps_worker_receives_system_token_not_stored_session(self, client):
        with patch.object(settings, "DPS_MACHINE_TOKEN", "the-dps-token"):
            resp = client.get("/api/members/bob", headers={"dps-token": "the-dps-token"})
        assert resp.status_code == 200
        token = resp.get_json()["session_key"]
        # A DPS job is handed the member's system-issued personal access
        # token, never their stored interactive session.
        assert token
        assert token != SESSION_KEYS["bob"]

        # The job presents it as a proxy-ticket (MAAP_PGT) and is that member.
        me = client.get("/api/members/self", headers={"proxy-ticket": token})
        assert me.status_code == 200
        assert me.get_json()["username"] == "bob"

    def test_wrong_dps_token_gets_no_credential(self, client):
        with patch.object(settings, "DPS_MACHINE_TOKEN", "the-dps-token"):
            resp = client.get("/api/members/bob", headers={"dps-token": "not-the-token"})
        assert resp.status_code == 401
        assert db.session.query(PersonalAccessToken).filter_by(
            user_identifier="bob@example.org").count() == 0


# ---------------------------------------------------------------------------
# PUT /members/<username>
# ---------------------------------------------------------------------------

class TestMemberPut:

    def _put(self, client, target, payload, headers):
        return client.put(f"/api/members/{target}", headers=headers,
                          data=json.dumps(payload), content_type="application/json")

    def test_guest_cannot_make_themself_admin(self, client):
        resp = self._put(client, "alice", {"role_id": Role.ROLE_ADMIN}, _as("alice"))
        assert resp.status_code == 403
        assert _role_of("alice") == Role.ROLE_GUEST

    def test_guest_cannot_change_another_members_role(self, client):
        resp = self._put(client, "bob", {"role_id": Role.ROLE_ADMIN}, _as("alice"))
        assert resp.status_code == 403
        assert _role_of("bob") == Role.ROLE_MEMBER

    def test_member_cannot_update_another_member(self, client):
        resp = self._put(client, "bob", {"first_name": "Mallory", "public_ssh_key": "ssh-rsa EVIL"},
                         _as("alice"))
        assert resp.status_code == 403
        db.session.expire_all()
        bob = db.session.query(Member).filter_by(username="bob").first()
        assert bob.first_name == "Bob"
        assert bob.public_ssh_key is None

    def test_member_can_update_own_profile(self, client):
        resp = self._put(client, "alice", {"first_name": "Alicia"}, _as("alice"))
        assert resp.status_code == 200
        db.session.expire_all()
        assert db.session.query(Member).filter_by(username="alice").first().first_name == "Alicia"
        assert _role_of("alice") == Role.ROLE_GUEST

    def test_member_may_echo_unchanged_role(self, client):
        resp = self._put(client, "alice", {"first_name": "Alicia", "role_id": str(Role.ROLE_GUEST)},
                         _as("alice"))
        assert resp.status_code == 200
        assert _role_of("alice") == Role.ROLE_GUEST

    def test_admin_can_change_role(self, client):
        # The admin UI sends role_id as a string.
        resp = self._put(client, "alice", {"role_id": str(Role.ROLE_MEMBER)}, _as("admin1"))
        assert resp.status_code == 200
        assert _role_of("alice") == Role.ROLE_MEMBER

    def test_admin_cannot_set_unknown_role(self, client):
        resp = self._put(client, "alice", {"role_id": 99}, _as("admin1"))
        assert resp.status_code == 400
        assert _role_of("alice") == Role.ROLE_GUEST

    def test_dps_token_cannot_change_a_role(self, client):
        with patch.object(settings, "DPS_MACHINE_TOKEN", "the-dps-token"):
            for target, original in (("alice", Role.ROLE_GUEST), ("bob", Role.ROLE_MEMBER)):
                resp = self._put(client, target, {"role_id": Role.ROLE_ADMIN},
                                 {"dps-token": "the-dps-token"})
                assert resp.status_code == 403
                assert _role_of(target) == original

    def test_dps_token_role_block_does_not_affect_other_fields(self, client):
        # Unchanged behaviour: the DPS token can still update non-role fields,
        # and may echo the current role back.
        with patch.object(settings, "DPS_MACHINE_TOKEN", "the-dps-token"):
            resp = self._put(client, "alice", {"first_name": "Alicia", "role_id": Role.ROLE_GUEST},
                             {"dps-token": "the-dps-token"})
        assert resp.status_code == 200
        db.session.expire_all()
        assert db.session.query(Member).filter_by(username="alice").first().first_name == "Alicia"
        assert _role_of("alice") == Role.ROLE_GUEST

    def test_admin_member_role_change_ignores_a_stray_dps_header(self, client):
        # A request authenticated as an admin member is judged as that admin,
        # whatever other headers it carries.
        with patch.object(settings, "DPS_MACHINE_TOKEN", "the-dps-token"):
            resp = self._put(client, "alice", {"role_id": Role.ROLE_MEMBER},
                             {**_as("admin1"), "dps-token": "the-dps-token"})
        assert resp.status_code == 200
        assert _role_of("alice") == Role.ROLE_MEMBER

    def test_service_request_can_update_member(self, client):
        with patch.object(settings, "CAS_SECRET_KEY", "the-secret"):
            resp = self._put(client, "alice", {"role_id": Role.ROLE_MEMBER},
                             {"cas-authorization": "the-secret"})
        assert resp.status_code == 200
        assert _role_of("alice") == Role.ROLE_MEMBER


# ---------------------------------------------------------------------------
# Organizations
# ---------------------------------------------------------------------------

class TestOrganizationAuthorization:

    @pytest.fixture
    def org_id(self, client):
        root = Organization(name="root", parent_org_id=None, creation_date=datetime.utcnow())
        db.session.add(root)
        db.session.commit()
        org = Organization(name="GEDI", parent_org_id=root.id, default_job_limit_count=2,
                           default_job_limit_hours=1, creation_date=datetime.utcnow())
        db.session.add(org)
        db.session.commit()
        return org.id

    def _org(self, org_id):
        db.session.expire_all()
        return db.session.query(Organization).filter_by(id=org_id).first()

    @pytest.mark.parametrize("username", ["alice", "bob"])
    def test_non_admin_cannot_create(self, client, org_id, username):
        resp = client.post("/api/organizations", headers=_as(username),
                           data=json.dumps({"name": "Rogue"}), content_type="application/json")
        assert resp.status_code == 401
        assert db.session.query(Organization).filter_by(name="Rogue").first() is None

    @pytest.mark.parametrize("username", ["alice", "bob"])
    def test_non_admin_cannot_update(self, client, org_id, username):
        resp = client.put(f"/api/organizations/{org_id}", headers=_as(username),
                          data=json.dumps({"name": "Renamed", "default_job_limit_count": 999}),
                          content_type="application/json")
        assert resp.status_code == 401
        org = self._org(org_id)
        assert org.name == "GEDI"
        assert org.default_job_limit_count == 2

    @pytest.mark.parametrize("username", ["alice", "bob"])
    def test_non_admin_cannot_delete(self, client, org_id, username):
        resp = client.delete(f"/api/organizations/{org_id}", headers=_as(username))
        assert resp.status_code == 401
        assert self._org(org_id) is not None

    def test_non_admin_can_still_read(self, client, org_id):
        # (The list endpoint reads the org_tree view, which only exists in a
        # database built from sql/, so the single-org read is used here.)
        assert client.get(f"/api/organizations/{org_id}", headers=_as("alice")).status_code == 200

    def test_admin_can_create_update_and_delete(self, client, org_id):
        resp = client.post("/api/organizations", headers=_as("admin1"),
                           data=json.dumps({"name": "NewOrg"}), content_type="application/json")
        assert resp.status_code == 200
        assert db.session.query(Organization).filter_by(name="NewOrg").first() is not None

        resp = client.put(f"/api/organizations/{org_id}", headers=_as("admin1"),
                          data=json.dumps({"name": "Renamed"}), content_type="application/json")
        assert resp.status_code == 200
        assert self._org(org_id).name == "Renamed"

        resp = client.delete(f"/api/organizations/{org_id}", headers=_as("admin1"))
        assert resp.status_code == 200
        assert self._org(org_id) is None
