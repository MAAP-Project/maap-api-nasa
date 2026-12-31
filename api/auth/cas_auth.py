from datetime import timedelta, datetime, timezone

import flask
import requests
import sqlalchemy
from flask import request, json
from flask_api import status
from xmltodict import parse
from flask import current_app
from .cas_urls import create_cas_proxy_url, create_cas_validate_url, create_cas_proxy_validate_url
from api.maap_database import db
from api.models.member import Member
from api.models.member_session import MemberSession
from api import settings
from api import constants
from Crypto.PublicKey import RSA
from Crypto.Cipher import PKCS1_v1_5
from Crypto import Random
from Crypto.Hash import SHA
import base64
from base64 import b64decode
from api.utils.url_util import proxied_url
from api.utils.member_util import create_member_from_identity
import ast
import socket # For socket.timeout
from xml.parsers.expat import ExpatError # For XML parsing errors
from api.models.role import Role
from api.utils.security_utils import AuthenticationError, ExternalServiceError


try:
    from urllib import urlopen, URLError # URLError for network issues
except ImportError:
    from urllib.request import urlopen, URLError # URLError for network issues


blueprint = flask.Blueprint('cas', __name__)

PROXY_TICKET_PREFIX = "PGT-"
JWT_TOKEN_PREFIX = "jwt:"
INVALID_PGT_MESSAGE = "invalid proxy granting ticket"
MEMBER_STATUS_ACTIVE = "active"
MEMBER_STATUS_SUSPENDED = "suspended"


def utcnow():
    """Naive UTC now — timestamp columns (member, member_session) store naive UTC."""
    return datetime.now(timezone.utc).replace(tzinfo=None)
EDL_BROKER_ALIAS = "edl"

# Refresh the stored EDL (URS) access token this long before it expires.
EDL_TOKEN_REFRESH_BUFFER = timedelta(minutes=5)


def edl_token_uid(token):
    """Return the ``uid`` claim of an EDL (URS) JWT access token, read without
    signature verification, or None when the token is missing, opaque (pre-JWT
    EDL tokens) or carries no uid claim."""
    if not token or not isinstance(token, str):
        return None
    try:
        payload = token.split(".")[1]
        claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
        uid = claims.get("uid")
        return uid if isinstance(uid, str) and uid else None
    except (IndexError, ValueError, TypeError, AttributeError):
        return None


def urs_token_belongs_to(member):
    """True unless the member's stored EDL token verifiably belongs to a different
    EDL identity. Opaque tokens cannot be checked and are trusted. ESA users
    deliberately carry the shared ESA system account's token (see
    start_member_session), so that identity is allowed for everyone."""
    uid = edl_token_uid(member.urs_token)
    if uid is None:
        return True
    if uid.lower() == (member.username or "").lower():
        return True
    if settings.ESA_EDL_SYS_ACCOUNT and uid.lower() == settings.ESA_EDL_SYS_ACCOUNT.lower():
        return True
    return False


def _clear_urs_tokens(member):
    """Drop the member's stored EDL token set. Returns True on success."""
    member.urs_token = None
    member.urs_refresh_token = None
    member.urs_token_expiration = None
    try:
        db.session.commit()
        return True
    except Exception:
        db.session.rollback()
        current_app.logger.exception(f"Failed to clear URS token for {member.username}")
        return False

