from datetime import datetime

import pytest
from freezegun import freeze_time
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from api.models.build import Build
from api.models.member import Member


@pytest.fixture
def session():
    engine = create_engine("sqlite://")
    Member.__table__.create(engine)
    Build.__table__.create(engine)
    with Session(engine) as session:
        session.add(Member(id=1, username="builder"))
        session.commit()
        yield session


def test_created_tracks_each_insert(session):
    with freeze_time("2024-01-01") as clock:
        first = Build(build_id="first", requester=1)
        second = Build(build_id="second", requester=1)
        session.add(first)
        session.commit()
        clock.move_to("2024-01-02")
        session.add(second)
        session.commit()

    assert first.created == datetime(2024, 1, 1)
    assert second.created == datetime(2024, 1, 2)


@pytest.mark.parametrize("field", ["deployment_link", "deployment_error"])
def test_updated_tracks_deployment_write(session, field):
    created = datetime(2023, 1, 1)
    updated = datetime(2023, 1, 2)
    build = Build(build_id="build", requester=1, created=created, updated=updated)
    session.add(build)
    session.commit()
    assert build.updated == updated

    with freeze_time("2024-01-03"):
        setattr(build, field, "result")
        session.commit()
    assert build.updated == datetime(2024, 1, 3)
    assert build.created == created

    build.status = "complete"
    build.updated = datetime(2024, 1, 4)
    session.commit()
    assert build.updated == datetime(2024, 1, 4)
