"""Glue between PostgreSQL, the storage, the face model and the vector store.

PostgreSQL is the source of truth. Qdrant is a search index that can always
be rebuilt from the stored photos.
"""
import logging
import threading
from collections.abc import Callable
from uuid import UUID, uuid4

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.db.models import FACE_DONE, FACE_FAILED, Event, Photo, PhotoCleanup, PhotoFace
from app.services.face_recognition import DetectedFace, FaceAnalyzer
from app.services.photo_cleanup import finish_cleanup
from app.services.previews import save_preview
from app.services.storage import LocalStorage
from app.services.vector_store import VectorStore

logger = logging.getLogger(__name__)

# Only one indexing job at a time in this process (one GPU, and it avoids two jobs
# processing the same photo twice).
_index_lock = threading.Lock()


def index_photos(
    photo_ids: list[int],
    session_factory: Callable[[], Session],
    storage: LocalStorage,
    analyzer: FaceAnalyzer,
    store: VectorStore,
) -> None:
    """Background job: detect faces in each photo and store their embeddings.

    Never raises: a failure marks that photo as 'failed' so it can be retried.
    """
    with _index_lock:
        for photo_id in photo_ids:
            try:
                with session_factory() as db:
                    photo = db.get(Photo, photo_id, with_for_update=True)
                    if photo is None or photo.face_status == FACE_DONE:
                        continue
                    _index_one(db, photo, storage, analyzer, store)
            except Exception:
                logger.error("Face indexing failed for photo %s", photo_id, exc_info=True)
                _mark_failed(session_factory, photo_id)


def _index_one(
    db: Session,
    photo: Photo,
    storage: LocalStorage,
    analyzer: FaceAnalyzer,
    store: VectorStore,
) -> None:
    data = storage.read(photo.storage_key)
    if photo.preview_size is None:
        pid = photo.id
        try:
            save_preview(db, photo, storage, data)
            # Release the budget lock before inference. Keep a good thumbnail even
            # if the face model is unavailable or the photo contains no faces.
            db.commit()
        except Exception as exc:
            db.rollback()
            logger.warning("Preview skipped for photo %s (%s)", pid, type(exc).__name__)
        # A deletion or a second worker may have won the lock in the meantime.
        photo = db.get(Photo, pid, with_for_update=True, populate_existing=True)
        if photo is None or photo.face_status == FACE_DONE:
            return
    faces: list[DetectedFace] = analyzer.analyze(data, album=True)

    # Re-indexing a photo must not leave duplicate faces behind.
    old_ids = [str(i) for i in db.scalars(
        select(PhotoFace.face_id).where(PhotoFace.photo_id == photo.id)
    )]
    # Never replace a working index with an empty one after a rescan.
    if old_ids and not faces:
        raise ValueError("Rescan found no faces for a previously indexed photo")

    new_faces = [(uuid4(), face) for face in faces]

    # 1) vectors first ...
    store.insert_embeddings([
        (
            str(face_id),
            face.embedding,
            {"event_id": photo.event_id, "photo_id": photo.id, "face_id": str(face_id)},
        )
        for face_id, face in new_faces
    ])

    # Switch IDs atomically and retire the previous vectors only after commit.
    cleanup = None
    try:
        if old_ids:
            db.execute(delete(PhotoFace).where(PhotoFace.photo_id == photo.id))
            cleanup = PhotoCleanup(storage_keys=[], face_ids=old_ids)
            db.add(cleanup)
        db.add_all([PhotoFace(photo_id=photo.id, face_id=face_id) for face_id, _ in new_faces])
        photo.face_status = FACE_DONE
        db.commit()
    except Exception:
        db.rollback()
        store.delete_embeddings([str(face_id) for face_id, _ in new_faces])
        raise

    if cleanup is not None:
        finish_cleanup(db, cleanup, storage, store)


def _mark_failed(session_factory: Callable[[], Session], photo_id: int) -> None:
    try:
        with session_factory() as db:
            photo = db.get(Photo, photo_id, with_for_update=True)
            if photo is not None:
                photo.face_status = FACE_FAILED
                db.commit()
    except Exception:
        logger.error("Could not mark photo %s as failed", photo_id, exc_info=True)


def find_matching_photos(
    db: Session,
    event: Event,
    query_embedding,
    store: VectorStore,
    settings: Settings,
    *,
    threshold: float | None = None,
) -> list[tuple[Photo, float]]:
    """Photos of `event` that contain a face similar to `query_embedding`,
    best match first. Each photo appears once."""
    hits = store.search_embeddings(
        event_id=event.id,
        embedding=query_embedding,
        limit=settings.face_search_limit,
        score_threshold=settings.face_match_threshold if threshold is None else threshold,
    )

    if not hits:
        return []

    # During rescans old and new points can briefly coexist. Only committed
    # face IDs linked to this exact photo in this event may produce results.
    scores = {(hit.photo_id, UUID(hit.face_id)): hit.score for hit in hits}
    rows = db.execute(
        select(Photo, PhotoFace.face_id).join(PhotoFace).where(
            Photo.event_id == event.id,
            PhotoFace.face_id.in_([face_id for _, face_id in scores]),
        )
    )
    best: dict[int, tuple[Photo, float]] = {}
    for photo, face_id in rows:
        score = scores.get((photo.id, face_id))
        if score is not None and (photo.id not in best or score > best[photo.id][1]):
            best[photo.id] = (photo, score)
    return sorted(best.values(), key=lambda item: item[1], reverse=True)
