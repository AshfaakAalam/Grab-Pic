"""Private gallery derivatives. Originals and face vectors remain unchanged."""
import argparse
from io import BytesIO

from PIL import Image, ImageOps
from sqlalchemy import select

from app.db.models import Event, Photo
from app.services.r2 import R2Storage, storage_errors, within_budget
from app.services.storage import LocalStorage


def preview_key(original: str) -> str:
    # App-generated original keys always end with a supported image extension.
    return original + ".preview.webp"


def encode_preview(data: bytes) -> bytes:
    with Image.open(BytesIO(data), formats=("JPEG", "PNG", "GIF", "WEBP")) as image:
        if image.width * image.height > 50_000_000:
            raise ValueError("Image exceeds the preview pixel limit")
        # Only the first frame. Let JPEG decoders downsample before full decode.
        image.thumbnail((560, 560), Image.Resampling.LANCZOS)
        frame = ImageOps.exif_transpose(image).convert("RGBA")
        frame.info.clear()
        buf = BytesIO()
        frame.save(buf, "WEBP", quality=78, method=3)
        return buf.getvalue()


def save_preview(db, photo: Photo, storage: LocalStorage, data: bytes):
    """Caller holds the photo row lock through publication and commit."""
    payload = encode_preview(data)
    key = preview_key(photo.storage_key)
    if key.startswith("r2://"):
        if not isinstance(storage, R2Storage):
            raise ValueError("Configure R2 for remote previews")
        if not within_budget(db, len(payload), storage.budget_bytes):
            raise ValueError("Preview would exceed storage budget")
        with storage_errors():
            storage.client.put_object(Bucket=storage.bucket, Key=storage.object_key(key),
                                      Body=payload, ContentType="image/webp",
                                      CacheControl="private, no-store")
    else:
        LocalStorage(storage.base_dir).save(key, BytesIO(payload))
    photo.preview_size = len(payload)
    return len(payload)


def main():
    from app.core.config import get_settings
    from app.db.database import SessionLocal
    from app.dependencies import get_storage

    parser = argparse.ArgumentParser(description="Generate missing previews for one event. Safe to rerun.")
    parser.add_argument("--event", type=int, required=True)
    args = parser.parse_args()
    storage = get_storage(get_settings())
    with SessionLocal() as db:
        if not db.get(Event, args.event):
            raise SystemExit("Event not found. Check the database and event ID.")
        ids = db.scalars(select(Photo.id).where(
            Photo.event_id == args.event, Photo.preview_size.is_(None)
        ).order_by(Photo.id)).all()
    total = failed = created = 0
    for i, pid in enumerate(ids, 1):
        try:
            with SessionLocal.begin() as db:
                photo = db.get(Photo, pid, with_for_update=True)
                if photo is None or photo.event_id != args.event or photo.preview_size is not None:
                    continue
                size = save_preview(db, photo, storage, storage.read(photo.storage_key))
            total += size
            created += 1
        except Exception as exc:
            failed += 1
            print(f"Photo {pid} skipped ({type(exc).__name__}). Original retained.", flush=True)
        if i % 10 == 0 or i == len(ids):
            print(f"Checked {i}/{len(ids)}", flush=True)
    print(f"Created {created} previews ({total / 1048576:.2f} MiB). Failed: {failed}.")
    if failed:
        raise SystemExit("Check storage access, image format, pixel count and available budget before retrying.")


if __name__ == "__main__":
    main()