def validate(service, ticket):
    """
    Will attempt to validate the ticket. If validation fails False
    is returned. If validation is successful then True is returned
    and the validated username is saved in the session under the
    key `CAS_USERNAME_SESSION_KEY`.
    """

    current_app.logger.debug("validating token {}".format(ticket))

    cas_validate_url = create_cas_validate_url(
        current_app.config['CAS_SERVER'],
        '/cas/p3/serviceValidate',
        service,
        ticket) + '&pgtUrl=' + current_app.config['CAS_SERVER']

    current_app.logger.debug("Making GET request to {}".format(cas_validate_url))

    try:
        response = urlopen(cas_validate_url, timeout=settings.REQUESTS_TIMEOUT_SECONDS)
        xmldump = response.read().strip().decode('utf8', 'ignore')
        xml_from_dict = parse(xmldump) # This can raise ExpatError

        success_auth = xml_from_dict.get("cas:serviceResponse", {}).get("cas:authenticationSuccess")
        success_proxy = xml_from_dict.get("cas:serviceResponse", {}).get("cas:proxySuccess")

        is_valid = bool(success_auth or success_proxy)

        if is_valid:
            attributes_parent = success_auth or success_proxy # Get the one that exists
            attributes = attributes_parent.get("cas:attributes", {})
            pg_ticket = get_cas_attribute_value(attributes, 'proxyGrantingTicket')
            if not pg_ticket:
                 current_app.logger.warning("No proxyGrantingTicket found in CAS response.")
                 raise AuthenticationError("Missing proxyGrantingTicket from CAS.")
            return validate_proxy(pg_ticket, True)
        else:
            failure_message = xml_from_dict.get("cas:serviceResponse", {}).get("cas:authenticationFailure", {}).get("#text", "Unknown CAS validation error")
            current_app.logger.warning(f"CAS validation failed: {failure_message}")
            raise AuthenticationError(f"CAS ticket validation failed: {failure_message}")

    except (URLError, socket.timeout) as e:
        current_app.logger.error(f"CAS server connection failed or timed out: {e}")
        raise ExternalServiceError("CAS server connection failed or timed out.")
    except ExpatError as e:
        current_app.logger.error(f"Failed to parse XML response from CAS: {e}")
        raise AuthenticationError("Invalid XML response from CAS server.")
    except ValueError as e: # Catching if decode fails or parse has other issues
        current_app.logger.error(f"CAS returned unexpected result or malformed XML: {e}")
        raise AuthenticationError("CAS returned unexpected or malformed response.")
    except AuthenticationError: # Re-raise our own specific auth errors
        raise
    except Exception as e: # Catch-all for other unexpected errors during validation
        current_app.logger.error(f"Unexpected error during CAS ticket validation: {e}")
        raise ExternalServiceError("An unexpected error occurred during CAS ticket validation.")


def validate_proxy(ticket, auto_create_member=False):
    """
    Will attempt to validate the proxy ticket. If validation fails, then None
    is returned. If validation is successful, then a Member object is returned
    and the validated proxy ticket is saved in the session db table while the
    validated attributes are saved under member db table.
    """

    pgt_token_duration_in_days = 60

    current_app.logger.debug("validating token {0}".format(ticket))
    decrypted_ticket = decrypt_proxy_ticket(ticket)

    if not decrypted_ticket:
        # Not a CAS ticket at all (e.g. an opaque string that does not decrypt),
        # so there is nothing for the CAS server to validate.
        current_app.logger.debug(INVALID_PGT_MESSAGE)
        return None

    cas_session = db.session.query(MemberSession).filter_by(session_key=decrypted_ticket).first()

    # Check for active session created within allowed timespan
    if cas_session is not None and cas_session.creation_date + timedelta(days=pgt_token_duration_in_days) > utcnow():
        return cas_session
    else:
        cas_validate_proxy_url = create_cas_proxy_url(
            current_app.config['CAS_SERVER'],
            proxied_url(request),
            decrypted_ticket
        )

        cas_response = validate_cas_request(cas_validate_proxy_url)

        if cas_response[0]:
            current_app.logger.debug("valid proxy granting ticket")

            xml_from_dict = cas_response[1]["cas:serviceResponse"]["cas:proxySuccess"]
            proxy_ticket = xml_from_dict["cas:proxyTicket"]

            proxy_validate_url = create_cas_proxy_validate_url(
                current_app.config['CAS_SERVER'],
                proxied_url(request),
                proxy_ticket
            )

            cas_proxy_response = validate_cas_request(proxy_validate_url)

            if cas_proxy_response[0]:
                return start_member_session(cas_proxy_response, decrypted_ticket, auto_create_member)

    current_app.logger.debug(INVALID_PGT_MESSAGE)
    return None


