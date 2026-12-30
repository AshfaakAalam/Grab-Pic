"""Member-only direct uploads. Untrusted bytes never get a public URL."""
from datetime import timedelta
from pathlib import PurePosixPath
from uuid import UUID, uuid4

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.core.rate_limit import COMPLETE, UPLOAD
from app.db.database import get_db
from app.db.models import Event, PendingUpload, Photo, PhotoCleanup, User
from app.dependencies import (
    event_access, get_current_user, get_face_analyzer, get_session_factory,
    get_storage, get_vector_store,
)
from app.rate_limits import by_user
from app.services.face_pipeline import index_photos
from app.services.photo_cleanup import finish_cleanup
from app.services.r2 import PUT_TTL, R2Storage, incoming
from app.services.storage import StorageError
from app.services.uploads import ALLOWED_EXTENSIONS, CONTENT_TYPE_EXTENSIONS, InvalidUpload, clean_filename

router = APIRouter(prefix="/events/{event_id}/uploads")


class UploadRequest(BaseModel):
    filename: str = Field(min_length=1, max_length=1024)
    content_type: str = Field(max_length=100)
    size: int = Field(gt=0, strict=True)


def allowed_event(event_id: int, user: User = Depends(get_current_user),
                  db: Session = Depends(get_db), storage=Depends(get_storage)) -> int:
    if (not isinstance(storage, R2Storage) or not 0 < event_id <= 2_147_483_647
            or db.scalar(select(Event.id).where(Event.id == event_id, event_access(user.id))) is None):
        raise HTTPException(404, "Event not found.")
    return event_id


@router.post("", dependencies=[by_user(UPLOAD)])
def begin(data: UploadRequest, event: int = Depends(allowed_event),
          user: User = Depends(get_current_user), db: Session = Depends(get_db),
          settings: Settings = Depends(get_settings), storage: R2Storage = Depends(get_storage)):
    name = clean_filename(data.filename)
    if (data.size > settings.max_upload_size_bytes or data.content_type not in CONTENT_TYPE_EXTENSIONS
            or PurePosixPath(name).suffix.lower() not in ALLOWED_EXTENSIONS):
        raise HTTPException(400, "Unsupported file type or size.")
    # Serialize reservations in this database. This is an app guardrail,
    # not an account-wide limit on Cloudflare storage or API requests.
    db.execute(select(func.pg_advisory_xact_lock(732054203)))
    # Use a single snapshot while an in-flight completion converts a
    # reservation into a Photo row.
    used = select(func.coalesce(func.sum(Photo.file_size), 0)).scalar_subquery()
    reserved = select(func.coalesce(func.sum(PendingUpload.file_size), 0)).where(
        PendingUpload.expires_at > func.now()).scalar_subquery()
    if db.scalar(select(used + reserved)) + data.size > settings.r2_budget_bytes:
        raise HTTPException(409, "This album server has reached its storage budget.")
    ticket = PendingUpload(id=uuid4(), user_id=user.id, event_id=event, bucket=storage.bucket,
                           original_filename=name, content_type=data.content_type, file_size=data.size,
                           expires_at=func.now() + timedelta(seconds=PUT_TTL + 300))
    try:
        url = storage.presign_upload(ticket)
    except StorageError:
        raise HTTPException(503, "Upload service unavailable.") from None
    db.add(ticket)
    db.commit()
    return {"id": ticket.id, "url": url}


@router.post("/{ticket_id}/complete", status_code=201, dependencies=[by_user(COMPLETE)])
def complete(ticket_id: UUID, tasks: BackgroundTasks, event: int = Depends(allowed_event),
             user: User = Depends(get_current_user), db: Session = Depends(get_db),
             storage: R2Storage = Depends(get_storage), sessions=Depends(get_session_factory),
             analyzer=Depends(get_face_analyzer), store=Depends(get_vector_store)):
    ticket = db.scalar(select(PendingUpload).where(
        PendingUpload.id == ticket_id, PendingUpload.event_id == event,
        PendingUpload.user_id == user.id, PendingUpload.bucket == storage.bucket,
        PendingUpload.expires_at > func.now(),
    ).with_for_update())
    if ticket is None:
        raise HTTPException(404, "Upload expired, completed or unavailable.")
    try:
        key = storage.promote(ticket)
    except (InvalidUpload, FileNotFoundError):
        raise HTTPException(400, "Missing upload or invalid image.") from None
    except StorageError:
        raise HTTPException(503, "Could not verify this upload.") from None
    photo = Photo(event_id=event, uploaded_by_id=user.id, storage_key=key,
                  original_filename=ticket.original_filename, content_type=ticket.content_type,
                  file_size=ticket.file_size)
    cleanup = PhotoCleanup(storage_keys=[storage.prefix + incoming(ticket)], face_ids=[])
    # The row lock and single commit make completion one-shot. If the commit fails
    # the pending row survives and its deterministic copy can be cleaned up later.
    db.add_all([photo, cleanup])
    db.delete(ticket)
    db.commit()
    finish_cleanup(db, cleanup, storage, store)
    tasks.add_task(index_photos, [photo.id], sessions, storage, analyzer, store)
    return {"photo_id": photo.id}
