import json
import logging
import re
from collections import namedtuple
from datetime import datetime

import boto3
import sqlalchemy
from botocore.exceptions import BotoCoreError, ClientError
from sqlalchemy.exc import SQLAlchemyError
from flask import current_app as app
from api import settings
from api.maap_database import db
from api.models.organization import Organization
from api.models.organization_s3_access import OrganizationS3Access
from api.schemas.organization_s3_access_schema import OrganizationS3AccessSchema

log = logging.getLogger(__name__)


# General-purpose S3 bucket naming rules (3-63 chars, lowercase letters, digits, dots, hyphens).
_BUCKET_NAME_RE = re.compile(r'^[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]$')
_IP_ADDRESS_RE = re.compile(r'^\d{1,3}(\.\d{1,3}){3}$')


def _is_valid_bucket_name(bucket_name):
    """Apply the S3 naming rules HeadBucket would otherwise reject with 400 InvalidBucketName."""
    return (
        isinstance(bucket_name, str)
        and _BUCKET_NAME_RE.match(bucket_name) is not None
        and '..' not in bucket_name
        and _IP_ADDRESS_RE.match(bucket_name) is None
    )


class InvalidBucketError(ValueError):
    """The bucket name is malformed or the bucket does not exist."""


class BucketCheckUnavailableError(RuntimeError):
    """Existence could not be determined (e.g. network or credential failure)."""


def check_bucket_exists(bucket_name):
    """
    Verify that an S3 bucket exists. Access to the bucket is NOT required.

    HeadBucket distinguishes by status code: 404 means the bucket does not exist, while 403
    (exists, no permission, e.g. cross-account) and 301/400 (exists in another region) mean it does.

    :raises InvalidBucketError: malformed name, or the bucket does not exist
    :raises BucketCheckUnavailableError: existence could not be determined
    """
    if not _is_valid_bucket_name(bucket_name):
        raise InvalidBucketError(f"'{bucket_name}' is not a valid S3 bucket name.")

    try:
        # ExpectedBucketOwner is deliberately omitted: admins register buckets owned by
        # other AWS accounts, so there is no owner to assert and a 403 is treated as "exists".
        boto3.client('s3', region_name=settings.AWS_REGION).head_bucket(Bucket=bucket_name)  # NOSONAR python:S7608
    except ClientError as e:
        status_code = e.response.get('ResponseMetadata', {}).get('HTTPStatusCode')
        error_code = e.response.get('Error', {}).get('Code')
        if status_code == 404:
            raise InvalidBucketError(f"S3 bucket '{bucket_name}' does not exist.") from e
        if status_code == 400 and error_code == 'InvalidBucketName':
            raise InvalidBucketError(f"'{bucket_name}' is not a valid S3 bucket name.") from e
        if status_code in (301, 400, 403):
            return
        log.exception("Unexpected error checking S3 bucket %s", bucket_name)
        raise BucketCheckUnavailableError(f"Unable to verify S3 bucket '{bucket_name}'.") from e
    except BotoCoreError as e:
        log.exception("Unable to reach S3 to check bucket %s", bucket_name)
        raise BucketCheckUnavailableError(f"Unable to verify S3 bucket '{bucket_name}'.") from e


def get_all_s3_access():
    try:
        result = []

        entries = db.session.query(
            OrganizationS3Access.id,
            OrganizationS3Access.org_id,
            OrganizationS3Access.bucket_name,
            OrganizationS3Access.bucket_prefix,
            OrganizationS3Access.readonly,
            OrganizationS3Access.creation_date,
            Organization.name.label('org_name')
        ).join(
            Organization, Organization.id == OrganizationS3Access.org_id
        ).order_by(Organization.name, OrganizationS3Access.bucket_name).all()

        for e in entries:
            result.append({
                'id': e.id,
                'org_id': e.org_id,
                'org_name': e.org_name,
                'bucket_name': e.bucket_name,
                'bucket_prefix': e.bucket_prefix,
                'readonly': e.readonly,
                'creation_date': e.creation_date.strftime('%m/%d/%Y') if e.creation_date else None,
            })

        return result
    except SQLAlchemyError as ex:
        raise ex


