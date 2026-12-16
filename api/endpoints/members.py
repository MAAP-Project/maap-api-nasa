import logging
import threading
from cachetools import TLRUCache, cached
from flask_restx import Resource, reqparse
from flask import request, jsonify, Response, current_app as app
from flask_api import status
from sqlalchemy.exc import SQLAlchemyError
from werkzeug.exceptions import BadRequest, RequestEntityTooLarge, Unauthorized, ServiceUnavailable, Forbidden
from api.utils.organization import get_member_organizations
from api.models.role import Role
from api.restplus import api
import api.settings as settings
from api import constants
from api.auth.security import get_authorized_user, login_required, valid_dps_request, edl_federated_request, \
    is_service_request
from api.auth.cas_auth import get_urs_token
from api.maap_database import db
from api.models.member import Member as Member_db
from api.models.member_session import MemberSession as MemberSession_db
from api.models.member_secret import MemberSecret as MemberSecret_db
from api.schemas.member_schema import MemberSchema
from api.schemas.member_session_schema import MemberSessionSchema
from api.utils.security_utils import validate_ssh_key_file, sanitize_filename, InvalidFileTypeError, FileSizeTooLargeError, EmptyFileError, ExternalServiceError, AuthenticationError
from api.utils.email_util import send_user_status_update_active_user_email, \
    send_user_status_update_suspended_user_email, send_user_status_change_email, \
    send_welcome_email, build_welcome_email_draft, get_welcome_email_cc
from api.utils.member_util import determine_initial_status, notify_new_member
from api.utils.member_log_util import record_member_change, role_name, org_names_csv
from api.utils.dps_token_util import get_or_create_dps_token
from api.models.organization_membership import OrganizationMembership
from api.models.member_log import MemberLog
from api.models.member_log_change import MemberLogChange
from api.endpoints.environment import get_config_from_api
from api.utils.s3_access import build_user_s3_policy
from datetime import datetime, timezone
import json
import boto3
import requests
from urllib import parse

from api.utils.http_util import err_response, custom_response
from api.utils.url_util import proxied_url
from cryptography.fernet import Fernet

log = logging.getLogger(__name__)
ns = api.namespace('members', description='Operations for MAAP members')
s3_client = boto3.client('s3', region_name=settings.AWS_REGION)
sts_client = boto3.client('sts', region_name=settings.AWS_REGION)
fernet = Fernet(settings.FERNET_KEY)


@ns.route('')
class Member(Resource):

    @api.doc(security='ApiKeyAuth')
    @login_required()
    def get(self):

        member_query = db.session.query(
            Member_db, Role,
        ).filter(
            Member_db.role_id == Role.id
        ).order_by(Member_db.username).all()

        result = [{
            'id': m.Member.id,
            'username': m.Member.username,
            'first_name': m.Member.first_name,
            'last_name': m.Member.last_name,
            'email': m.Member.email,
            'role_id': m.Member.role_id,
            'role_name': m.Role.role_name,
            'status': m.Member.status,
            'invited_to_slack': bool(m.Member.invited_to_slack),
            'added_to_mailing_list': bool(m.Member.added_to_mailing_list),
            'creation_date': m.Member.creation_date.strftime('%m/%d/%Y'),
        } for m in member_query]

        return result


def _member_update_access(key):
    """Who may update the member record for username `key`.

    A member may only update their own record. Admins, and the trusted
    service-to-service callers (CAS secret key / DPS token), may update any
    member. Returns (allowed, is_admin)."""
    authorized_user = get_authorized_user()
    is_admin = is_service_request() or \
        (authorized_user is not None and authorized_user.role_id == Role.ROLE_ADMIN)
    is_self = authorized_user is not None and authorized_user.username == key
    return is_admin or is_self, is_admin


def _requested_role_id(req_data, member, is_admin):
    """Resolve the role a member update should leave `member` with.

    Roles are assigned by admins only; a non-admin can never change a role,
    including their own. A request that merely echoes the current role back is
    tolerated so clients can PUT a whole member object.

    Returns (role_id, None) on success or (None, error_response)."""
    if req_data.get("role_id") is None:
        return member.role_id, None
    try:
        new_role_id = int(req_data["role_id"])
    except (TypeError, ValueError):
        return None, err_response("role_id must be an integer.")
    if new_role_id == member.role_id:
        return new_role_id, None
    if not is_admin:
        return None, err_response("Only an admin can change a member's role.", status.HTTP_403_FORBIDDEN)
    if new_role_id not in (Role.ROLE_GUEST, Role.ROLE_MEMBER, Role.ROLE_ADMIN):
        return None, err_response("role_id is not a valid role.")
    return new_role_id, None


