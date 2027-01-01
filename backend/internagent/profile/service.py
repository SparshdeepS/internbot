from __future__ import annotations

from sqlalchemy.orm import Session

from internagent.db.models import Profile
from internagent.profile.schema import ProfileData


def load_profile(session: Session) -> ProfileData:
    row = session.get(Profile, 1)
    return ProfileData.model_validate(row.data) if row else ProfileData()


def save_profile(session: Session, data: ProfileData) -> None:
    row = session.get(Profile, 1)
    payload = data.model_dump(mode="json")
    if row:
        row.data = payload
    else:
        session.add(Profile(id=1, data=payload))
    session.flush()
