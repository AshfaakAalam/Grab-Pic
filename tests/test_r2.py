"""Disposable PostgreSQL and Moto. Never read a production Cloudflare key."""
from datetime import datetime, timedelta, timezone
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit
from uuid import UUID

import boto3
from PIL import Image
from botocore.config import Config
from dotenv import dotenv_values
from sqlalchemy import select

from app.core.config import Settings, get_settings
from app.db.models import PendingUpload, Photo, PhotoCleanup, PhotoFace
from app.dependencies import get_storage
from app.main import app
from app.r2_migrate import move_one, sweep
from app.r2_setup import configure, origins, write_env
from app.services.photo_cleanup import finish_cleanup
from app.services.previews import preview_key, encode_preview
from app.services.r2 import R2Storage, destination, incoming
from app.services.storage import StorageError
if __package__:
    from . import test_shared_events as shared
else:
    import test_shared_events as shared

try:
    from moto import mock_aws
except ImportError:
    mock_aws = None


@unittest.skipUnless(mock_aws, "Install requirements-test.txt for R2 integration tests")
class R2Tests(unittest.TestCase):
    # Reuse the existing isolated DB, browsers and in-memory Qdrant fixture.
    fixture = shared.SharedEventTests
    browser = fixture.browser
    register = fixture.register
    create_event = fixture.create_event
    issue = fixture.issue
    join = fixture.join

    def setUp(self):
        self.fixture.setUp(self)
        aws = mock_aws()
        aws.start()
        self.addCleanup(aws.stop)
        self.client = boto3.client("s3", region_name="us-east-1",
                                   config=Config(signature_version="s3v4"))
        self.bucket = "grabpic-test"
        self.client.create_bucket(Bucket=self.bucket)
        self.cfg = Settings(_env_file=None, database_url="unused", storage_backend="r2",
                            r2_account_id="a"*32, r2_bucket=self.bucket,
                            r2_access_key_id="dummy", r2_secret_access_key="dummy",
                            upload_dir=self.storage.base_dir)
        self.remote = R2Storage(self.cfg, client=self.client)
        app.dependency_overrides[get_storage] = lambda: self.remote
        app.dependency_overrides[get_settings] = lambda: self.cfg
        self.begin = self.event + "/uploads"
        self.meta = dict(filename=self.image[0], size=len(self.image[1]), content_type=self.image[2])

    def prepare(self, client, data=None):
        response = client.post(self.begin, json=self.meta)
        self.assertEqual(response.status_code, 200)
        result = response.json()
        signed = parse_qs(urlsplit(result["url"]).query)
        self.assertEqual(signed["X-Amz-Expires"], ["300"])
        self.assertIn("content-length", signed["X-Amz-SignedHeaders"][0])
        self.assertIn("if-none-match", signed["X-Amz-SignedHeaders"][0])
        ticket = self.db.get(PendingUpload, UUID(result["id"]))
        self.client.put_object(Bucket=self.bucket, Key=incoming(ticket), ContentType="image/png",
                               Body=data if data is not None else self.image[1])
        return ticket, f"{self.begin}/{ticket.id}/complete"

    def test_private_preview_preserves_download_and_access(self):
        out = BytesIO()
        Image.new("RGB", (1200, 800), "teal").save(out, "PNG")
        data = out.getvalue()
        self.meta["size"] = len(data)
        _, complete = self.prepare(self.owner, data)
        guest, uid = self.join(self.issue())
        with patch.object(self.remote, "read", wraps=self.remote.read) as reads:
            pid = self.owner.post(complete).json()["photo_id"]
            self.assertEqual(reads.call_count, 1)
        photo = self.db.get(Photo, pid)
        preview = self.remote.read(preview_key(photo.storage_key))
        self.assertEqual(photo.preview_size, len(preview))
        with Image.open(BytesIO(preview)) as img:
            self.assertEqual(img.format, "WEBP")
            self.assertEqual(img.width, 560)
        self.assertEqual(self.remote.read(photo.storage_key), data)
        url = f"/photos/{pid}?preview=true"
        self.assertIn(url, guest.get(self.gallery).text)
        self.assertIn(url, guest.get("/my-events").text)
        self.assertIn(".preview.webp?", guest.get(url).headers["location"])
        self.assertNotIn(".preview.webp", guest.get(url + "&download=true").headers["location"])
        self.assertEqual(self.browser().get(url).status_code, 401)
        self.owner.post(self.event + f"/members/{uid}/remove")
        self.assertEqual(guest.get(url).status_code, 404)
        self.cfg.r2_budget_bytes = len(data) * 2
        self.assertEqual(self.owner.post(self.begin, json=self.meta).status_code, 409)
        self.assertEqual(self.owner.post(self.delete, data={"photo_ids": pid}).status_code, 303)
        self.assertEqual(self.client.list_objects_v2(Bucket=self.bucket)["KeyCount"], 0)

    def test_preview_does_not_depend_on_face_scan(self):
        out = BytesIO()
        Image.new("RGB", (40, 60)).save(out, "PNG")
        self.meta["size"] = len(out.getvalue())
        _, complete = self.prepare(self.owner, out.getvalue())
        self.analyzer.analyze.side_effect = RuntimeError("no detector")
        with self.assertLogs("app.services.face_pipeline", "ERROR"):
            pid = self.owner.post(complete).json()["photo_id"]
        photo = self.db.get(Photo, pid)
        self.assertEqual(photo.face_status, "failed")
        self.assertGreater(photo.preview_size, 0)

    def test_preview_failure_keeps_scan_and_original(self):
        _, complete = self.prepare(self.owner)
        with patch("app.services.face_pipeline.save_preview", side_effect=StorageError()):
            pid = self.owner.post(complete).json()["photo_id"]
        photo = self.db.get(Photo, pid)
        self.assertIsNone(photo.preview_size)
        self.assertEqual(photo.face_status, "done")
        response = self.owner.get(f"/photos/{pid}?preview=true")
        self.assertIn(".png?", response.headers["location"])

    def test_preview_obeys_exif_and_strips_metadata(self):
        out = BytesIO()
        exif = Image.Exif()
        exif[274] = 6
        exif[270] = "sensitive"
        Image.new("RGB", (1000, 500)).save(out, "JPEG", exif=exif)
        with Image.open(BytesIO(encode_preview(out.getvalue()))) as img:
            self.assertEqual(img.size, (280, 560))
            self.assertFalse(img.getexif())

    def test_member_upload_search_download_and_delete(self):
        guest, user = self.join(self.issue())
        self.assertIn("data-direct=", guest.get(self.gallery).text)
        self.assertEqual(guest.post(self.gallery, files={"photos": self.image}).status_code, 409)
        ticket, complete = self.prepare(guest)
        self.assertEqual(self.owner.post(complete).status_code, 404)
        result = guest.post(complete)
        self.assertEqual(result.status_code, 201)
        self.assertEqual(guest.post(complete).status_code, 404)
        self.db.expire_all()
        photo = self.db.get(Photo, result.json()["photo_id"])
        self.assertEqual(photo.uploaded_by_id, user)
        self.assertEqual(photo.face_status, "done")
        self.assertTrue(photo.storage_key.startswith("r2://grabpic-test/grabpic/events/"))
        self.assertNotIn("?", photo.storage_key)
        self.assertFalse(list(self.storage.base_dir.rglob("*")))
        self.assertEqual(self.remote.read(photo.storage_key), self.image[1])
        response = guest.post(self.event + "/find-me", files={"reference": self.image})
        self.assertIn("1 possible match", response.text)
        self.owner.post(self.event + "/reindex-faces", data={"scope": "all"})
        self.assertEqual(self.store.count_faces(self.event_id), 1)
        url = f"/photos/{photo.id}"
        self.assertEqual(self.browser().get(url).status_code, 401)
        download = guest.get(url + "?download=true")
        self.assertEqual(download.status_code, 307)
        self.assertIn("no-store", download.headers["cache-control"])
        params = parse_qs(urlsplit(download.headers["location"]).query)
        self.assertEqual(params["X-Amz-Expires"], ["60"])
        self.assertIn("attachment", params["response-content-disposition"][0])
        self.assertEqual(guest.post(self.delete, data={"photo_ids": photo.id}).status_code, 404)
        self.owner.post(self.event + f"/members/{user}/remove")
        self.assertEqual(guest.get(url).status_code, 404)
        self.assertEqual(self.owner.post(self.delete, data={"photo_ids": photo.id}).status_code, 303)
        self.assertEqual(self.store.count_faces(self.event_id), 0)
        self.assertEqual(self.client.list_objects_v2(Bucket=self.bucket)["KeyCount"], 0)

    def test_wrong_event_expired_or_revoked(self):
        outsider = self.browser()
        self.register(outsider)
        self.assertEqual(outsider.post(self.begin, json=self.meta).status_code, 404)
        guest, user = self.join(self.issue())
        ticket, complete = self.prepare(guest)
        self.owner.post(self.event + f"/members/{user}/remove")
        self.assertEqual(guest.post(complete).status_code, 404)
        ticket, complete = self.prepare(self.owner)
        other = self.create_event("other")
        self.assertEqual(self.owner.post(f"/events/{other}/uploads/{ticket.id}/complete").status_code, 404)
        ticket.expires_at = datetime.now(timezone.utc) - timedelta(minutes=1)
        self.db.commit()
        self.assertEqual(self.owner.post(complete).status_code, 404)
        self.remote.promote(ticket)  # simulate a crash before SQL commit
        self.assertEqual(sweep(self.db, self.remote), 1)
        self.db.commit()
        self.assertIsNone(self.db.get(PendingUpload, ticket.id))
        with self.assertRaises(FileNotFoundError):
            self.remote.read(self.remote.prefix + destination(ticket))

    def test_rejects_invalid_metadata_and_tampering(self):
        for bad in ({"filename": "x.svg"}, {"size": 11*1024*1024}, {"content_type": "text/html"}):
            self.assertEqual(self.owner.post(self.begin, json=self.meta | bad).status_code, 400)
        for bad in (b"x"*self.meta["size"], self.image[1] + b"extra"):
            ticket, complete = self.prepare(self.owner, bad)
            self.assertEqual(self.owner.post(complete).status_code, 400)
        self.assertIsNone(self.db.scalar(select(Photo)))
        self.cfg.r2_budget_bytes = 1
        self.assertEqual(self.owner.post(self.begin, json=self.meta).status_code, 409)

    def test_legacy_migration_retry_and_verified_prune(self):
        app.dependency_overrides[get_storage] = lambda: self.storage
        photo = self.fixture.upload(self, self.owner)
        key = photo.storage_key
        path = self.storage.full_path(key)
        face = self.db.scalar(select(PhotoFace.face_id).where(PhotoFace.photo_id == photo.id))
        app.dependency_overrides[get_storage] = lambda: self.remote
        self.assertEqual(self.owner.get(f"/photos/{photo.id}").status_code, 200)
        with patch.object(self.remote, "read", return_value=b"mismatch"):
            with self.assertRaises(ValueError):
                move_one(self.db, self.remote, photo.id, "copy")
        self.assertEqual(photo.storage_key, key)
        self.assertTrue(move_one(self.db, self.remote, photo.id, "copy"))
        self.db.commit()
        self.assertFalse(move_one(self.db, self.remote, photo.id, "copy"))
        self.assertEqual(self.db.scalar(select(PhotoFace.face_id).where(PhotoFace.photo_id == photo.id)), face)
        self.assertTrue(path.is_file())
        self.assertTrue(move_one(self.db, self.remote, photo.id, "verify"))
        with patch.object(self.remote, "read", return_value=b"changed"):
            with self.assertRaises(ValueError):
                move_one(self.db, self.remote, photo.id, "prune")
        self.assertTrue(path.is_file())
        self.assertTrue(move_one(self.db, self.remote, photo.id, "prune"))
        self.assertFalse(path.exists())
        self.assertEqual(self.remote.read(photo.storage_key), self.image[1])

    def test_r2_delete_failure_stays_retryable(self):
        _, complete = self.prepare(self.owner)
        pid = self.owner.post(complete).json()["photo_id"]
        with patch.object(self.remote, "remove", side_effect=StorageError()), self.assertLogs("app.services.photo_cleanup"):
            result = self.owner.post(self.delete, data={"photo_ids": pid})
        self.assertIn("pending_cleanup=1", result.headers["location"])
        self.assertEqual(self.owner.get(f"/photos/{pid}").status_code, 404)
        batch = self.db.scalar(select(PhotoCleanup))
        self.assertTrue(finish_cleanup(self.db, batch, self.remote, self.store))

    def test_private_bucket_setup(self):
        configure(self.client, "new-grabpic", origins(["https://photos.example.org"]), True)
        cors = self.client.get_bucket_cors(Bucket="new-grabpic")["CORSRules"][0]
        self.assertNotIn("*", cors["AllowedOrigins"])
        self.assertIn("If-None-Match", cors["AllowedHeaders"])
        with self.assertRaises(ValueError):
            configure(self.client, "new-grabpic", origins([]), True)
        with self.assertRaises(ValueError):
            origins(["https://*.example.org"])
        rules = self.client.get_bucket_lifecycle_configuration(Bucket="new-grabpic")["Rules"]
        self.assertEqual(rules[0]["Filter"]["Prefix"], "grabpic/incoming/")


class EnvTests(unittest.TestCase):
    def test_update_only_requested_keys(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / ".env"
            path.write_text("DATABASE_URL=existing\nSTORAGE_BACKEND=local\n")
            write_env(path, {"STORAGE_BACKEND": "r2", "R2_BUCKET": "a-private-bucket"})
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assertEqual(dotenv_values(path)["DATABASE_URL"], "existing")
            self.assertEqual(dotenv_values(path)["STORAGE_BACKEND"], "r2")