@ns.route('/<string:key>')
class Member(Resource):

    @api.doc(security='ApiKeyAuth')
    @login_required()
    def get(self, key):

        cols = [
            Member_db.id,
            Member_db.username,
            Member_db.first_name,
            Member_db.last_name,
            Member_db.email,
            Member_db.status,
            Member_db.public_ssh_key,
            Member_db.creation_date
        ]

        member = db.session \
            .query(Member_db) \
            .with_entities(*cols) \
            .filter_by(username=key) \
            .first()

        if member is None:
            return err_response(msg="No member found with key " + key, code=status.HTTP_404_NOT_FOUND)

        member_id = member.id
        member_schema = MemberSchema()
        result = json.loads(member_schema.dumps(member))

        # If the request originates from the logged-in user or DPS worker,
        # include additional profile information belonging to the user.
        # This includes the member's session credential, so the comparison
        # must be against the *authenticated caller*, never the looked-up row.
        is_dps_request = valid_dps_request()
        include_private = is_dps_request
        if not include_private:
            authorized_user = get_authorized_user()
            include_private = authorized_user is not None and authorized_user.username == member.username

        if include_private:
            member_email = member.email

            cols = [
                Member_db.public_ssh_key_name,
                Member_db.public_ssh_key_modified_date
            ]

            member = db.session \
                .query(Member_db) \
                .with_entities(*cols) \
                .filter_by(username=key) \
                .first()

            member_ssh_info_result = json.loads(member_schema.dumps(member))
            result = json.loads(json.dumps(dict(result.items() | member_ssh_info_result.items())))

            if is_dps_request:
                # A DPS worker is bootstrapping a job for this user. Hand it the
                # user's system-issued DPS token (a long-lived personal access
                # token, reused across jobs and rolled over by the API) rather
                # than the user's latest interactive session token, which is a
                # short-lived Keycloak JWT that would expire before the job runs.
                result['session_key'] = get_or_create_dps_token(member_email)
            else:
                pgt_ticket = db.session \
                    .query(MemberSession_db) \
                    .with_entities(MemberSession_db.session_key) \
                    .filter_by(member_id=member_id) \
                    .order_by(MemberSession_db.id.desc()) \
                    .first()
                member_session_schema = MemberSessionSchema()
                pgt_result = json.loads(member_session_schema.dumps(pgt_ticket))
                result.update(pgt_result)

        result['organizations'] = get_member_organizations(member_id)

        return result

    @api.doc(security='ApiKeyAuth')
    @login_required()
    def post(self, key):

        """
        Create new member

        Format of JSON to post:
        {
            "first_name": "",
            "last_name": "",
            "email": "",
            "organization": "",
            "public_ssh_key": "",
            "public_ssh_key_name": ""
        }

        Sample JSON:
        {
            "first_name": "Jane",
            "last_name": "Doe",
            "email": "jane.doe@email.org",
            "organization": "NASA",
            "public_ssh_key": "----",
            "public_ssh_key_name": "----"
        }
        """

        if not key:
            return err_response("Username key is required.")

        req_data = request.get_json()
        if not isinstance(req_data, dict):
            return err_response("Valid JSON body object required.")

        first_name = req_data.get("first_name", "")
        if not isinstance(first_name, str) or not first_name:
            return err_response("first_name is required.")

        last_name = req_data.get("last_name", "")
        if not isinstance(last_name, str) or not last_name:
            return err_response("last_name is required.")

        member = db.session.query(Member_db).filter_by(username=key).first()

        if member is not None:
            return err_response(msg="Member already exists with username " + key)

        email = req_data.get("email", "")
        if not isinstance(email, str) or not email:
            return err_response("Valid email is required.")

        member = db.session.query(Member_db).filter_by(email=email).first()

        if member is not None:
            return err_response(msg="Member already exists with email " + email)

        member_status = determine_initial_status(email)

        guest = Member_db(first_name=first_name,
                          last_name=last_name,
                          username=key,
                          email=email,
                          organization=req_data.get("organization", None),
                          public_ssh_key=req_data.get("public_ssh_key", None),
                          public_ssh_key_modified_date=datetime.utcnow(),
                          public_ssh_key_name=req_data.get("public_ssh_key_name", None),
                          status=member_status,
                          creation_date=datetime.utcnow())

        try:
            db.session.add(guest)
            db.session.commit()
        except Exception as e:
            db.session.rollback()
            app.logger.error(f"Failed to create member: {e}")
            raise

        # Send Email Notifications based on member status
        notify_new_member(guest, proxied_url(request))

        member_schema = MemberSchema()
        return json.loads(member_schema.dumps(guest))

    @api.doc(security='ApiKeyAuth')
    @login_required()
    def put(self, key):

        """
        Update member. Only supplied fields are updated.

        Format of JSON to put:
        {
            "first_name": "",
            "last_name": "",
            "email": "",
            "organization": "",
            "public_ssh_key": "",
            "public_ssh_key_name": ""
        }

        Sample JSON:
        {
            "first_name": "Jane",
            "last_name": "Doe",
            "email": "jane.doe@email.org",
            "organization": "NASA",
            "public_ssh_key": "----",
            "public_ssh_key_name": "----"
        }
        """

        if not key:
            return err_response("Username key is required.")

        req_data = request.get_json()
        if not isinstance(req_data, dict):
            return err_response("Valid JSON body object required.")

        allowed, is_admin = _member_update_access(key)
        if not allowed:
            return err_response("You are not authorized to update this member.", status.HTTP_403_FORBIDDEN)

        member = db.session.query(Member_db).filter_by(username=key).first()

        if member is None:
            return err_response(msg="No member found with username " + key)

        new_role_id, role_error = _requested_role_id(req_data, member, is_admin)
        if role_error is not None:
            return role_error

        email = req_data.get("email", member.email)
        if email != member.email:
            email_check = db.session.query(Member_db).filter_by(email=email).first()

            if email_check is not None:
                return err_response(msg="Member already exists with email " + email)

        member.first_name = req_data.get("first_name", member.first_name)
        member.last_name = req_data.get("last_name", member.last_name)
        member.email = email
        member.organization = req_data.get("organization", member.organization)
        if req_data.get("public_ssh_key", member.public_ssh_key) != member.public_ssh_key:
            member.public_ssh_key_modified_date = datetime.utcnow()
        member.public_ssh_key = req_data.get("public_ssh_key", member.public_ssh_key)
        member.public_ssh_key_name = req_data.get("public_ssh_key_name", member.public_ssh_key_name)
        member.role_id = new_role_id
        try:
            db.session.commit()
        except Exception as e:
            db.session.rollback()
            app.logger.error(f"Failed to update member {member.id}: {e}")
            raise

        member_schema = MemberSchema()
        return json.loads(member_schema.dumps(member))


