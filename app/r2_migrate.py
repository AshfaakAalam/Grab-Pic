"""Offline, resumable move of legacy photos. Run with the web app stopped."""
import argparse
from pathlib import Path

from sqlalchemy import func, select

from app.core.config import get_settings
from app.db.models import PendingUpload, Photo
from app.services.previews import preview_key
from app.services.r2 import R2Storage, destination, incoming, storage_errors
from app.services.storage import StorageError
from app.services.uploads import detect_content_type


def check_bucket(storage, db):
    # An account/bucket mix-up must not strand existing records.
    wrong = db.scalar(select(Photo.id).where(
        Photo.storage_key.startswith("r2://"),
        ~Photo.storage_key.startswith(storage.prefix),
    ).limit(1))
    if wrong is not None:
        raise StorageError("A photo refers to a different bucket. Check your configuration.")


def move_one(db, storage, photo_id, mode):
    photo = db.get(Photo, photo_id, with_for_update=True)
    if photo is None:
        return False
    current = photo.storage_key
    legacy_prefix = storage.prefix + "grabpic/legacy/"
    if current.startswith("r2://") and not current.startswith(legacy_prefix):
        return False
    local = current.removeprefix(legacy_prefix)
    path = storage.full_path(local)
    remote = legacy_prefix + local
    if len(remote) > 512 or Path(local).is_absolute() or ".." in Path(local).parts:
        raise ValueError("Unsupported legacy storage key")
    if mode == "copy" and current == remote:
        return False
    if mode == "prune" and (current != remote or not path.exists()):
        return False
    if mode == "verify" and current != remote:
        raise ValueError("Local photo has not been migrated")
    if mode == "verify" and not path.exists():
        data = storage.read(remote)
        if len(data) != photo.file_size or detect_content_type(data[:12]) != photo.content_type:
            raise ValueError("Remote size or type mismatch")
        return True
    data = path.read_bytes()
    if len(data) != photo.file_size or detect_content_type(data[:12]) != photo.content_type:
        raise ValueError("Local file size or type mismatch")
    try:
        copy = storage.read(remote)
    except FileNotFoundError:
        if mode != "copy":
            raise
        # Never overwrite an existing object. A crash before DB commit can
        # be recovered by verifying the same deterministic key on the next run.
        with storage_errors():
            storage.client.put_object(Bucket=storage.bucket, Key=storage.object_key(remote),
                                      Body=data, ContentType=photo.content_type,
                                      CacheControl="private, no-store", IfNoneMatch="*")
        copy = storage.read(remote)
    if copy != data:
        raise ValueError("Byte verification failed")
    if mode == "copy":
        photo.storage_key = remote
        photo.preview_size = None  # Regenerate in the new bucket with app.services.previews.
    elif mode == "prune":
        if path.read_bytes() != data:
            raise ValueError("Local file changed")
        storage.remove(preview_key(local))
        path.unlink()
    return True


def sweep(db, storage):
    tickets = db.scalars(select(PendingUpload).where(
        PendingUpload.expires_at <= func.now(),
        PendingUpload.bucket == storage.bucket,
    ).with_for_update(skip_locked=True)).all()
    for ticket in tickets:
        # A complete ticket disappears in the very transaction publishing the photo.
        storage.remove(storage.prefix + incoming(ticket))
        final = storage.prefix + destination(ticket)
        if db.scalar(select(Photo.id).where(Photo.storage_key == final)) is None:
            storage.remove(final)
        db.delete(ticket)
    return len(tickets)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=["plan", "copy", "verify", "prune", "sweep"], default="plan", nargs="?")
    parser.add_argument("--delete-verified-local-copies", action="store_true")
    args = parser.parse_args()
    if args.mode == "prune" and not args.delete_verified_local_copies:
        parser.error("Pruning is permanent. Use --delete-verified-local-copies after verification.")
    from app.db.database import SessionLocal
    settings = get_settings()
    with SessionLocal() as db:
        local = ~Photo.storage_key.startswith("r2://")
        count, size = db.execute(select(func.count(Photo.id), func.sum(Photo.file_size)).where(local)).one()
        total = db.scalar(select(func.sum(Photo.file_size + func.coalesce(Photo.preview_size, 0)))) or 0
        print(f"{count} local records, {size or 0} bytes to copy. All gallery records: {total} bytes.")
        if args.mode == "plan":
            return
        storage = R2Storage(settings)
        check_bucket(storage, db)
        if args.mode == "sweep":
            n = sweep(db, storage)
            db.commit()
            print(f"Removed {n} expired upload reservations.")
            return
        if args.mode == "copy" and total > settings.r2_budget_bytes:
            raise SystemExit("Gallery exceeds R2_BUDGET_BYTES. Review costs before copying.")
        ids = db.scalars(select(Photo.id).order_by(Photo.id)).all()
    changed = 0
    for photo_id in ids:
        try:
            with SessionLocal.begin() as db:
                changed += int(move_one(db, storage, photo_id, args.mode))
        except (ValueError, OSError) as exc:
            raise SystemExit(f"Stopped at photo {photo_id}: {exc}. Resolve it and rerun.") from None
    print(f"{args.mode} finished for {changed} legacy photos. Photo IDs and face mappings are unchanged.")


if __name__ == "__main__":
    main()
