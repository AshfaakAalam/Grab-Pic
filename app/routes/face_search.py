from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, Request, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.core.rate_limit import SEARCH
from app.core.templating import templates
from app.db.database import get_db
from app.db.models import FACE_DONE, FACE_FAILED, FACE_PENDING, Event, Photo, PhotoFace
from app.dependencies import (
    get_event_or_404,
    get_face_analyzer,
    get_owned_event,
    get_session_factory,
    get_storage,
    get_vector_store,
)
from app.rate_limits import by_user, limit_rescan, search_slot
from app.schemas.event import EventDetailResponse
from app.schemas.photo import PhotoMatchResponse, PhotoResponse
from app.services.face_pipeline import find_matching_photos, index_photos
from app.services.face_recognition import FaceAnalyzer, FaceModelUnavailable, InvalidImage
from app.services.storage import LocalStorage
from app.services.uploads import InvalidUpload, validate_image
from app.services.vector_store import VectorStore, VectorStoreError

router = APIRouter()


def _render(
    request: Request,
    event: Event,
    settings: Settings,
    db: Session,
    store: VectorStore,
    *,
    results: list[PhotoMatchResponse] | None = None,
    weaker: list[PhotoMatchResponse] | None = None,
    errors: list[str] | None = None,
    status_code: int = 200,
):
    owner = event.user_id == request.state.user.id
    pending = sum(p.face_status == FACE_PENDING for p in event.photos)
    failed = sum(p.face_status == FACE_FAILED for p in event.photos)
    counts = {}
    warning = None
    if owner and event.photos:
        counts = dict(db.execute(
            select(PhotoFace.photo_id, func.count()).join(Photo)
            .where(Photo.event_id == event.id).group_by(PhotoFace.photo_id)
        ).all())
        if not pending and counts and not errors:
            try:
                if store.count_faces(event.id) != sum(counts.values()):
                    warning = "The face index and album counts differ. Rescan all photos to rebuild the index."
            except VectorStoreError:
                warning = "The face index is unavailable. Check Qdrant before rescanning."
    return templates.TemplateResponse(
        request,
        "find_me.html",
        {
            "event": EventDetailResponse.model_validate(event),
            "is_owner": owner,
            "max_mb": settings.max_upload_size_mb,
            "pending": pending,
            "failed": failed,
            "face_counts": counts,
            "no_faces": sum(p.face_status == FACE_DONE and p.id not in counts for p in event.photos),
            "index_warning": warning,
            "results": results,  # None = nothing searched yet
            "show_scores": settings.show_match_scores,
            "weaker": weaker,
            "errors": errors or [],
        },
        status_code=status_code,
    )


@router.get("/events/{event_id}/find-me", response_class=HTMLResponse, name="find_me")
def find_me_page(
    request: Request,
    event: Event = Depends(get_event_or_404),
    settings: Settings = Depends(get_settings),
    db: Session = Depends(get_db),
    store: VectorStore = Depends(get_vector_store),
):
    return _render(request, event, settings, db, store)


@router.post("/events/{event_id}/find-me", name="find_me_submit",
             dependencies=[by_user(SEARCH), Depends(search_slot)])
def find_me(
    request: Request,
    reference: Annotated[UploadFile | str | None, File()] = None,
    event: Event = Depends(get_event_or_404),
    db: Session = Depends(get_db),
    analyzer: FaceAnalyzer = Depends(get_face_analyzer),
    store: VectorStore = Depends(get_vector_store),
    settings: Settings = Depends(get_settings),
):
    def fail(message: str, status_code: int = 400):
        return _render(request, event, settings, db, store, errors=[message], status_code=status_code)

    # 1. Validate the reference image (same checks as normal uploads).
    #    It is processed in memory only: never saved, never stored.
    if isinstance(reference, str) or reference is None or not reference.filename:
        return fail("Choose a photo that contains your face.")
    try:
        validate_image(reference, settings.max_upload_size_bytes)
    except InvalidUpload as exc:
        return fail(str(exc))

    # 2. Detect faces in the reference image.
    try:
        faces = analyzer.analyze(reference.file.read())
    except InvalidImage:
        return fail("This image could not be read. Please try another photo.")
    except FaceModelUnavailable:
        return fail("Face search is temporarily unavailable. Please try again later.", 503)

    if not faces:
        return fail("No face detected. Please upload a clearer photo.")
    if len(faces) > 1:
        return fail("Please upload a photo containing only your face.")

    # 3. Search this event's faces only, then load the photos from PostgreSQL.
    try:
        # Keep the normal cutoff. Show a narrow band below it separately for
        # manual review, without treating a similarity score as a probability.
        review_floor = min(settings.face_match_threshold, settings.face_review_threshold)
        matches = find_matching_photos(
            db, event, faces[0].embedding, store, settings, threshold=review_floor
        )
    except VectorStoreError:
        return fail("Face search is temporarily unavailable. Please try again later.", 503)

    candidates = [
        PhotoMatchResponse(photo=PhotoResponse.model_validate(photo), score=score)
        for photo, score in matches
    ]
    results = [m for m in candidates if m.score >= settings.face_match_threshold]
    weaker = [m for m in candidates if m.score < settings.face_match_threshold]
    return _render(request, event, settings, db, store, results=results, weaker=weaker)


@router.post("/events/{event_id}/reindex-faces", name="reindex_faces",
             dependencies=[Depends(limit_rescan)])
def reindex_faces(
    request: Request,
    background_tasks: BackgroundTasks,
    event: Event = Depends(get_owned_event),
    scope: Annotated[str, Form(pattern="^(unfinished|all)$")] = "unfinished",
    db: Session = Depends(get_db),
    session_factory=Depends(get_session_factory),
    storage: LocalStorage = Depends(get_storage),
    analyzer: FaceAnalyzer = Depends(get_face_analyzer),
    store: VectorStore = Depends(get_vector_store),
):
    """Owners can also revisit completed scans, including photos with zero faces."""
    query = update(Photo).where(Photo.event_id == event.id)
    if scope == "unfinished":
        query = query.where(Photo.face_status != FACE_DONE)
    # Persist the queue so interrupted rescans are recoverable with Retry.
    ids = list(db.scalars(query.values(face_status=FACE_PENDING).returning(Photo.id)))
    db.commit()
    if ids:
        background_tasks.add_task(index_photos, ids, session_factory, storage, analyzer, store)
    return RedirectResponse(request.url_for("find_me", event_id=event.id), status_code=303)