def validate_bearer(token):
    """
    Will attempt to validate the bearer token. If validation fails, then None
    is returned. If validation is successful, then a Member object is returned.
    """

    current_app.logger.debug("validating token {0}".format(token))
    url = current_app.config['CAS_SERVER'] + '/oauth2.0/profile'
    headers = {'Authorization': 'Bearer ' + token}

    try:
        resp = requests.get(url, headers=headers, timeout=settings.REQUESTS_TIMEOUT_SECONDS)
        resp.raise_for_status()  # Raises HTTPError for 4xx/5xx responses

        return resp.json() # This can raise json.JSONDecodeError

    except requests.exceptions.Timeout:
        current_app.logger.error(f"Timeout connecting to CAS server for bearer token validation at {url}")
        raise ExternalServiceError("Authentication service timed out.")
    except requests.exceptions.ConnectionError:
        current_app.logger.error(f"Connection error to CAS server for bearer token validation at {url}")
        raise ExternalServiceError("Could not connect to authentication service.")
    except requests.exceptions.HTTPError as e:
        # This catches 4xx and 5xx errors from resp.raise_for_status()
        if e.response.status_code == status.HTTP_401_UNAUTHORIZED or e.response.status_code == status.HTTP_403_FORBIDDEN:
            current_app.logger.warning(f"Invalid bearer token. CAS server responded with {e.response.status_code}.")
            raise AuthenticationError("Invalid bearer token.")
        else:
            current_app.logger.error(f"CAS server returned HTTP {e.response.status_code} for bearer token validation.")
            raise ExternalServiceError(f"Authentication service returned an error: {e.response.status_code}")
    except json.JSONDecodeError:
        current_app.logger.error("Failed to decode JSON response from CAS server during bearer token validation.")
        raise AuthenticationError("Invalid response from authentication service.")
    except Exception as e: # Catch-all for other unexpected errors
        current_app.logger.error(f"Unexpected error during bearer token validation: {e}")
        raise ExternalServiceError("An unexpected error occurred during token validation.")

def validate_third_party(secret_token):
    return secret_token == settings.THIRD_PARTY_SECRET_TOKEN_GITLAB

def validate_cas_request(cas_url):

    xml_from_dict = {}
    is_valid = False

    current_app.logger.debug(f"Making GET request to {cas_url}")

    try:
        response = urlopen(cas_url, timeout=settings.REQUESTS_TIMEOUT_SECONDS)
        xmldump = response.read().strip().decode('utf8', 'ignore')
        xml_from_dict = parse(xmldump) # Can raise ExpatError

        # Check for successful authentication or proxy success
        auth_success = xml_from_dict.get("cas:serviceResponse", {}).get("cas:authenticationSuccess")
        proxy_success = xml_from_dict.get("cas:serviceResponse", {}).get("cas:proxySuccess")

        is_valid = bool(auth_success or proxy_success)

        if not is_valid:
            failure_node = xml_from_dict.get("cas:serviceResponse", {}).get("cas:authenticationFailure")
            if failure_node:
                error_code = failure_node.get("@code", "UNKNOWN_ERROR")
                error_message = failure_node.get("#text", "CAS request failed without detailed message.")
                current_app.logger.warning(f"CAS request failed. Code: {error_code}. Message: {error_message}. URL: {cas_url}")
                # Do not raise AuthenticationError here, let the caller decide.
                # This function's contract is to return (is_valid, xml_dict)
            else: # Should not happen if CAS is behaving, but good to log
                current_app.logger.warning(f"CAS request to {cas_url} was not successful and no failure node found in response.")

        return is_valid, xml_from_dict

    except (URLError, socket.timeout) as e:
        current_app.logger.error(f"CAS server connection failed or timed out for URL {cas_url}: {e}")
        raise ExternalServiceError(f"CAS server connection failed or timed out: {e}")
    except ExpatError as e:
        current_app.logger.error(f"Failed to parse XML response from CAS for URL {cas_url}: {e}")
        # Potentially return is_valid = False and an empty dict or specific error structure in xml_from_dict
        # For now, let's raise to indicate a severe issue with the response.
        raise AuthenticationError(f"Invalid XML response from CAS server: {e}")
    except ValueError as e: # Catching if decode fails
        current_app.logger.error(f"CAS returned unexpected result (e.g. decode error) for URL {cas_url}: {e}")
        raise AuthenticationError(f"CAS returned unexpected or malformed response: {e}")
    except Exception as e: # Catch-all for other unexpected errors
        current_app.logger.error(f"Unexpected error during CAS request to {cas_url}: {e}")
        raise ExternalServiceError(f"An unexpected error occurred during CAS request: {e}")


