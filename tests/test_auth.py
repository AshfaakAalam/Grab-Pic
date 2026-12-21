"""Integration tests for a migrated PostgreSQL test database."""
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.auth import COOKIE_NAME, token_hash
from app.db.database import engine, get_db
from app.db.models import LoginSession, Photo, User
from app.dependencies import get_storage
from app.main import app
from app.services.storage import LocalStorage


class AuthTests(unittest.TestCase):
    def setUp(self):
        connection = engine.connect()
        self.addCleanup(connection.close)
        transaction = connection.begin()
        self.addCleanup(transaction.rollback)
        self.db = Session(connection, join_transaction_mode="create_savepoint", expire_on_commit=False)
        self.addCleanup(self.db.close)
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        storage = LocalStorage(Path(directory.name))
        app.dependency_overrides[get_db] = lambda: self.db
        app.dependency_overrides[get_storage] = lambda: storage
        self.addCleanup(app.dependency_overrides.pop, get_storage)
        self.addCleanup(app.dependency_overrides.pop, get_db)
        self.client = self.browser()
        self.credentials = {"email": f"{uuid4()}@example.org", "password": "A test passphrase!"}

    def browser(self):
        origin = "https://testserver"
        client = TestClient(app, base_url=origin, headers={"Origin": origin}, follow_redirects=False)
        self.addCleanup(client.close)
        return client

    def register(self):
        response = self.client.post("/auth/register", data=self.credentials)
        self.assertEqual(response.status_code, 303)
        self.assertTrue(response.headers["location"].endswith("/my-events"))
        return response

    def test_registration_and_sign_in(self):
        self.assertIn("Create account", self.client.get("/auth/register").text)
        self.assertIn("Sign in", self.client.get("/auth/login").text)
        response = self.register()
        for flag in ("httponly", "secure", "samesite=lax", "max-age=604800"):
            self.assertIn(flag, response.headers["set-cookie"].lower())
        user = self.db.scalar(select(User).where(User.email == self.credentials["email"]))
        self.assertTrue(user.password_hash.startswith("$argon2id$"))
        self.assertIn(user.email, self.client.get("/my-events").text)
        old = self.client.cookies[COOKIE_NAME]
        self.assertIsNotNone(self.db.get(LoginSession, token_hash(old)))
        self.assertEqual(self.client.post("/auth/logout").status_code, 303)
        self.assertNotIn(COOKIE_NAME, self.client.cookies)
        self.client.cookies.set(COOKIE_NAME, old)
        self.assertEqual(self.client.get("/my-events").status_code, 401)
        self.client.cookies.clear()
        self.credentials["email"] = " " + user.email.upper() + " "
        self.assertEqual(self.client.post("/auth/login", data=self.credentials).status_code, 303)
        self.assertNotEqual(self.client.cookies[COOKIE_NAME], old)
        self.assertIn(user.email, self.client.get("/my-events").text)

    def test_duplicate_and_invalid_registration(self):
        for fields in ({"email": "broken"}, {"password": "short"}, {"password": " " * 12},
                       {"password": "a" * 129}):
            result = self.client.post("/auth/register", data=self.credentials | fields)
            self.assertEqual(result.status_code, 400)
        self.register()
        other = self.browser()
        duplicate = self.credentials | {"email": self.credentials["email"].upper()}
        self.assertEqual(other.post("/auth/register", data=duplicate).status_code, 409)
        self.assertNotIn(COOKIE_NAME, other.cookies)

    def test_bad_login_and_locked_legacy_user(self):
        self.register()
        other = self.browser()
        wrong = self.credentials | {"password": "wrong password"}
        result = other.post("/auth/login", data=wrong)
        self.assertEqual(result.status_code, 401)
        self.assertNotIn(wrong["password"], result.text)
        legacy = self.credentials | {"email": f"{uuid4()}@example.org"}
        self.assertEqual(other.post("/auth/login", data=legacy).text, result.text)
        self.db.add(User(email=legacy["email"]))
        self.db.commit()
        self.assertEqual(other.post("/auth/register", data=legacy).status_code, 409)
        self.assertEqual(other.post("/auth/login", data=legacy).status_code, 401)
        self.assertNotIn(COOKIE_NAME, other.cookies)

    def test_session_rotation_and_expiry(self):
        self.register()
        first = self.client.cookies[COOKIE_NAME]
        self.client.post("/auth/login", data=self.credentials)
        self.assertIsNone(self.db.get(LoginSession, token_hash(first)))
        session = self.db.get(LoginSession, token_hash(self.client.cookies[COOKIE_NAME]))
        session.expires_at = datetime.now(timezone.utc) - timedelta(minutes=1)
        self.db.commit()
        self.assertEqual(self.client.get("/my-events").status_code, 401)
        self.assertNotIn("Sign out", self.client.get("/").text)

    def test_anonymous_and_cross_origin_requests(self):
        for path in ("/my-events", "/create-event", "/upload/1", "/events/1/find-me", "/photos/1"):
            self.assertEqual(self.client.get(path).status_code, 401)
        response = self.client.get("/my-events", headers={"Accept": "text/html"})
        self.assertEqual(response.status_code, 303)
        self.assertTrue(response.headers["location"].endswith("/auth/login"))
        for path in ("/auth/login", "/auth/register", "/auth/logout", "/create-event"):
            response = self.client.post(path, headers={"Origin": "https://elsewhere.example"})
            self.assertEqual(response.status_code, 403)

    @patch("app.routes.photos.index_photos")
    def test_gallery_upload_and_search_access(self, index_photos):
        self.register()
        result = self.client.post("/create-event", data={"event_name": "Private gathering"})
        event_id = int(result.headers["location"].split("?")[0].split("/")[-1])
        gallery = f"/upload/{event_id}"
        search = f"/events/{event_id}/find-me"
        data = b"\x89PNG\r\n\x1a\nfixture"
        upload = self.client.post(gallery, files={"photos": ("test.png", data, "image/png")})
        self.assertEqual(upload.status_code, 303)
        index_photos.assert_called_once()
        photo = self.db.scalar(select(Photo).where(Photo.event_id == event_id))
        image = f"/photos/{photo.id}"
        self.assertIn(image, self.client.get(gallery).text)
        self.assertEqual(self.client.get(image).content, data)
        self.assertEqual(self.client.get(search).status_code, 200)
        self.assertEqual(self.client.get(f"/static/uploads/{photo.storage_key}").status_code, 404)
        other = self.browser()
        credentials = self.credentials | {"email": f"{uuid4()}@example.org"}
        self.assertEqual(other.post("/auth/register", data=credentials).status_code, 303)
        self.assertNotIn("Private gathering", other.get("/my-events").text)
        for path in (gallery, search, image):
            self.assertEqual(other.get(path).status_code, 404)
        for path in (gallery, search, f"/events/{event_id}/reindex-faces"):
            self.assertEqual(other.post(path).status_code, 404)