@ns.route('/<string:key>/status')
class MemberStatus(Resource):

    @api.doc(security='ApiKeyAuth')
    @login_required(role=Role.ROLE_ADMIN)
    def post(self, key):

        """
        Update member status

        Format of JSON to post:
        {
            "status": ""
        }

        Sample JSON:
        {
            "status": "suspended"
        }
        """
        req_data = request.get_json()
        if not isinstance(req_data, dict):
            return err_response("Valid JSON body object required.")

        member_status = req_data.get("status", "")
        if not isinstance(member_status, str) or not member_status:
            return err_response("Valid status string required.")

        # Accept the expanded status set; map the legacy 'suspended' to 'inactive'.
        if member_status == constants.STATUS_SUSPENDED:
            member_status = constants.STATUS_INACTIVE
        if member_status not in constants.MEMBER_STATUSES:
            return err_response("Status must be one of: " + ", ".join(constants.MEMBER_STATUSES))

        member = db.session.query(Member_db).filter_by(username=key).first()

        if member is None:
            return err_response(msg="No member found with key " + key, code=404)

        old_status = member.status if member.status is not None else constants.STATUS_PENDING
        activated = old_status != constants.STATUS_ACTIVE and member_status == constants.STATUS_ACTIVE
        deactivated = old_status == constants.STATUS_ACTIVE and member_status != constants.STATUS_ACTIVE

        member.status = member_status
        try:
            db.session.commit()
        except Exception as e:
            db.session.rollback()
            app.logger.error(f"Failed to update member status {member.id}: {e}")
            raise

        # Activation/deactivation email notifications — disabled by default:
        # user communication is handled by the Hub environment (see
        # settings.MEMBER_EMAIL_NOTIFICATIONS_ENABLED).
        if settings.MEMBER_EMAIL_NOTIFICATIONS_ENABLED:
            # Send "Account Activated" email notification to Member & Admins
            if activated:
                send_user_status_update_active_user_email(member, proxied_url(request))
                send_user_status_change_email(member, False, True, proxied_url(request))

            # Send "Account Deactivated" email notification to Member & Admins
            if deactivated:
                send_user_status_update_suspended_user_email(member, proxied_url(request))
                send_user_status_change_email(member, False, False, proxied_url(request))

        member_schema = MemberSchema()
        return json.loads(member_schema.dumps(member))


@ns.route('/<string:key>/review')
class MemberReview(Resource):

    @api.doc(security='ApiKeyAuth')
    @login_required(role=Role.ROLE_ADMIN)
    def post(self, key):
        """
        Admin: update a member's status, role, and/or organization membership
        in a single action, recording an audit entry (member_log) for each
        changed dimension. Any field omitted is left unchanged; a single
        (optional) comment is stored on every entry written this call.
        (The welcome email is a separate action: see /<key>/welcome-email.)

        Format of JSON to post:
        {
            "status": "active",
            "role_id": 2,
            "organization_ids": [1, 2],
            "invited_to_slack": true,
            "added_to_mailing_list": true,
            "comment": "Approved after review"
        }
        """
        req_data = request.get_json()
        if not isinstance(req_data, dict):
            return err_response("Valid JSON body object required.")

        member = db.session.query(Member_db).filter_by(username=key).first()
        if member is None:
            return err_response(msg="No member found with username " + key,
                                code=status.HTTP_404_NOT_FOUND)

        admin = get_authorized_user()
        if admin is None:
            return err_response(msg="Could not identify the acting admin.",
                                code=status.HTTP_401_UNAUTHORIZED)

        comment = req_data.get("comment") or None

        # --- Status ---
        if req_data.get("status") is not None:
            new_status = req_data["status"]
            if new_status == constants.STATUS_SUSPENDED:
                new_status = constants.STATUS_INACTIVE
            if new_status not in constants.MEMBER_STATUSES:
                return err_response("Status must be one of: " + ", ".join(constants.MEMBER_STATUSES))
            old_status = member.status or constants.STATUS_PENDING
            if new_status != old_status:
                member.status = new_status
                record_member_change(member.id, admin.id, MemberLogChange.CHANGE_STATUS,
                                     old_status, new_status, comment)

        # --- Role ---
        if req_data.get("role_id") is not None:
            new_role_id = req_data["role_id"]
            if new_role_id != member.role_id:
                old_role, new_role = role_name(member.role_id), role_name(new_role_id)
                member.role_id = new_role_id
                record_member_change(member.id, admin.id, MemberLogChange.CHANGE_ROLE,
                                     old_role, new_role, comment)

        # --- Organizations (surgical add/remove; audit as a CSV of org names) ---
        if req_data.get("organization_ids") is not None:
            desired = {int(o) for o in req_data["organization_ids"]}
            current_rows = db.session.query(OrganizationMembership).filter_by(member_id=member.id).all()
            current = {r.org_id for r in current_rows}
            if desired != current:
                old_csv = org_names_csv(member.id)
                for r in current_rows:
                    if r.org_id not in desired:
                        db.session.delete(r)
                for org_id in desired - current:
                    db.session.add(OrganizationMembership(
                        member_id=member.id, org_id=org_id, org_maintainer=False,
                        creation_date=datetime.utcnow()))
                db.session.flush()  # so org_names_csv reflects the new membership
                record_member_change(member.id, admin.id, MemberLogChange.CHANGE_ORG,
                                     old_csv, org_names_csv(member.id), comment)

        # --- Onboarding flags (boolean; audited as Yes/No) ---
        for field, change_type in (
            ("invited_to_slack", MemberLogChange.CHANGE_SLACK),
            ("added_to_mailing_list", MemberLogChange.CHANGE_MAILING),
        ):
            if req_data.get(field) is not None:
                new_val = bool(req_data[field])
                old_val = bool(getattr(member, field))
                if new_val != old_val:
                    setattr(member, field, new_val)
                    record_member_change(member.id, admin.id, change_type,
                                         "Yes" if old_val else "No",
                                         "Yes" if new_val else "No", comment)

        try:
            db.session.commit()
        except Exception as e:
            db.session.rollback()
            app.logger.error(f"Failed to review member {member.id}: {e}")
            raise

        member_schema = MemberSchema()
        result = json.loads(member_schema.dumps(member))
        result['organizations'] = get_member_organizations(member.id)
        return result