def start_member_session(cas_response, ticket, auto_create_member=False):

    xml_from_dict = cas_response[1]["cas:serviceResponse"]["cas:authenticationSuccess"]
    attributes = xml_from_dict.get("cas:attributes", {})
    usr = get_cas_attribute_value(attributes, 'preferred_username')

    member = db.session.query(Member).filter_by(username=usr).first()
    urs_access_token = get_cas_attribute_value(attributes, 'access_token')
    is_esa_user = get_cas_attribute_value(attributes, 'iss') == settings.ESA_ISS_HOST

    if is_esa_user:
        esa_system_account = db.session.query(Member).filter_by(username=settings.ESA_EDL_SYS_ACCOUNT).first()

        if esa_system_account is None:
            current_app.logger.warning(f"No ESA system account found for user {usr}.")
        else:
            urs_access_token = esa_system_account.urs_token 

    if member is None and (auto_create_member or is_esa_user):
        member = Member(first_name=get_cas_attribute_value(attributes, 'given_name'),
                        last_name=get_cas_attribute_value(attributes, 'family_name'),
                        username=usr,
                        email=get_cas_attribute_value(attributes, 'email'),
                        organization=get_cas_attribute_value(attributes, 'organization'),
                        urs_token=urs_access_token,
                        role_id=Role.ROLE_MEMBER if is_esa_user else Role.ROLE_GUEST,
                        status=MEMBER_STATUS_ACTIVE if is_esa_user else MEMBER_STATUS_SUSPENDED,
                        creation_date=utcnow())
        try:
            db.session.add(member)
        except Exception as e:
            db.session.rollback()
            current_app.logger.error(f"Failed to add new member {usr}: {e}")
            raise
    else:
        member.urs_token = urs_access_token

    try:
        db.session.commit()
    except Exception as e:
        db.session.rollback()
        current_app.logger.error(f"Failed to update member {usr}: {e}")
        raise

    member_session = MemberSession(member_id=member.id, session_key=ticket, creation_date=utcnow())
    try:
        db.session.add(member_session)
        db.session.commit()
    except Exception as e:
        db.session.rollback()
        current_app.logger.error(f"Failed to create member session for {usr}: {e}")
        raise

    return member_session


def _jwt_has_compute_role(decoded_jwt):
    """Check if the JWT role array includes at least one role starting with 'CPU:' or 'GPU:'."""
    roles = decoded_jwt.get("roles", [])
    if isinstance(roles, str):
        roles = [roles]
    return any(r.startswith("CPU:") or r.startswith("GPU:") for r in roles if isinstance(r, str))


