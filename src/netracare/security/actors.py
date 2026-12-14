"""Turn a verified user id into the `CurrentUser` services act as (shared by the API and MCP)."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from netracare.db.models import Patient, StaffUser, User
from netracare.domain.actor import CurrentUser


def load_current_user(db: Session, user_id: str) -> CurrentUser | None:
    """The DB is the source of truth for activity and role (a token outlives a role change):
    None for an unknown or deactivated user."""
    user = db.get(User, user_id)
    if user is None or not user.is_active:
        return None
    staff = db.scalar(select(StaffUser).where(StaffUser.user_id == user.id))
    if staff is not None:
        display = staff.display_name
    else:
        own = db.scalar(select(Patient.full_name).where(Patient.user_id == user.id))
        display = own or user.email
    return CurrentUser(
        id=user.id,
        role=user.role,
        email=user.email,
        display_name=display,
        doctor_id=staff.doctor_id if staff else None,
    )
