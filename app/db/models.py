import uuid
from datetime import datetime

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    JSON,
    MetaData,
    String,
    Uuid,
    func,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

# Explicit constraint names make Alembic migrations deterministic and
# make it possible to drop/alter constraints by name later.
NAMING_CONVENTION = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


# Values for Photo.face_status
FACE_PENDING = "pending"  # uploaded, faces not scanned yet
FACE_DONE = "done"        # scanned (0 faces is still "done")
FACE_FAILED = "failed"    # scanning failed, can be retried


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)


class TimestampMixin:
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    # onupdate is applied by SQLAlchemy on ORM UPDATEs (not by the database).
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class User(TimestampMixin, Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True)
    # unique=True creates a unique index, so no separate index is needed.
    email: Mapped[str] = mapped_column(String(320), unique=True)

    # A null hash keeps the original event owner on record without allowing sign-in.
    password_hash: Mapped[str | None] = mapped_column(String(255))

    reset_token_hash: Mapped[str | None] = mapped_column(String(64), unique=True)
    reset_requested_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    events: Mapped[list["Event"]] = relationship(
        back_populates="user",
        cascade="all, delete-orphan",
        passive_deletes=True,  # let PostgreSQL's ON DELETE CASCADE do the work
    )


class Event(TimestampMixin, Base):
    __tablename__ = "events"
    __table_args__ = (
        CheckConstraint("length(trim(name)) > 0", name="name_not_blank"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    # Indexed because "all events of this user" is the main query.
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str] = mapped_column(String(100))

    user: Mapped["User"] = relationship(back_populates="events")
    photos: Mapped[list["Photo"]] = relationship(
        back_populates="event",
        cascade="all, delete-orphan",
        passive_deletes=True,
        order_by="Photo.id",
    )


class Photo(TimestampMixin, Base):
    __tablename__ = "photos"
    __table_args__ = (
        CheckConstraint("file_size > 0", name="file_size_positive"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    # Indexed because the gallery loads "all photos of this event".
    event_id: Mapped[int] = mapped_column(
        ForeignKey("events.id", ondelete="CASCADE"), index=True
    )
    uploaded_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    original_filename: Mapped[str] = mapped_column(String(255))
    # Location of the bytes in whatever storage backend is used
    # Relative local key or stable private r2://bucket/key. Never an expiring URL.
    storage_key: Mapped[str] = mapped_column(String(512), unique=True)
    content_type: Mapped[str] = mapped_column(String(100))
    file_size: Mapped[int] = mapped_column(BigInteger)
    preview_size: Mapped[int | None] = mapped_column(BigInteger)
    # Where this photo is in the face-scanning pipeline (see FACE_* constants).
    face_status: Mapped[str] = mapped_column(
        String(20), default=FACE_PENDING, server_default=FACE_PENDING
    )

    event: Mapped["Event"] = relationship(back_populates="photos")
    faces: Mapped[list["PhotoFace"]] = relationship(
        back_populates="photo",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )


class PhotoCleanup(Base):
    """A committed removal can be retried even if Qdrant, R2 or the disk was offline."""

    __tablename__ = "photo_cleanup"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    storage_keys: Mapped[list[str]] = mapped_column(JSON)
    face_ids: Mapped[list[str]] = mapped_column(JSON)


class PhotoFace(Base):
    """One detected face in one photo.

    The embedding itself lives in the vector database. `face_id` is the ID of
    that vector (Qdrant point ID), so the two stores are linked by a stable ID.
    """

    __tablename__ = "photo_faces"

    id: Mapped[int] = mapped_column(primary_key=True)
    photo_id: Mapped[int] = mapped_column(
        ForeignKey("photos.id", ondelete="CASCADE"), index=True
    )
    face_id: Mapped[uuid.UUID] = mapped_column(Uuid, unique=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    photo: Mapped["Photo"] = relationship(back_populates="faces")


class LoginSession(Base):
    __tablename__ = "login_sessions"

    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)


class EventMember(Base):
    __tablename__ = "event_members"

    event_id: Mapped[int] = mapped_column(ForeignKey("events.id", ondelete="CASCADE"), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)


class EventInvite(Base):
    __tablename__ = "event_invites"

    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    event_id: Mapped[int] = mapped_column(ForeignKey("events.id", ondelete="CASCADE"))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)


class PendingUpload(Base):
    """A one-time direct upload, scoped to the authenticated member and event."""

    __tablename__ = "pending_uploads"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    event_id: Mapped[int] = mapped_column(ForeignKey("events.id", ondelete="CASCADE"))
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    bucket: Mapped[str] = mapped_column(String(63))
    original_filename: Mapped[str] = mapped_column(String(255))
    content_type: Mapped[str] = mapped_column(String(100))
    file_size: Mapped[int] = mapped_column(BigInteger)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