def get_user_s3_access(user_id):
    """
    Return the S3 access entries granted to a user through org membership.

    Membership in an organization also grants the S3 access of every
    descendant organization, so members of a root-level org inherit the
    bucket access of all sub-orgs beneath it.
    """
    try:
        query = """with recursive user_orgs as (
                        select o.id
                        from organization o
                        inner join organization_membership m on m.org_id = o.id
                        where m.member_id = :member_id
                        union
                        select child.id
                        from organization child
                        inner join user_orgs parent on child.parent_org_id = parent.id
                    )
                    select osa.bucket_name, osa.bucket_prefix,
                           bool_and(osa.readonly) as readonly
                    from organization_s3_access osa
                    inner join user_orgs uo on osa.org_id = uo.id
                    group by osa.bucket_name, osa.bucket_prefix
                    order by osa.bucket_name, osa.bucket_prefix"""
        rows = db.session.execute(sqlalchemy.text(query), {"member_id": user_id})

        Record = namedtuple('Record', rows.keys())
        records = [Record(*r) for r in rows.fetchall()]

        result = []
        for r in records:
            result.append({
                'bucket_name': r.bucket_name,
                'bucket_prefix': r.bucket_prefix,
                'readonly': r.readonly,
            })

        return result
    except SQLAlchemyError as ex:
        raise ex


S3_READ_WRITE_ACTIONS = [
    "s3:*"
]

S3_READ_ONLY_ACTIONS = [
    "s3:ListBucket",
    "s3:GetObject"
]


# Prefixes inside the workspace bucket that every user gets, mirroring the
# default mounts created by the che-sidecar-s3fs container:
#   {username}/            -> /my-private-bucket  (read/write)
#   shared/{username}/     -> /my-public-bucket   (read/write)
#   shared/                -> /shared-buckets     (read only)
#   dataset/triaged_job/   -> /triaged-jobs       (read only)
WORKSPACE_SHARED_ROOT_PREFIX = "shared"
WORKSPACE_TRIAGED_JOBS_PREFIX = "dataset/triaged_job"


def _workspace_paths(workspace_bucket, username):
    """Return the built-in (bucket, prefix, type, readonly) grants for a user."""
    return [
        (workspace_bucket, username, "workspace", False),
        (workspace_bucket, f"{WORKSPACE_SHARED_ROOT_PREFIX}/{username}", "shared", False),
        (workspace_bucket, WORKSPACE_SHARED_ROOT_PREFIX, "shared_root", True),
        (workspace_bucket, WORKSPACE_TRIAGED_JOBS_PREFIX, "triaged_jobs", True),
    ]


def _authorized_path(bucket, prefix, path_type, readonly):
    """One entry of the authorized S3 paths list returned to the caller."""
    return {
        "bucket": bucket,
        "prefix": prefix,
        "uri": f"s3://{bucket}/{prefix}" if prefix else f"s3://{bucket}",
        "type": path_type,
        "access": "read_only" if readonly else "read_write"
    }


def _policy_statements(rw_object_resources, ro_object_resources, list_plain_resources, list_prefixed):
    """Group the collected resources into as few IAM statements as possible."""
    # Statements deliberately omit the optional "Sid" field: each one costs
    # ~25 bytes against the 2048-char cap and buys nothing at evaluation time.
    statements = []
    if rw_object_resources:
        statements.append({
            "Effect": "Allow",
            "Action": S3_READ_WRITE_ACTIONS,
            "Resource": rw_object_resources
        })
    if ro_object_resources:
        statements.append({
            "Effect": "Allow",
            "Action": S3_READ_ONLY_ACTIONS,
            "Resource": ro_object_resources
        })
    if list_plain_resources:
        statements.append({
            "Effect": "Allow",
            "Action": ["s3:ListBucket"],
            "Resource": list_plain_resources
        })
    for bucket, prefixes in list_prefixed.items():
        statements.append({
            "Effect": "Allow",
            "Action": ["s3:ListBucket"],
            "Resource": f"arn:aws:s3:::{bucket}",
            "Condition": {
                "StringLike": {
                    "s3:prefix": prefixes
                }
            }
        })
    return statements