def start_member_session_jwt(decoded_jwt, token_string, auto_create_member=False):

    usr = decoded_jwt.get("preferred_username")

    member = db.session.query(Member).filter_by(username=usr).first()

    # Auto-create member if JWT contains a valid compute role (CPU: or GPU:)
    if not auto_create_member:
        auto_create_member = _jwt_has_compute_role(decoded_jwt)

    if member is None and auto_create_member:
        member = Member(first_name=decoded_jwt.get("given_name"),
                        last_name=decoded_jwt.get("family_name"),
                        username=usr,
                        email=decoded_jwt.get("email"),
                        role_id=Role.ROLE_MEMBER,
                        status=MEMBER_STATUS_ACTIVE,
                        creation_date=utcnow())
        try:
            db.session.add(member)
            db.session.commit()
        except Exception as e:
            db.session.rollback()
            current_app.logger.error(f"Failed to add new member {usr}: {e}")
            raise
    elif member is None:
        # Keycloak-era replacement for the CAS login auto-create: the first
        # authenticated touch registers the user as a suspended guest
        # (pre-approved emails activate immediately). Creation is silent —
        # new-user email notifications are handled by the Hub environment,
        # and member activation remains a manual admin step.
        member = create_member_from_identity(
            username=usr,
            email=decoded_jwt.get("email"),
            first_name=decoded_jwt.get("given_name"),
            last_name=decoded_jwt.get("family_name"),
            organization=decoded_jwt.get("organization"))

    if member is None:
        # Defensive: auto-creation failed — treat as an authenticated identity
        # with no member record rather than crashing the auth path.
        current_app.logger.error(f"Unable to resolve or auto-create member for {usr}.")
        return None

    refresh_urs_token(member, token_string)

    try:
        query = sqlalchemy.text(
            """INSERT INTO member_session (member_id, session_key, creation_date)
            VALUES (:member_id, :session_key, :creation_date)
            ON CONFLICT (session_key) DO NOTHING;""")
        db.session.execute(query, {"member_id": member.id,
                                   "session_key": token_string,
                                   "creation_date": utcnow()})
    except Exception as e:
        db.session.rollback()
        current_app.logger.error(f"Failed to create member session for {usr}: {e}")
        raise

    return member


def refresh_urs_token(member, kc_access_token=None):
    """Ensure member.urs_token holds a valid EDL (URS) access token, refreshing
    it when missing or close to expiring. Refreshes directly against the EDL
    token endpoint using the stored refresh token; falls back to the Keycloak
    EDL broker endpoint when a live Keycloak access token is available (i.e. at
    login), which also (re)bootstraps the stored refresh token. Failures are
    logged and leave the existing token in place — they must not break
    authentication.

    A stored token set that was issued to a different EDL identity (e.g. an
    admin backfill during the Keycloak migration) is never refreshed, since
    that would only mint another token for the wrong user. It is replaced from
    the Keycloak broker when a live Keycloak token is available and dropped
    otherwise, so callers fail closed instead of acting as someone else."""
    if not urs_token_belongs_to(member):
        current_app.logger.warning(
            f"Stored EDL token for {member.username} belongs to EDL user "
            f"{edl_token_uid(member.urs_token)}; discarding it.")
        if kc_access_token and _refresh_edl_token_from_broker(member, kc_access_token) \
                and urs_token_belongs_to(member):
            return
        _clear_urs_tokens(member)
        return

    now = utcnow()
    if member.urs_token and member.urs_token_expiration is not None \
            and now < member.urs_token_expiration - EDL_TOKEN_REFRESH_BUFFER:
        return

    if member.urs_refresh_token and _refresh_edl_token_direct(member):
        return

    if kc_access_token:
        _refresh_edl_token_from_broker(member, kc_access_token)


def get_urs_token(member_id):
    """Return a valid EDL (URS) access token for the member, refreshing the
    stored token first when it is missing or close to expiring. Returns None
    if the member does not exist."""
    member = db.session.query(Member).filter_by(id=member_id).first()
    if member is None:
        return None
    refresh_urs_token(member)
    return member.urs_token


