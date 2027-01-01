"""Private R2 objects. Never accept a bucket or object path from a browser."""
from contextlib import closing, contextmanager
from functools import lru_cache
from urllib.parse import quote

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

from sqlalchemy import func, select

from app.core.config import Settings
from app.db.models import PendingUpload, Photo
from app.services.storage import LocalStorage, StorageError
from app.services.uploads import CONTENT_TYPE_EXTENSIONS, InvalidUpload, detect_content_type

PUT_TTL = 300
GET_TTL = 60
TEMP_PREFIX = "grabpic/incoming/"


@lru_cache(maxsize=2)
def client_for(account, access_key, secret):
    return boto3.session.Session().client(
        "s3", endpoint_url=f"https://{account}.r2.cloudflarestorage.com",
        region_name="auto", aws_access_key_id=access_key.get_secret_value(),
        aws_secret_access_key=secret.get_secret_value(),
        config=Config(signature_version="s3v4", s3={"addressing_style": "path"},
                      request_checksum_calculation="when_required",
                      response_checksum_validation="when_required",
                      retries={"mode": "standard", "total_max_attempts": 3},
                      connect_timeout=5, read_timeout=30),
    )


@contextmanager
def storage_errors():
    try:
        yield
    except (ClientError, BotoCoreError, OSError) as exc:
        # Avoid exposing request URLs, credentials and provider error bodies.
        code = exc.response["ResponseMetadata"]["HTTPStatusCode"] if isinstance(exc, ClientError) else None
        if code == 404:
            raise FileNotFoundError("R2 object missing") from None
        raise StorageError(f"R2 operation failed ({code or type(exc).__name__})") from None


def within_budget(db, additional: int, budget: int) -> bool:
    # Serialize reservations in this database. This is an app guardrail,
    # not an account-wide limit on Cloudflare storage or API requests.
    db.execute(select(func.pg_advisory_xact_lock(732054203)))
    # Use a single snapshot while an in-flight completion converts a
    # reservation into a Photo row.
    used = select(func.coalesce(func.sum(Photo.file_size + func.coalesce(Photo.preview_size, 0)), 0)).scalar_subquery()
    reserved = select(func.coalesce(func.sum(PendingUpload.file_size), 0)).where(
        PendingUpload.expires_at > func.now()).scalar_subquery()
    return db.scalar(select(used + reserved)) + additional <= budget


def incoming(ticket):
    return TEMP_PREFIX + str(ticket.id)


def destination(ticket):
    suffix = CONTENT_TYPE_EXTENSIONS[ticket.content_type]
    return f"grabpic/events/{ticket.event_id}/photos/{ticket.id}{suffix}"


class R2Storage(LocalStorage):
    """Local keys remain readable while a collection is being migrated."""

    def __init__(self, settings: Settings, *, client=None):
        super().__init__(settings.upload_dir)
        if settings.storage_backend != "r2":
            raise ValueError("R2 is disabled")
        self.budget_bytes = settings.r2_budget_bytes
        self.bucket = settings.r2_bucket
        self.prefix = f"r2://{self.bucket}/"
        self.client = client or client_for(settings.r2_account_id, settings.r2_access_key_id,
                                           settings.r2_secret_access_key)

    def object_key(self, key):
        if not key.startswith(self.prefix + "grabpic/"):
            raise StorageError("Unknown R2 bucket or prefix")
        return key[len(self.prefix):]

    def save(self, key, fileobj):
        raise StorageError("R2 requires a direct upload")

    def presign_upload(self, ticket: PendingUpload):
        # A browser sets Content-Length itself for a raw File body.
        params = dict(Bucket=self.bucket, Key=incoming(ticket), ContentLength=ticket.file_size,
                      ContentType=ticket.content_type, IfNoneMatch="*")
        with storage_errors():
            return self.client.generate_presigned_url("put_object", Params=params, ExpiresIn=PUT_TTL)

    def promote(self, ticket: PendingUpload):
        """Validate a bounded range, then copy inside R2 to a server-only final key."""
        source = incoming(ticket)
        with storage_errors():
            result = self.client.get_object(Bucket=self.bucket, Key=source, Range="bytes=0-11")
            with closing(result["Body"]) as body:
                header = body.read(12)
            size = result.get("ContentRange", "").split("/")[-1]
            if (size != str(ticket.file_size) or result.get("ContentType") != ticket.content_type
                    or detect_content_type(header) != ticket.content_type):
                raise InvalidUpload("The uploaded image does not match the declared size or type.")
            # A replayed PUT can never overwrite a published photo. Copy the checked ETag only.
            self.client.copy_object(Bucket=self.bucket, Key=destination(ticket),
                                    CopySource={"Bucket": self.bucket, "Key": source},
                                    CopySourceIfMatch=result["ETag"], MetadataDirective="REPLACE",
                                    ContentType=ticket.content_type, CacheControl="private, no-store")
        return self.prefix + destination(ticket)

    def link(self, key: str, download_name: str | None):
        params = dict(Bucket=self.bucket, Key=self.object_key(key))
        if download_name:
            params["ResponseContentDisposition"] = "attachment; filename*=UTF-8''" + quote(download_name, safe="")
        with storage_errors():
            return self.client.generate_presigned_url("get_object", Params=params, ExpiresIn=GET_TTL)

    def read(self, key: str) -> bytes:
        if not key.startswith("r2://"):
            return super().read(key)
        with storage_errors():
            result = self.client.get_object(Bucket=self.bucket, Key=self.object_key(key))
            with closing(result["Body"]) as body:
                return body.read()

    def remove(self, key: str) -> None:
        if not key.startswith("r2://"):
            return super().remove(key)
        with storage_errors():
            self.client.delete_object(Bucket=self.bucket, Key=self.object_key(key))
