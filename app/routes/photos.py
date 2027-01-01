from typing import Annotated
from uuid import uuid4

from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, HTTPException, Path, Query, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.core.rate_limit import DELETE, PHOTO, UPLOAD, charge
from app.core.templating import templates
from app.db.database import get_db
from app.db.models import Event, Photo, PhotoCleanup, PhotoFace, User
from app.dependencies import (
    event_access,
    get_current_user,
    get_owned_event,
    get_event_or_404,
    get_face_analyzer,
    get_session_factory,
    get_storage,
    get_vector_store,
)
from app.rate_limits import by_user
from app.schemas.event import EventDetailResponse
from app.services.face_pipeline import index_photos
from app.services.face_recognition import FaceAnalyzer
from app.services.photo_cleanup import finish_cleanup
from app.services.r2 import R2Storage
from app.services.previews import preview_key
from app.services.storage import LocalStorage, StorageError
from app.services.uploads import InvalidUpload, clean_filename, validate_image
from app.services.vector_store import VectorStore

router = APIRouter()


def _render_upload_page(
    request: Request,
    event: Event,
    *,
    success: str | None = None,
    errors: list[str] | None = None,
    status_code: int = 200,
    max_mb: int,
    direct: bool = False,
):
    return templates.TemplateResponse(
        request,
        "upload.html",
        {
            "event": EventDetailResponse.model_validate(event),
            "success": success,
            "is_owner": event.user_id == request.state.user.id,
            "max_mb": max_mb,
            "direct": direct,
            "errors": errors or [],
        },
        status_code=status_code,
    )


@router.get("/upload/{event_id}", response_class=HTMLResponse, name="upload_photo")
def upload_page(
    request: Request,
    event: Event = Depends(get_event_or_404),
    settings: Settings = Depends(get_settings),
    created: Annotated[int, Query(ge=0, le=1)] = 0,
    uploaded: Annotated[int, Query(ge=0, le=1000)] = 0,
    deleted: Annotated[int, Query(ge=0, le=500)] = 0,
    pending_cleanup: bool = False,
    skipped: Annotated[int, Query(ge=0, le=1000)] = 0,
):
    # Messages arrive as numeric query parameters after a redirect.
    success = None
    if deleted:
        success = f"{deleted} photo{'s' if deleted != 1 else ''} deleted."
        if pending_cleanup:
            success += " Some files or face data still need cleanup. Contact the administrator."
    elif uploaded:
        success = f"{uploaded} photo{'s' if uploaded != 1 else ''} added. Face scanning is in progress."
    elif created:
        success = "Event created. You can upload photos now."
    errors = (
        [f"{skipped} file(s) were skipped (wrong type, empty or too large)."]
        if skipped
        else []
    )
    return _render_upload_page(request, event, success=success, errors=errors,
                               max_mb=settings.max_upload_size_mb, direct=settings.storage_backend == "r2")


@router.post("/upload/{event_id}", name="upload_photo_submit")
def upload_photos(
    request: Request,
    background_tasks: BackgroundTasks,
    # `| str`: with no file chosen, browsers send an empty text part instead of a file.
    photos: Annotated[list[UploadFile | str] | None, File()] = None,
    event: Event = Depends(get_event_or_404),
    db: Session = Depends(get_db),
    storage: LocalStorage = Depends(get_storage),
    settings: Settings = Depends(get_settings),
    session_factory=Depends(get_session_factory),
    analyzer: FaceAnalyzer = Depends(get_face_analyzer),
    store: VectorStore = Depends(get_vector_store),
):
    if isinstance(storage, R2Storage):
        raise HTTPException(409, "Refresh the gallery to upload directly.")
    # In local mode one multipart request may contain many photos.
    count = sum(1 for f in photos or [] if not isinstance(f, str) and f.filename)
    if request.state.limiter is not None and count > UPLOAD.capacity:
        raise HTTPException(413, f"Upload at most {UPLOAD.capacity} photos per batch.")
    charge(request, UPLOAD, "user", request.state.user.id, max(count, 1))
    saved_keys: list[str] = []
    new_photos: list[Photo] = []
    errors: list[str] = []

    try:
        for upload in photos or []:
            if isinstance(upload, str) or not upload.filename:
                continue  # nothing was chosen

            try:
                image = validate_image(upload, settings.max_upload_size_bytes)
            except InvalidUpload as exc:
                errors.append(str(exc))
                continue

            storage_key = f"events/{event.id}/photos/{uuid4()}{image.extension}"
            storage.save(storage_key, upload.file)
            saved_keys.append(storage_key)

            photo = Photo(
                event_id=event.id,
                uploaded_by_id=request.state.user.id,
                original_filename=clean_filename(upload.filename),
                storage_key=storage_key,
                content_type=image.content_type,
                file_size=image.size,
            )
            db.add(photo)
            new_photos.append(photo)

        if saved_keys:
            db.commit()
    except Exception:
        # Keep files and database consistent: no row => no orphan file.
        db.rollback()
        for key in saved_keys:
            storage.delete(key)
        raise

    if saved_keys:
        # The upload is complete and saved. Face scanning runs AFTER the response is
        # sent, so the user never waits for it (and an ML failure can't break uploads).
        background_tasks.add_task(
            index_photos,
            [photo.id for photo in new_photos],
            session_factory,
            storage,
            analyzer,
            store,
        )
        url = request.url_for("upload_photo", event_id=event.id).include_query_params(
            uploaded=len(saved_keys), skipped=len(errors)
        )
        return RedirectResponse(url=url, status_code=303)

    return _render_upload_page(
        request,
        event,
        errors=errors or ["Choose at least one photo to upload."],
        status_code=400,
        max_mb=settings.max_upload_size_mb,
    )