def build_user_s3_policy(workspace_bucket, username, user_id):
    """
    Build an IAM policy document and list of authorized S3 paths for a user.
    Includes the user's workspace paths (private folder, shared folder, the
    read-only shared root and the read-only triaged jobs folder) plus any
    custom org-level S3 access.

    The built-in workspace paths come first in the returned list, followed by
    org grants. Consumers should filter on the "type" field ("org" for org
    grants) rather than relying on position.

    Returns:
        tuple: (policy_json_string, authorized_s3_paths_list)
    """
    # STS caps the AssumeRole inline session policy at 2048 chars. Emitting two
    # statements per grant (as before) blew that limit for users with several
    # org grants, 500ing this endpoint. Instead, group resources that share an
    # action set / list condition into a single statement each. This is
    # semantically identical (a union of the same Allows) but far more compact.

    # Object ARNs, keyed by whether the grant is read-only.
    object_resources = {False: [], True: []}
    list_plain_resources = []   # ListBucket, no prefix condition
    list_prefixed = {}          # bucket -> prefix conditions

    authorized_s3_paths = []

    workspace_paths = _workspace_paths(workspace_bucket, username)
    workspace_prefixes = [prefix for _, prefix, _, _ in workspace_paths]
    for bucket, prefix, path_type, readonly in workspace_paths:
        object_resources[readonly].append(f"arn:aws:s3:::{bucket}/{prefix}/*")
        # A ListBucket condition on a parent prefix (e.g. "shared/*") already
        # covers its children (e.g. "shared/{username}/*"); skip those to keep
        # the policy under the STS size cap.
        if not any(prefix.startswith(f"{parent}/") for parent in workspace_prefixes):
            list_prefixed.setdefault(bucket, []).append(f"{prefix}/*")

        authorized_s3_paths.append(_authorized_path(bucket, prefix, path_type, readonly))

    custom_access = get_user_s3_access(user_id)
    for entry in custom_access:
        bucket = entry['bucket_name']
        prefix = entry['bucket_prefix']
        # bool(): the dict is keyed on True/False, and the stored value may be None.
        readonly = bool(entry.get('readonly', False))

        if prefix:
            object_resources[readonly].append(f"arn:aws:s3:::{bucket}/{prefix}/*")
            list_prefixed.setdefault(bucket, []).append(f"{prefix}/*")
        else:
            object_resources[readonly].append(f"arn:aws:s3:::{bucket}/*")
            list_plain_resources.append(f"arn:aws:s3:::{bucket}")

        authorized_s3_paths.append(_authorized_path(bucket, prefix, "org", readonly))

    statements = _policy_statements(
        object_resources[False], object_resources[True], list_plain_resources, list_prefixed)

    # Compact separators (no whitespace) — every byte counts against the 2048 cap.
    policy = json.dumps(
        {"Version": "2012-10-17", "Statement": statements},
        separators=(",", ":")
    )

    return policy, authorized_s3_paths


def create_s3_access(org_id, bucket_name, bucket_prefix, readonly=False):
    try:
        new_entry = OrganizationS3Access(
            org_id=org_id,
            bucket_name=bucket_name,
            bucket_prefix=bucket_prefix,
            readonly=readonly,
            creation_date=datetime.utcnow()
        )

        try:
            db.session.add(new_entry)
            db.session.commit()
        except Exception as e:
            db.session.rollback()
            app.logger.error(f"Failed to create S3 access entry for org {org_id}: {e}")
            raise

        schema = OrganizationS3AccessSchema()
        return json.loads(schema.dumps(new_entry))

    except SQLAlchemyError as ex:
        raise ex


def update_s3_access(access, org_id, bucket_name, bucket_prefix, readonly=None):
    try:
        if org_id is not None:
            access.org_id = org_id
        if bucket_name is not None:
            access.bucket_name = bucket_name
        if bucket_prefix is not None:
            access.bucket_prefix = bucket_prefix
        if readonly is not None:
            access.readonly = readonly

        try:
            db.session.commit()
        except Exception as e:
            db.session.rollback()
            app.logger.error(f"Failed to update S3 access entry {access.id}: {e}")
            raise

        schema = OrganizationS3AccessSchema()
        return json.loads(schema.dumps(access))

    except SQLAlchemyError as ex:
        raise ex


def delete_s3_access(access_id):
    try:
        try:
            db.session.query(OrganizationS3Access).filter_by(id=access_id).delete()
            db.session.commit()
        except Exception as e:
            db.session.rollback()
            app.logger.error(f"Failed to delete S3 access entry {access_id}: {e}")
            raise
    except SQLAlchemyError as ex:
        raise ex