@ns.route('/<string:key>/welcome-email')
class MemberWelcomeEmail(Resource):

    @api.doc(security='ApiKeyAuth')
    @login_required(role=Role.ROLE_ADMIN)
    def get(self, key):
        """
        Admin: the default welcome email for a member — from, to, cc, and an
        editable subject and plain-text body — for preview before POSTing it.
        """
        member = db.session.query(Member_db).filter_by(username=key).first()
        if member is None:
            return err_response(msg="No member found with username " + key,
                                code=status.HTTP_404_NOT_FOUND)
        if not member.email:
            return err_response("Member has no email address on file.")
        return build_welcome_email_draft(member, proxied_url(request))

    @api.doc(security='ApiKeyAuth')
    @login_required(role=Role.ROLE_ADMIN)
    def post(self, key):
        """
        Admin: send the welcome email (getting-started guide: Hub login, docs,
        Slack invite, mailing list) to a member, CC'ing support. The subject
        and plain-text body — normally the GET draft, possibly edited — are
        sent as-is (the HTML part is generated from the text). A successful
        send marks the member invited_to_slack (the email carries the invite)
        and records 'Welcome Email' in the member log. SMTP failure -> 502.

        Format of JSON to post:
        {
            "subject": "Welcome to MAAP: your account has been activated",
            "body": "Hi Joe, ...",
            "comment": "optional audit note"
        }
        """
        req_data = request.get_json(silent=True)
        if not isinstance(req_data, dict):
            return err_response("Valid JSON body object required.")

        member = db.session.query(Member_db).filter_by(username=key).first()
        if member is None:
            return err_response(msg="No member found with username " + key,
                                code=status.HTTP_404_NOT_FOUND)
        if not member.email:
            return err_response("Cannot send a welcome email: member has no email address on file.")

        admin = get_authorized_user()
        if admin is None:
            return err_response(msg="Could not identify the acting admin.",
                                code=status.HTTP_401_UNAUTHORIZED)

        subject = (req_data.get("subject") or "").strip()
        body = req_data.get("body") or ""
        if not subject or not body.strip():
            return err_response("Subject and body are required.")
        comment = req_data.get("comment") or None

        try:
            send_welcome_email(member, proxied_url(request), subject=subject, body=body)
        except Exception as e:
            app.logger.error(f"Failed to send welcome email to {member.email} ({member.username}): {e}")
            return err_response("The welcome email could not be sent: " + (str(e) or e.__class__.__name__),
                                code=status.HTTP_502_BAD_GATEWAY)

        record_member_change(member.id, admin.id, MemberLogChange.CHANGE_WELCOME_EMAIL,
                             None, "Sent to " + member.email, comment)
        if not member.invited_to_slack:
            member.invited_to_slack = True
            record_member_change(member.id, admin.id, MemberLogChange.CHANGE_SLACK,
                                 "No", "Yes", comment)
        try:
            db.session.commit()
        except Exception as e:
            db.session.rollback()
            app.logger.error(f"Failed to record welcome email for member {member.id}: {e}")
            raise

        return {
            "sent": True,
            "to": member.email,
            "cc": get_welcome_email_cc(),
            "invited_to_slack": True,
        }


