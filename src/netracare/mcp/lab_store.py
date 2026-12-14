"""The mock partner lab's own database: a separate SQLite file and separate metadata. It never
imports or reads the clinic's tables, as a real partner system wouldn't."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from sqlalchemy import JSON, DateTime, Engine, Integer, String, Text, create_engine, select
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, sessionmaker

from netracare.labs.demo import DEMO_LAB_ORDERS
from netracare.seed.ids import seed_id

LAB_STATUSES = (
    "ordered",
    "sample_scheduled",
    "sample_collected",
    "processing",
    "report_ready",
    "cancelled",
)


class LabBase(DeclarativeBase):
    pass


class LabOrderRow(LabBase):
    __tablename__ = "partner_lab_orders"

    order_ref: Mapped[str] = mapped_column(String(32), primary_key=True)
    clinic_patient_ref: Mapped[str] = mapped_column(String(64), nullable=False)  # opaque id
    test_code: Mapped[str] = mapped_column(String(16), nullable=False)
    test_name: Mapped[str] = mapped_column(String(128), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    ordered_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    pickup_window_start: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    ready_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    notes: Mapped[str] = mapped_column(Text, default="", nullable=False)
    values: Mapped[dict[str, str]] = mapped_column(JSON, default=dict, nullable=False)


class LabEventRow(LabBase):
    __tablename__ = "partner_lab_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    order_ref: Mapped[str] = mapped_column(String(32), nullable=False)
    kind: Mapped[str] = mapped_column(String(32), nullable=False)  # status_changed | report_ready
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


def lab_engine(path: str) -> Engine:
    url = "sqlite://" if path == ":memory:" else f"sqlite:///{path}"
    if path != ":memory:":
        from pathlib import Path

        Path(path).parent.mkdir(parents=True, exist_ok=True)
    engine = create_engine(url, connect_args={"check_same_thread": False}, future=True)
    if path == ":memory:":  # one shared connection, or each session would see an empty DB
        from sqlalchemy.pool import StaticPool

        engine = create_engine(
            url, connect_args={"check_same_thread": False}, poolclass=StaticPool, future=True
        )
    LabBase.metadata.create_all(engine)
    return engine


def lab_sessions(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(bind=engine, expire_on_commit=False, future=True)


def utc(dt: datetime) -> datetime:
    """SQLite drops tzinfo: values written as UTC come back naive."""
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def seed_lab(factory: sessionmaker[Session], now: datetime) -> int:
    """Insert the demo orders (idempotent). Report-ready orders get their event."""
    added = 0
    with factory() as s:
        for o in DEMO_LAB_ORDERS:
            if s.get(LabOrderRow, o.order_ref) is not None:
                continue
            ordered = now - timedelta(days=o.ordered_days_ago)
            ready = now - timedelta(hours=2) if o.lab_status == "report_ready" else None
            s.add(
                LabOrderRow(
                    order_ref=o.order_ref,
                    clinic_patient_ref=seed_id("patient", o.patient_key),
                    test_code=o.test_code,
                    test_name=o.test_name,
                    status=o.lab_status,
                    ordered_at=ordered,
                    ready_at=ready,
                    notes=o.lab_notes,
                    values=dict(o.values),
                )
            )
            if ready is not None:
                s.add(
                    LabEventRow(
                        order_ref=o.order_ref, kind="report_ready", status="report_ready", at=ready
                    )
                )
            added += 1
        s.commit()
    return added


def set_status(factory: sessionmaker[Session], order_ref: str, status: str, now: datetime) -> None:
    """Advance an order (demo CLI / tests): records the event the clinic will sync."""
    if status not in LAB_STATUSES:
        raise ValueError(f"unknown status {status!r}")
    with factory() as s:
        row = s.get(LabOrderRow, order_ref)
        if row is None:
            raise ValueError(f"no order {order_ref}")
        row.status = status
        kind = "report_ready" if status == "report_ready" else "status_changed"
        if status == "report_ready":
            row.ready_at = now
        s.add(LabEventRow(order_ref=order_ref, kind=kind, status=status, at=now))
        s.commit()


def events_since(factory: sessionmaker[Session], after_id: int, limit: int) -> list[LabEventRow]:
    with factory() as s:
        return list(
            s.scalars(
                select(LabEventRow)
                .where(LabEventRow.id > after_id)
                .order_by(LabEventRow.id)
                .limit(limit)
            )
        )