def _refresh_edl_token_direct(member):
    """Refresh the member's EDL token set directly against the EDL token
    endpoint using the stored refresh token. Returns True on success."""
    try:
        resp = requests.post(
            settings.EDL_TOKEN_URL,
            data={'grant_type': 'refresh_token', 'refresh_token': member.urs_refresh_token},
            headers={'Authorization': f'Basic {settings.MAAP_EDL_CREDS}'},
            timeout=settings.REQUESTS_TIMEOUT_SECONDS,
        )
        if resp.status_code != 200:
            current_app.logger.warning(
                f"EDL token refresh returned {resp.status_code} for {member.username}: {resp.text[:200]}")
            return False
        token = resp.json()
    except Exception as e:
        current_app.logger.warning(f"EDL token refresh failed for {member.username}: {e}")
        return False

    expiration = None
    if token.get("expires_in") is not None:
        expiration = utcnow() + timedelta(seconds=int(token["expires_in"]))

    return _persist_urs_tokens(member, token.get("access_token"),
                               token.get("refresh_token"), expiration)


def _refresh_edl_token_from_broker(member, kc_access_token):
    """Refresh the member's EDL token set from the Keycloak EDL broker
    endpoint. Returns True on success."""
    broker_token = fetch_edl_broker_token(kc_access_token)
    if not broker_token:
        return False

    # Prefer the absolute expiration epoch; fall back to expires_in if absent.
    expiration = None
    if broker_token.get("accessTokenExpiration") is not None:
        expiration = datetime.fromtimestamp(broker_token["accessTokenExpiration"],
                                            tz=timezone.utc).replace(tzinfo=None)
    elif broker_token.get("expires_in") is not None:
        expiration = utcnow() + timedelta(seconds=int(broker_token["expires_in"]))

    return _persist_urs_tokens(member, broker_token.get("access_token"),
                               broker_token.get("refresh_token"), expiration)


def _persist_urs_tokens(member, access_token, refresh_token, expiration):
    """Persist a refreshed EDL token set on the member. Returns True on success."""
    if not access_token:
        return False

    member.urs_token = access_token
    member.urs_token_expiration = expiration
    if refresh_token:
        member.urs_refresh_token = refresh_token
    try:
        db.session.commit()
        return True
    except Exception:
        db.session.rollback()
        current_app.logger.exception(f"Failed to persist refreshed URS token for {member.username}")
        return False


def fetch_edl_broker_token(kc_access_token):
    """Retrieve the user's stored EarthData Login token set from the Keycloak
    identity-provider broker endpoint. Returns the parsed JSON, or None on failure."""
    if kc_access_token.startswith(JWT_TOKEN_PREFIX):
        kc_access_token = kc_access_token[len(JWT_TOKEN_PREFIX):]

    url = f"{settings.KEYCLOAK_SERVER_URL}realms/{settings.KEYCLOAK_REALM}/broker/{EDL_BROKER_ALIAS}/token"
    try:
        resp = requests.get(
            url,
            headers={'Authorization': f'Bearer {kc_access_token}'},
            timeout=settings.REQUESTS_TIMEOUT_SECONDS,
        )
        # 401: token invalid or an id token was passed instead of an access token.
        # 403: user lacks the broker client's read-token role.
        if resp.status_code != 200:
            current_app.logger.warning(
                f"Keycloak broker EDL token request returned {resp.status_code}: {resp.text[:200]}")
            return None
        return resp.json()
    except Exception as e:
        current_app.logger.warning(f"Failed to retrieve EDL token from Keycloak broker: {e}")
        return None


def get_cas_attribute_value(attributes, attribute_key):

    if attributes and "cas:" + attribute_key in attributes:
        return attributes["cas:" + attribute_key]
    else:
        return ''


def decrypt_proxy_ticket(ticket):
    if ticket.startswith(PROXY_TICKET_PREFIX) or ticket.startswith(JWT_TOKEN_PREFIX):
        return ticket
    else:
        try:
            key = RSA.import_key(settings.CAS_PROXY_DECRYPTION_TOKEN)
            dsize = SHA.digest_size
            sentinel = Random.new().read(15 + dsize)
            decryptor = PKCS1_v1_5.new(key)
            decrypted = decryptor.decrypt(ast.literal_eval(str(b64decode(ticket))), sentinel)

            return decrypted.decode("utf-8")
        except:
            current_app.logger.debug(INVALID_PGT_MESSAGE)
            return ''