@ns.route('/<string:key>/log')
class MemberLogList(Resource):

    @api.doc(security='ApiKeyAuth')
    @login_required(role=Role.ROLE_ADMIN)
    def get(self, key):
        """Admin: the change history (audit log) for a member, newest first."""
        member = db.session.query(Member_db).filter_by(username=key).first()
        if member is None:
            return err_response(msg="No member found with username " + key,
                                code=status.HTTP_404_NOT_FOUND)

        logs = db.session.query(MemberLog) \
            .filter_by(member_id=member.id) \
            .order_by(MemberLog.updated.desc(), MemberLog.id.desc()).all()

        change_types = {c.id: c.change_type for c in db.session.query(MemberLogChange).all()}
        admin_ids = {log_row.admin_id for log_row in logs}
        admins = {
            m.id: m.username
            for m in db.session.query(Member_db).filter(Member_db.id.in_(admin_ids)).all()
        } if admin_ids else {}

        return [{
            "id": log_row.id,
            "change_type": change_types.get(log_row.member_log_change_id),
            "old_value": log_row.old_value,
            "new_value": log_row.new_value,
            "comment": log_row.comment,
            "admin_username": admins.get(log_row.admin_id),
            "updated": log_row.updated.isoformat() if log_row.updated else None,
        } for log_row in logs]


@ns.route('/self')
class Self(Resource):

    @api.doc(security='ApiKeyAuth')
    @login_required()
    def get(self):
        authorized_user = get_authorized_user()

        if authorized_user is None:
            return err_response(msg="No MAAP member record found for this account.",
                                code=status.HTTP_404_NOT_FOUND)

        cols = [
            Member_db.id,
            Member_db.username,
            Member_db.first_name,
            Member_db.last_name,
            Member_db.email,
            Member_db.status,
            Member_db.urs_token,
            Member_db.public_ssh_key,
            Member_db.public_ssh_key_name,
            Member_db.public_ssh_key_modified_date,
            Member_db.creation_date
        ]

        member = db.session \
            .query(Member_db) \
            .with_entities(*cols) \
            .filter_by(username=authorized_user.username) \
            .first()

        pgt_ticket = db.session \
            .query(MemberSession_db) \
            .with_entities(MemberSession_db.session_key) \
            .filter_by(member_id=member.id) \
            .order_by(MemberSession_db.id.desc()) \
            .first()

        member_session_schema = MemberSessionSchema()
        member_schema = MemberSchema()
        pgt_result = json.loads(member_session_schema.dumps(pgt_ticket))
        member_result = json.loads(member_schema.dumps(member))
        result = json.loads(json.dumps(dict(member_result.items() | pgt_result.items())))

        if 'proxy-ticket' in request.headers or 'cpticket' in request.headers:
            result['organizations'] = get_member_organizations(member.id)
            return result

        if 'Authorization' in request.headers:
            return result


@ns.route('/self/sshKey')
class PublicSshKeyUpload(Resource):

    @api.doc(security='ApiKeyAuth')
    @login_required()
    def post(self):
        if 'file' not in request.files:
            log.error('Upload attempt with no file')
            # Use a more specific error from werkzeug.exceptions or our custom ones
            raise BadRequest('No file uploaded.')

        member = get_authorized_user()
        f = request.files['file']

        # Sanitize filename first
        safe_filename = sanitize_filename(f.filename)

        try:
            # Validate the file (type, size, content)
            validate_ssh_key_file(f, settings.MAX_SSH_KEY_SIZE_BYTES, settings.ALLOWED_SSH_KEY_EXTENSIONS)
            # f.seek(0) # validate_ssh_key_file should reset seek(0) if it reads

            file_content = f.read().decode("utf-8") # Read after validation

            db.session.query(Member_db).filter(Member_db.id == member.id). \
                update({Member_db.public_ssh_key: file_content,
                        Member_db.public_ssh_key_name: safe_filename, # Use sanitized filename
                        Member_db.public_ssh_key_modified_date: datetime.utcnow()})
            try:
                db.session.commit()
            except Exception as e:
                db.session.rollback()
                app.logger.error(f"Failed to upload SSH key for member {member.id}: {e}")
                raise

            # Re-fetch member to get updated data for the response
            updated_member = db.session.query(Member_db).filter_by(id=member.id).first()
            member_schema = MemberSchema()
            return json.loads(member_schema.dumps(updated_member))

        except (InvalidFileTypeError, FileSizeTooLargeError, EmptyFileError) as e:
            log.error(f"SSH key upload validation failed for member {member.id}: {e.description}")
            # These exceptions are already werkzeug HTTPExceptions, so they will be handled by Flask/RestX
            raise e
        except UnicodeDecodeError:
            log.error(f"SSH key for member {member.id} is not valid UTF-8 text.")
            raise BadRequest("File content is not valid UTF-8 text.")
        except SQLAlchemyError as e:
            db.session.rollback()
            log.error(f"Database error updating SSH key for member {member.id}: {e}")
            # For database errors, we might want a more generic server error
            # Or a specific error if api.restplus handles SQLAlchemyError specifically
            raise ServiceUnavailable("Could not save SSH key due to a database error.")
        except Exception as e:
            db.session.rollback() # Ensure rollback for any other unexpected error
            log.error(f"Unexpected error updating SSH key for member {member.id}: {e}")
            # Fallback for truly unexpected errors
            raise ServiceUnavailable("An unexpected error occurred while saving the SSH key.")


    @api.doc(security='ApiKeyAuth')
    @login_required()
    def delete(self):
        member = get_authorized_user()

        try:
            db.session.query(Member_db).filter(Member_db.id == member.id). \
                update({Member_db.public_ssh_key: '',
                        Member_db.public_ssh_key_name: '',
                        Member_db.public_ssh_key_modified_date: datetime.utcnow()})
            db.session.commit()
        except Exception as e:
            db.session.rollback()
            app.logger.error(f"Failed to delete SSH key for member {member.id}: {e}")
            raise

        member_schema = MemberSchema()
        return json.loads(member_schema.dumps(member))


