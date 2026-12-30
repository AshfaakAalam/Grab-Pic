"""Access, data isolation and deletion tests using PostgreSQL and in-memory Qdrant."""
import re
import unittest
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch
from uuid import uuid4

import numpy as np
from fastapi.testclient import TestClient
from qdrant_client import QdrantClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from app.core.auth import token_hash
from app.db.database import engine, get_db
from app.db.models import EventInvite, Photo, PhotoCleanup, PhotoFace, User
from app.dependencies import get_face_analyzer, get_session_factory, get_storage, get_vector_store
from app.main import app
from app.services.face_recognition import DetectedFace
from app.services.photo_cleanup import finish_cleanup
from app.services.storage import LocalStorage
from app.services.vector_store import VectorStore, VectorStoreError


class SharedEventTests(unittest.TestCase):
    def setUp(self):
        # Never consume a developer's configured Redis quota in fixture setup.
        limiter = patch("app.main.get_limiter", return_value=None)
        limiter.start()
        self.addCleanup(limiter.stop)
        connection = engine.connect()
        self.addCleanup(connection.close)
        transaction = connection.begin()
        self.addCleanup(transaction.rollback)
        self.db = Session(connection, join_transaction_mode="create_savepoint", expire_on_commit=False)
        self.addCleanup(self.db.close)
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.storage = LocalStorage(Path(directory.name))
        qdrant = QdrantClient(":memory:")
        self.addCleanup(qdrant.close)
        self.store = VectorStore(lambda: qdrant, "faces", 512, False)
        self.vector = np.ones(512, dtype=np.float32)
        analyzer = Mock()
        analyzer.analyze.return_value = [DetectedFace(self.vector, (0, 0, 80, 80), 0.95)]
        self.analyzer = analyzer
        sessions = sessionmaker(bind=connection, join_transaction_mode="create_savepoint")
        self.addCleanup(app.dependency_overrides.clear)
        app.dependency_overrides.update({
            get_session_factory: lambda: sessions,
            get_db: lambda: self.db, get_storage: lambda: self.storage,
            get_vector_store: lambda: self.store, get_face_analyzer: lambda: analyzer,
        })
        self.owner = self.browser()
        self.register(self.owner)
        self.event_id = self.create_event("Summer picnic")
        self.gallery = f"/upload/{self.event_id}"
        self.event = f"/events/{self.event_id}"
        self.invite = self.event + "/invite"
        self.delete = self.event + "/photos/delete"
        self.image = ("pic.png", b"\x89PNG\r\n\x1a\nfixture", "image/png")

    def browser(self):
        origin = "https://testserver"
        client = TestClient(app, base_url=origin, headers={"Origin": origin}, follow_redirects=False)
        self.addCleanup(client.close)
        return client

    def register(self, client, *, invited=False):
        email = f"{uuid4()}@example.org"
        result = client.post("/auth/register" + ("?invite=1" if invited else ""),
                             data={"email": email, "password": "Test123!"})
        self.assertEqual(result.status_code, 303)
        if invited:
            self.assertTrue(result.headers["location"].endswith("/join/confirm"))
        return self.db.scalar(select(User).where(User.email == email))

    def create_event(self, name):
        response = self.owner.post("/create-event", data={"event_name": name})
        return int(response.headers["location"].split("?")[0].split("/")[-1])

    def issue(self):
        response = self.owner.post(self.invite)
        token = re.search(r'/join#([A-Za-z0-9_-]{43})', response.text)[1]
        self.assertIsNotNone(self.db.get(EventInvite, token_hash(token)))
        return token

    def join(self, token):
        client = self.browser()
        result = client.post("/join", data={"token": token})
        self.assertEqual(result.status_code, 303)
        self.assertIn("Sign in to join", client.get("/join/confirm").text)
        user = self.register(client, invited=True)
        self.assertEqual(client.get(self.gallery).status_code, 404)
        joined = client.post("/join/confirm", data={"event_id": self.event_id})
        self.assertEqual(joined.status_code, 303)
        return client, user.id

    def upload(self, client, event_id=None):
        event_id = event_id or self.event_id
        with patch("app.routes.photos.index_photos"):
            response = client.post(f"/upload/{event_id}", files={"photos": self.image})
        self.assertEqual(response.status_code, 303)
        photo = self.db.scalar(select(Photo).where(Photo.event_id == event_id).order_by(Photo.id.desc()))
        face_id = uuid4()
        self.db.add(PhotoFace(photo_id=photo.id, face_id=face_id))
        self.db.commit()
        self.store.insert_embeddings([(str(face_id), self.vector, {
            "face_id": str(face_id), "event_id": event_id, "photo_id": photo.id,
        })])
        return photo

    def test_completed_zero_face_photo_can_be_rescanned_by_owner_only(self):
        member, _ = self.join(self.issue())
        self.analyzer.analyze.return_value = []
        self.owner.post(self.gallery, files={"photos": self.image})
        self.db.expire_all()
        url = self.event + "/find-me"
        rescan = self.event + "/reindex-faces"
        page = self.owner.get(url).text
        self.assertIn("1 with no faces", page)
        self.assertNotIn("Rescan all photos", member.get(url).text)
        self.assertEqual(member.post(rescan, data={"scope": "all"}).status_code, 404)
        self.owner.post(rescan)
        self.analyzer.analyze.assert_called_once_with(self.image[1], album=True)
        self.analyzer.analyze.return_value = [DetectedFace(self.vector, (0, 0, 80, 80), 0.95)]
        other = self.upload(self.owner, self.create_event("Other album"))
        for _ in range(2):
            self.assertEqual(self.owner.post(rescan, data={"scope": "all"}).status_code, 303)
            self.db.expire_all()
            self.assertIn("0 with no faces", self.owner.get(url).text)
            self.assertEqual(self.store.count_faces(self.event_id), 1)
            self.assertEqual(self.store.count_faces(other.event_id), 1)
            self.assertEqual(other.face_status, "pending")

    def test_rescan_failure_preserves_matching_vectors_and_can_retry(self):
        self.owner.post(self.gallery, files={"photos": self.image})
        rescan = self.event + "/reindex-faces"
        search = self.event + "/find-me"
        with patch.object(self.store, "insert_embeddings", side_effect=VectorStoreError()), \
                self.assertLogs("app.services.face_pipeline", "ERROR"):
            self.owner.post(rescan, data={"scope": "all"})
        self.db.expire_all()
        self.assertEqual(self.store.count_faces(self.event_id), 1)
        page = self.owner.post(search, files={"reference": self.image}).text
        self.assertIn("1 failed", page)
        self.assertIn("1 possible match", page)
        self.owner.post(rescan)
        self.db.expire_all()
        self.assertIn("1 of 1 scanned", self.owner.get(search).text)
        self.assertEqual(self.store.count_faces(self.event_id), 1)

    def test_index_drift_and_less_certain_matches(self):
        photo = self.upload(self.owner)
        photo.face_status = "done"
        self.db.commit()
        search = self.event + "/find-me"
        face_id = str(self.db.scalar(select(PhotoFace.face_id).where(PhotoFace.photo_id == photo.id)))
        self.store.delete_embeddings([face_id])
        self.assertIn("index and album counts differ", self.owner.get(search).text)
        # A stale point from the same photo must not become a strong match.
        stale_id = str(uuid4())
        query = self.vector / np.linalg.norm(self.vector)
        perpendicular = query.copy()
        perpendicular[256:] *= -1
        weak = 0.37 * query + np.sqrt(1 - 0.37**2) * perpendicular
        self.store.insert_embeddings([
            (key, vector, {"event_id": self.event_id, "photo_id": photo.id, "face_id": key})
            for key, vector in [(face_id, weak), (stale_id, self.vector)]
        ])
        page = self.owner.post(search, files={"reference": self.image}).text
        self.assertIn("0 possible matches", page)
        self.assertIn("Review 1 less certain match", page)

    def test_reusable_link_and_member_permissions(self):
        token = self.issue()
        member, uid = self.join(token)
        friend, _ = self.join(token)
        self.assertIn("Summer picnic", member.get("/my-events").text)
        self.assertNotIn("Invite people", member.get(self.gallery).text)
        photo = self.upload(member)
        self.assertEqual(photo.uploaded_by_id, uid)
        url = f"/photos/{photo.id}"
        for client in (self.owner, member, friend):
            download = client.get(url + "?download=true")
            self.assertIn("attachment", download.headers["content-disposition"])
            self.assertEqual(download.content, self.image[1])
        other = self.upload(self.owner, self.create_event("Different event"))
        matches = friend.post(self.event + "/find-me", files={"reference": self.image})
        self.assertIn(url, matches.text)
        self.assertNotIn(f"/photos/{other.id}", matches.text)
        self.assertEqual(friend.get(f"/photos/{other.id}").status_code, 404)
        self.assertEqual(member.get(self.invite).status_code, 404)
        for url in (self.invite, self.invite + "/revoke", self.delete, self.event + "/reindex-faces",
                    self.event + f"/members/{uid}/remove"):
            self.assertEqual(member.post(url, data={"photo_ids": photo.id}).status_code, 404)
        self.owner.post(self.event + f"/members/{uid}/remove")
        self.assertEqual(member.get(self.gallery).status_code, 404)
        self.assertEqual(member.get(f"/photos/{photo.id}").status_code, 404)
        self.assertEqual(member.post("/join", data={"token": token}).status_code, 410)
        self.assertEqual(friend.get(self.gallery).status_code, 200)

    def test_revoke_rotation_expiry_and_pending_join(self):
        old = self.issue()
        new = self.issue()
        guest = self.browser()
        self.assertEqual(guest.post("/join", data={"token": old}).status_code, 410)
        self.assertEqual(guest.post("/join", data={"token": "wrong"}).status_code, 410)
        self.assertEqual(guest.post("/join", data={"token": new}).status_code, 303)
        self.assertEqual(guest.post("/join/confirm", data={"event_id": self.event_id}).status_code, 401)
        self.register(guest)
        self.assertEqual(guest.post("/join/confirm", data={"event_id": self.event_id + 1}).status_code, 409)
        self.owner.post(self.invite + "/revoke")
        self.assertEqual(guest.post("/join/confirm", data={"event_id": self.event_id}).status_code, 410)
        latest = self.issue()
        invite = self.db.get(EventInvite, token_hash(latest))
        # PostgreSQL now() is fixed at the start of the test transaction.
        invite.expires_at = self.db.scalar(select(func.now())) - timedelta(seconds=1)
        self.db.commit()
        self.assertEqual(guest.post("/join", data={"token": latest}).status_code, 410)
        self.assertEqual(guest.get(self.gallery).status_code, 404)

    def test_delete_checks_whole_batch_and_cleans_all_stores(self):
        first, second = self.upload(self.owner), self.upload(self.owner)
        other = self.upload(self.owner, self.create_event("Unrelated album"))
        self.assertEqual(self.owner.post(self.delete, data={"photo_ids": [first.id, other.id]}).status_code, 404)
        self.assertEqual(self.owner.post(self.delete, data={"photo_ids": first.id},
                                         headers={"Origin": "https://other.example"}).status_code, 403)
        self.assertEqual(self.store.count_faces(self.event_id), 2)
        self.assertEqual(self.owner.get(f"/photos/{first.id}").status_code, 200)
        result = self.owner.post(self.delete, data={"photo_ids": [first.id, second.id, first.id]})
        self.assertIn("deleted=2", result.headers["location"])
        for photo in [first, second]:
            self.assertFalse(self.storage.full_path(photo.storage_key).exists())
            self.assertEqual(self.owner.get(f"/photos/{photo.id}").status_code, 404)
            self.assertIsNone(self.db.scalar(select(PhotoFace).where(PhotoFace.photo_id == photo.id)))
        self.assertEqual(self.store.count_faces(self.event_id), 0)
        self.assertEqual(self.store.count_faces(other.event_id), 1)
        self.assertEqual(self.owner.get(f"/photos/{other.id}").status_code, 200)

    def test_deleted_photo_hidden_until_cleanup_can_retry(self):
        photo = self.upload(self.owner)
        with patch.object(self.store, "delete_embeddings", side_effect=VectorStoreError()), \
                self.assertLogs("app.services.photo_cleanup", "ERROR"):
            result = self.owner.post(self.delete, data={"photo_ids": photo.id})
        self.assertIn("pending_cleanup=1", result.headers["location"])
        self.assertEqual(self.owner.get(f"/photos/{photo.id}").status_code, 404)
        batch = next(b for b in self.db.scalars(select(PhotoCleanup)) if photo.storage_key in b.storage_keys)
        self.assertTrue(finish_cleanup(self.db, batch, self.storage, self.store))
        self.assertIsNone(self.db.get(PhotoCleanup, batch.id))
        self.assertEqual(self.store.count_faces(), 0)

    def test_returning_user_can_sign_in_and_keep_access_after_link_revocation(self):
        guest = self.browser()
        user = self.register(guest)
        guest.post("/auth/logout")
        token = self.issue()
        guest.post("/join", data={"token": token})
        login = guest.post("/auth/login?invite=1", data={"email": user.email, "password": "Test123!"})
        self.assertTrue(login.headers["location"].endswith("/join/confirm"))
        self.assertIn("Join event", guest.get("/join/confirm").text)
        self.assertEqual(guest.post("/join/confirm", data={"event_id": self.event_id}).status_code, 303)
        self.owner.post(self.invite + "/revoke")
        self.assertEqual(guest.get(self.gallery).status_code, 200)
        self.assertEqual(self.browser().post("/join", data={"token": token}).status_code, 410)


def tearDownModule():
    engine.dispose()