@router.get("/photos/{photo_id}", dependencies=[by_user(PHOTO)])
def event_photo(
    photo_id: Annotated[int, Path(gt=0, le=2_147_483_647)],
    download: bool = False,
    preview: bool = False,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    storage: LocalStorage = Depends(get_storage),
):
    photo = db.scalar(select(Photo).join(Event).where(Photo.id == photo_id, event_access(user.id)))
    if photo is None:
        raise HTTPException(404, "Photo not found.")
    thumbnail = preview and not download and photo.preview_size is not None
    key = preview_key(photo.storage_key) if thumbnail else photo.storage_key
    if key.startswith("r2://"):
        if not isinstance(storage, R2Storage):
            raise HTTPException(503, "Photo storage unavailable.")
        try:
            signed = storage.link(key, photo.original_filename if download else None)
        except StorageError:
            raise HTTPException(503, "Photo storage unavailable.") from None
        return RedirectResponse(signed, status_code=307, headers={"Referrer-Policy": "no-referrer"})
    path = storage.full_path(key)
    if not path.is_file():
        raise HTTPException(404, "Photo not found.")
    return FileResponse(path, media_type="image/webp" if thumbnail else photo.content_type,
                        filename=photo.original_filename if download else None)


@router.post("/events/{event_id}/photos/delete", dependencies=[by_user(DELETE)])
def delete_photos(
    request: Request,
    photo_ids: Annotated[list[int], Form()],
    event: Event = Depends(get_owned_event),
    db: Session = Depends(get_db),
    storage: LocalStorage = Depends(get_storage),
    store: VectorStore = Depends(get_vector_store),
):
    ids = set(photo_ids)
    if not 1 <= len(ids) <= 500 or any(i < 1 or i > 2_147_483_647 for i in ids):
        raise HTTPException(400, "Select between 1 and 500 photos.")
    # Lock in a stable order, including against the face indexer. Reject mixed
    # selections before touching any file, vector or database row.
    keys = db.scalars(select(Photo.storage_key).where(
        Photo.event_id == event.id, Photo.id.in_(ids)
    ).order_by(Photo.id).with_for_update()).all()
    if len(keys) != len(ids):
        raise HTTPException(404, "Some selected photos are no longer in this event.")
    faces = db.scalars(select(PhotoFace.face_id).where(PhotoFace.photo_id.in_(ids)))
    cleanup_keys = list(keys)
    # While migrating, the old verified copy may still be on the laptop.
    if isinstance(storage, R2Storage):
        prefix = storage.prefix + "grabpic/legacy/"
        cleanup_keys.extend(k[len(prefix):] for k in keys if k.startswith(prefix))
    elif any(k.startswith("r2://") for k in keys):
        raise HTTPException(503, "Configure R2 before deleting remote photos.")
    cleanup_keys.extend([preview_key(key) for key in cleanup_keys])
    batch = PhotoCleanup(storage_keys=cleanup_keys, face_ids=[str(face) for face in faces])
    db.add(batch)
    db.execute(delete(Photo).where(Photo.event_id == event.id, Photo.id.in_(ids)))
    db.commit()
    complete = finish_cleanup(db, batch, storage, store)
    url = request.url_for("upload_photo", event_id=event.id).include_query_params(
        deleted=len(ids), pending_cleanup=int(not complete)
    )
    return RedirectResponse(url, status_code=303)