@ns.route('/self/secrets')
class Secrets(Resource):

    @api.doc(security='ApiKeyAuth')
    @login_required()
    def get(self):

        try:
            secrets = \
                (
                    db.session.query(
                        MemberSecret_db.secret_name,
                        MemberSecret_db.secret_value)
                    .filter_by(member_id=get_authorized_user().id)
                    .order_by(MemberSecret_db.secret_name)
                    .all())

            result = [{
                'secret_name': s.secret_name
            } for s in secrets]

            return result
        except SQLAlchemyError as ex:
            return err_response(ex, status.HTTP_500_INTERNAL_SERVER_ERROR)

    @api.doc(security='ApiKeyAuth')
    @login_required()
    def post(self):

        try:
            req_data = request.get_json()
            if not isinstance(req_data, dict):
                return err_response("Valid JSON body object required.")

            secret_name = req_data.get("secret_name", "")
            if not isinstance(secret_name, str) or not secret_name:
                return err_response("secret_name is required.")

            secret_value = req_data.get("secret_value", "")
            if not isinstance(secret_value, str) or not secret_value:
                return err_response("secret_value is required.")

            member = get_authorized_user()
            secret = db.session.query(MemberSecret_db).filter_by(member_id=member.id, secret_name=secret_name).first()

            if secret is not None:
                return err_response(msg="Secret already exists with name {}. Please delete and re-create the secret to update it's value. ".format(secret_name))

            encrypted_secret = fernet.encrypt(secret_value.encode()).decode("utf-8")

            new_secret = MemberSecret_db(member_id=member.id,
                                         secret_name=secret_name,
                                         secret_value=encrypted_secret,
                                         creation_date=datetime.utcnow())

            db.session.add(new_secret)
            try:
                db.session.commit()
            except Exception as e:
                db.session.rollback()
                app.logger.error(f"Failed to create secret '{secret_name}' for member {member.id}: {e}")
                raise

            return {
                'secret_name': secret_name
            }, status.HTTP_200_OK

        except SQLAlchemyError as ex:
            return err_response(ex, status.HTTP_500_INTERNAL_SERVER_ERROR)


@ns.route('/self/secrets/<string:name>')
class Secrets(Resource):

    @api.doc(security='ApiKeyAuth')
    @login_required()
    def get(self, name):

        try:
            secret = \
                (
                    db.session.query(
                        MemberSecret_db.secret_name,
                        MemberSecret_db.secret_value)
                    .filter_by(member_id=get_authorized_user().id, secret_name=name)
                    .first())

            if secret is None:
                return err_response(msg="No secret exists with name {}".format(name), code=status.HTTP_404_NOT_FOUND)

            result = {
                'secret_name': secret.secret_name,
                'secret_value': fernet.decrypt(secret.secret_value).decode("utf-8")
            }

            return result, status.HTTP_200_OK

        except SQLAlchemyError as ex:
            return err_response(ex, status.HTTP_500_INTERNAL_SERVER_ERROR)

    @api.doc(security='ApiKeyAuth')
    @login_required()
    def delete(self, name):

        try:
            member = get_authorized_user()
            secret = db.session.query(MemberSecret_db).filter_by(member_id=member.id, secret_name=name).first()

            if secret is None:
                return err_response(msg="No secret exists with name " + name)

            db.session.delete(secret)
            try:
                db.session.commit()
            except Exception as e:
                db.session.rollback()
                app.logger.error(f"Failed to delete secret '{name}' for member {member.id}: {e}")
                raise

            return custom_response("Successfully deleted secret {}".format(name))
        except SQLAlchemyError as ex:
            return err_response(ex, status.HTTP_500_INTERNAL_SERVER_ERROR)


