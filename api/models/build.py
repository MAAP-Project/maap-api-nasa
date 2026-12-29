
from api.models import Base
from api.maap_database import db
import datetime


def _utc_now():
    return datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)


class Build(Base):
    """
    Model for tracking build requests and their status.
    Follows the same pattern as the Deployment model.
    """
    
    __tablename__ = 'build'
    
    build_id = db.Column(db.String(), primary_key=True)
    created = db.Column(db.DateTime, nullable=False, default=_utc_now)
    status = db.Column(db.String(), nullable=False, default='accepted')
    pipeline_id = db.Column(db.Integer, nullable=True)
    requester = db.Column(db.Integer, db.ForeignKey('member.id'), nullable=False)
    updated = db.Column(db.DateTime, nullable=True, onupdate=_utc_now)
    pipeline_url = db.Column(db.String(), nullable=True)
    repository_url = db.Column(db.String(), nullable=True)
    branch_ref = db.Column(db.String(), nullable=True, default='main')
    deployment_link = db.Column(db.String(), nullable=True)
    deployment_error = db.Column(db.Text(), nullable=True)
