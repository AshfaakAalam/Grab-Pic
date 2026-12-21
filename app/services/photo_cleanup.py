"""Delete committed batches. Safe to retry after a crash or a partial outage."""
import logging

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import PhotoCleanup
from app.services.storage import LocalStorage
from app.services.vector_store import VectorStore, VectorStoreError

logger = logging.getLogger(__name__)


def finish_cleanup(db: Session, batch: PhotoCleanup, storage: LocalStorage, store: VectorStore) -> bool:
    complete = True
    for key in batch.storage_keys:
        try:
            storage.full_path(key).unlink(missing_ok=True)
        except (OSError, ValueError):
            logger.exception("Could not delete file in batch %s", batch.id)
            complete = False
    if batch.face_ids:
        try:
            store.delete_embeddings(batch.face_ids)
        except VectorStoreError:
            logger.exception("Could not remove vectors in batch %s", batch.id)
            complete = False
    if complete:
        db.delete(batch)
        db.commit()
    return complete


def retry_pending():
    from app.core.config import get_settings
    from app.db.database import SessionLocal
    from app.dependencies import get_vector_store

    storage = LocalStorage(get_settings().upload_dir)
    store = get_vector_store()
    with SessionLocal() as db:
        batches = db.scalars(select(PhotoCleanup)).all()
        failed = sum(not finish_cleanup(db, batch, storage, store) for batch in batches)
    if failed:
        raise SystemExit(f"{failed} batches still pending.")
    print(f"Completed {len(batches)} deletion batches.")


if __name__ == "__main__":
    retry_pending()