@ns.route('/self/presignedUrlS3/<string:bucket>/<path:key>')
class PresignedUrlS3(Resource):
    expiration_param = reqparse.RequestParser()
    expiration_param.add_argument('exp', type=int, required=False, default=60 * 60 * 12)
    expiration_param.add_argument('ws', type=str, required=False, default="")

    @api.doc(security='ApiKeyAuth')
    @login_required()
    @api.expect(expiration_param)
    def get(self, bucket, key):

        expiration = request.args['exp']
        che_ws_namespace = request.args['ws'] if 'ws' in request.args else ''
        s3_path = self.mount_key_to_bucket(key, che_ws_namespace) if che_ws_namespace else key
        decoded_s3_path = parse.unquote(s3_path)

        # Extract AWS account ID from ARN (format: arn:aws:iam::ACCOUNT_ID:role/...)
        if not settings.WORKSPACE_BUCKET_ARN or '::' not in settings.WORKSPACE_BUCKET_ARN:
            return err_response(msg="Server configuration error: WORKSPACE_BUCKET_ARN not properly configured in API settings", code=status.HTTP_500_INTERNAL_SERVER_ERROR)
        
        account_id = settings.WORKSPACE_BUCKET_ARN.split('::')[1].split(':')[0]
        if not account_id or account_id == '???':
            return err_response(msg="Server configuration error: Unable to extract AWS account ID from WORKSPACE_BUCKET_ARN in API settings", code=status.HTTP_500_INTERNAL_SERVER_ERROR)
        
        # Verify that this key exists in the bucket before returning presigned s3 url
        try:
            head_object_params = {
                'Bucket': bucket,
                'Key': decoded_s3_path,
                'ExpectedBucketOwner': account_id
            }
            s3_client.head_object(**head_object_params)
        except Exception as e:
            error_code = e.response['Error']['Code']

            if error_code == "404":
                return err_response(msg=f"Error: The bucket '{bucket}' does not contain the requested file", code=status.HTTP_404_NOT_FOUND)
            elif error_code == "403":
                # If getting this error message, verify correct AWS account ID in settings.WORKSPACE_BUCKET_ARN
                return err_response(msg=f"Permission denied accessing the requested file in bucket '{bucket}'", code=status.HTTP_403_FORBIDDEN)
            else:
                # If getting a 400 error, should verify AWS account ID in API settings.WORKSPACE_BUCKET_ARN
                print(f"AWS Security/Network Error: {e}")
                return err_response(msg=f"Error getting presigned url in bucket '{bucket}' for the requested file", code=status.HTTP_500_INTERNAL_SERVER_ERROR)

        url = s3_client.generate_presigned_url(
            'get_object',
            Params={
                'Bucket': bucket,
                'Key': parse.unquote(s3_path)
            },
            ExpiresIn=expiration

        )

        response = jsonify(url=url)
        response.headers.add('Access-Control-Allow-Origin', '*')

        return response

    def mount_key_to_bucket(self, key, ws):

        if key.startswith(settings.WORKSPACE_MOUNT_PRIVATE):
            return key.replace(settings.WORKSPACE_MOUNT_PRIVATE, ws)
        elif key.startswith(settings.WORKSPACE_MOUNT_PUBLIC):
            return key.replace(settings.WORKSPACE_MOUNT_PUBLIC, f'{settings.AWS_SHARED_WORKSPACE_BUCKET_PATH}/{ws}')
        elif key.startswith(settings.WORKSPACE_MOUNT_SHARED):
            return key.replace(settings.WORKSPACE_MOUNT_SHARED, settings.AWS_SHARED_WORKSPACE_BUCKET_PATH)
        elif key.startswith(settings.WORKSPACE_MOUNT_TRIAGE):
            return key.replace(settings.WORKSPACE_MOUNT_TRIAGE, settings.AWS_TRIAGE_WORKSPACE_BUCKET_PATH)
        else:
            return key


@ns.route('/self/awsAccess/requesterPaysBucket')
class AwsAccessRequesterPaysBucket(Resource):
    expiration_param = reqparse.RequestParser()
    expiration_param.add_argument('exp', type=int, required=False, default=60 * 60 * 12)

    @api.doc(security='ApiKeyAuth')
    @login_required()
    @api.expect(expiration_param)
    def get(self):
        member = get_authorized_user()

        expiration = request.args['exp']
        sts_client = boto3.client('sts')
        assumed_role_object = sts_client.assume_role(
            DurationSeconds=int(expiration),
            RoleArn=settings.AWS_REQUESTER_PAYS_BUCKET_ARN,
            RoleSessionName="MAAP-session-" + member.username
        )
        credentials = assumed_role_object['Credentials']

        response = jsonify(
            aws_access_key_id=credentials['AccessKeyId'],
            aws_secret_access_key=credentials['SecretAccessKey'],
            aws_session_token=credentials['SessionToken']
        )

        response.headers.add('Access-Control-Allow-Origin', '*')

        return response


@ns.route('/self/awsAccess/edcCredentials/<string:endpoint_uri>')
class AwsAccessEdcCredentials(Resource):
    """
    Earthdata Cloud Temporary s3 Credentials

        Obtain temporary s3 credentials to access Earthdata Cloud resources

        Example:
        https://api.maap-project.org/api/self/edcCredentials/https%3A%2F%2Fdata.lpdaac.earthdatacloud.nasa.gov%2Fs3credentials
    """

    @api.doc(security='ApiKeyAuth')
    @login_required()
    def get(self, endpoint_uri):
        s = requests.Session()
        maap_user = get_authorized_user()

        if maap_user is None:
            return Response('Unauthorized', status=status.HTTP_401_UNAUTHORIZED)
        else:
            json_response = get_edc_credentials(endpoint_uri=endpoint_uri, user_id=maap_user.id)

            response = jsonify(
                accessKeyId=json_response['accessKeyId'],
                secretAccessKey=json_response['secretAccessKey'],
                sessionToken=json_response['sessionToken'],
                expiration=json_response['expiration']
            )

            response.headers.add('Access-Control-Allow-Origin', '*')

            return response


@ns.route('/self/awsAccess/workspaceBucket')
class AwsAccessUserBucketCredentials(Resource):
    """
    User Bucket Temporary s3 Credentials

        Obtain temporary s3 credentials to access a user's s3 bucket

        Example:
        https://api.maap-project.org/api/self/awsAccess/workspaceBucket
    """

    @api.doc(security='ApiKeyAuth')
    @login_required()
    def get(self):
        maap_user = get_authorized_user()

        if not maap_user:
            return Response('Unauthorized', status=401)

        # Guaranteed to at least always return default
        config = get_config_from_api(request.host)
        workspace_bucket = config["workspace_bucket"]

        # Build the STS policy and collect authorized paths
        policy, authorized_s3_paths = build_user_s3_policy(workspace_bucket, maap_user.username, maap_user.id)

        # Call the assume_role method of the STSConnection object
        assumed_role_object = sts_client.assume_role(
            RoleArn=settings.WORKSPACE_BUCKET_ARN,
            RoleSessionName=f'workspace-session-{maap_user.username}',
            Policy=policy,
            DurationSeconds=(60 * 60 * 12)  # 12 hours, which is the max allowed by AWS for a custom policy with assume_role
        )

        response = jsonify(
            credentials={
                "aws_access_key_id": assumed_role_object['Credentials']['AccessKeyId'],
                "aws_secret_access_key": assumed_role_object['Credentials']['SecretAccessKey'],
                "aws_session_token": assumed_role_object['Credentials']['SessionToken'],
                "expires_at": assumed_role_object['Credentials']['Expiration'].strftime("%Y-%m-%dT%H:%M:%S%z")
            },
            authorized_s3_paths=authorized_s3_paths
        )

        response.headers.add('Access-Control-Allow-Origin', '*')

        return response


def creds_expiration_utc(_key, creds, now_utc_cred: float) -> float:
    """Return the UTC time that is halfway between now and the expiration time
    of a credentials object.

    Assume ``creds`` is an object containing the key ``'expiration'`` associated
    to a ``str`` value representing the expiration date/time of the credentials
    in the format ``'%Y-%m-%d %H:%M:%S%z'``.

    If there is no such key, or the associated value cannot be successfully
    parsed into a ``datetime`` value using the format above, return ``now_utc``.
    Otherwise, return a datetime value halfway between ``now_utc`` and the
    parsed expiration value (converted to UTC).

    Note that if the parsed value is prior to ``now_utc``, the returned value
    will also be prior to ``now_utc``, halfway between both values.
    """

    try:
        expiration = creds['expiration']
        expiration_dt = datetime.strptime(expiration, "%Y-%m-%d %H:%M:%S%z")
        expiration_dt_utc = expiration_dt.astimezone(timezone.utc).timestamp() * 1000
    except (KeyError, ValueError):
        expiration_dt_utc = now_utc_cred

    # Expire creds in half the actual expiration time
    return expiration_dt_utc - (expiration_dt_utc - now_utc_cred) / 2


def now_utc() -> float:
    """Return the current datetime value in UTC."""
    return datetime.now(timezone.utc).timestamp() * 1000


# lock= makes the shared cache safe under threaded gunicorn workers (gthread);
# without it, concurrent expiry/insert from two request threads can corrupt it.
@cached(TLRUCache(ttu=creds_expiration_utc, timer=now_utc, maxsize=128), lock=threading.RLock())
def get_edc_credentials(endpoint_uri, user_id):
    """Get EDC credentials for a user from an endpoint.

    Credentials are cached for the given endpoint and user for half the time the
    credentials are valid to avoid unnecessary generation of new credentials and
    to minimize load on the endpoint, while also ensuring reasonable "freshness".
    """
    endpoint = parse.unquote(endpoint_uri)
    urs_token = get_urs_token(user_id)

    if not urs_token:
        log.warning(f"No EDL token on file for member {user_id}; cannot request credentials from {endpoint}")
        raise AuthenticationError(
            "No Earthdata Login token is linked to this MAAP account. "
            "Sign in to the MAAP ADE to link your Earthdata Login, then retry.")

    s = requests.Session()

    s.headers.update(
        {
            'Authorization': f'Bearer {urs_token}',
            'Connection': 'close'
        }
    )

    edl_response = s.get(endpoint, allow_redirects=False)

    # The DAAC redirects to the EDL login page rather than returning 401 when
    # the bearer token is missing, expired or revoked. Report that as an auth
    # failure instead of letting the HTML body surface as a 503 below.
    if 300 <= edl_response.status_code < 400:
        log.warning(f"EDL credentials request for endpoint {endpoint} was redirected to "
                    f"{edl_response.headers.get('Location')}: the stored Earthdata Login token was rejected")
        raise AuthenticationError(
            "Earthdata Login rejected the stored token. "
            "Sign in to the MAAP ADE again to refresh your Earthdata Login, then retry.")

    if edl_response.status_code in (status.HTTP_401_UNAUTHORIZED, status.HTTP_403_FORBIDDEN):
        # Typically an unaccepted DAAC EULA or an application the user has not
        # authorized. Pass EDL's explanation through with the matching status.
        try:
            detail = edl_response.json().get("error_description") or edl_response.text[:200]
        except ValueError:
            detail = edl_response.text[:200]
        log.warning(f"EDL credentials request denied with status {edl_response.status_code} for endpoint {endpoint}: {detail}")
        exc = AuthenticationError if edl_response.status_code == status.HTTP_401_UNAUTHORIZED else Forbidden
        raise exc(f"Earthdata Login denied access to {endpoint}: {detail}")

    if not edl_response.ok:
        log.error(f"EDL credentials request failed with status {edl_response.status_code} for endpoint {endpoint}: {edl_response.text}")
        raise ExternalServiceError(f"EDL credentials request failed with status {edl_response.status_code}")

    if not edl_response.text:
        log.error(f"EDL credentials request returned empty response for endpoint {endpoint}")
        raise ExternalServiceError("EDL credentials request returned an empty response")

    try:
        return edl_response.json()
    except requests.exceptions.JSONDecodeError:
        log.error(f"EDL credentials response is not valid JSON for endpoint {endpoint}. "
                   f"Content-Type: {edl_response.headers.get('Content-Type')}. "
                   f"Response body: {edl_response.text[:500]}")
        raise ExternalServiceError("EDL credentials response is not valid JSON")
