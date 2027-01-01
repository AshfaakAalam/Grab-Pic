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

from app.core.auth import COOKIE_NAME, password_hasher, token_hash
from app.core.config import Settings, get_settings
from app.db.database import engine, get_db
from app.db.models import Event, LoginSession, Photo, User
from app.dependencies import get_storage
from app.main import app
from app.services.storage import LocalStorage


class AuthTests(unittest.TestCase):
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
        storage = LocalStorage(Path(directory.name))
        app.dependency_overrides[get_db] = lambda: self.db
        app.dependency_overrides[get_storage] = lambda: storage
        self.addCleanup(app.dependency_overrides.pop, get_storage)
        self.addCleanup(app.dependency_overrides.pop, get_db)
        self.client = self.browser()
        self.credentials = {"email": f"{uuid4()}@example.org", "password": "Test123!"}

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
        for fields in ({"email": "broken"}, {"password": "a" * 7}, {"password": " " * 12},
                       {"password": "a" * 13}):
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

    def test_passwordless_owner_keeps_event_but_cannot_use_old_session_or_reset_link(self):
        self.configure_mail()
        self.register()
        guest = self.browser()
        token = self.request_link(guest)
        user = self.db.scalar(select(User).where(User.email == self.credentials["email"]))
        event = Event(user_id=user.id, name="Archived gathering")
        self.db.add(event)
        user.password_hash = None
        self.db.commit()

        self.assertEqual(self.client.get("/my-events").status_code, 401)
        self.assertEqual(self.client.get(f"/upload/{event.id}").status_code, 401)
        fields = {"token": token, "password": "NewTest1234!", "confirm_password": "NewTest1234!"}
        self.assertEqual(guest.post("/auth/reset-password", data=fields).status_code, 400)
        self.db.refresh(user)
        self.db.refresh(event)
        self.assertIsNone(user.password_hash)
        self.assertEqual(event.user_id, user.id)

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

    def configure_mail(self, host="smtp.example.org"):
        settings = Settings(
            database_url="postgresql+psycopg:///unused", app_base_url="https://photos.example.org",
            smtp_host=host, smtp_port=587, smtp_from="grabpic@example.org",
            smtp_username="", smtp_password="", _env_file=None,
        )
        app.dependency_overrides[get_settings] = lambda: settings
        self.addCleanup(app.dependency_overrides.pop, get_settings)

    def request_link(self, client):
        with patch("app.routes.recovery.send_reset_email") as send:
            response = client.post("/auth/forgot-password", data={"email": self.credentials["email"]})
            self.assertEqual(response.status_code, 200)
            send.assert_called_once()
            token = send.call_args.args[2]
            self.assertNotIn(token, response.text)
            return token

    def test_reset_changes_password_once_and_revokes_all_sessions(self):
        self.configure_mail()
        self.register()
        second = self.browser()
        self.assertEqual(second.post("/auth/login", data=self.credentials).status_code, 303)
        guest = self.browser()
        self.assertIn("Forgot password?", guest.get("/auth/login").text)
        token = self.request_link(guest)
        user = self.db.scalar(select(User).where(User.email == self.credentials["email"]))
        self.assertEqual(user.reset_token_hash, token_hash(token))
        fields = {"token": token, "password": "NewTest1234!", "confirm_password": "different"}
        path = "/auth/reset-password"
        self.assertEqual(guest.post(path, data=fields).status_code, 400)
        self.assertEqual(guest.post(path, data=fields | {"password": "a" * 7}).status_code, 400)
        fields["confirm_password"] = fields["password"]
        self.assertEqual(guest.post(path, data=fields, headers={"Origin": "https://other.org"}).status_code, 403)
        self.assertEqual(self.client.get("/my-events").status_code, 200)
        response = guest.post(path, data=fields)
        self.assertEqual(response.status_code, 303)
        self.assertTrue(response.headers["location"].endswith("/auth/reset-complete"))
        self.assertIsNone(user.reset_token_hash)
        for client in (second, self.client, guest):
            self.assertEqual(client.get("/my-events").status_code, 401)
        self.assertEqual(guest.post(path, data=fields).status_code, 400)
        self.assertEqual(guest.post("/auth/login", data=self.credentials).status_code, 401)
        updated = self.credentials | {"password": fields["password"]}
        self.assertEqual(guest.post("/auth/login", data=updated).status_code, 303)

    @patch("app.routes.recovery.send_reset_email")
    def test_reset_generic_response_and_cooldown(self, send):
        self.configure_mail()
        self.register()
        guest = self.browser()
        locked = f"{uuid4()}@example.org"
        self.db.add(User(email=locked))
        self.db.commit()
        responses = []
        for address in (locked, f"{uuid4()}@example.org", self.credentials["email"].upper(),
                        self.credentials["email"]):
            response = guest.post("/auth/forgot-password", data={"email": address})
            self.assertEqual(response.status_code, 200)
            responses.append(response.text)
        self.assertEqual(len(set(responses)), 1)
        send.assert_called_once()
        self.assertEqual(send.call_args.args[1], self.credentials["email"])

    def test_reset_rejects_replaced_expired_and_invalid_tokens(self):
        self.configure_mail()
        self.register()
        guest = self.browser()
        first = self.request_link(guest)
        user = self.db.scalar(select(User).where(User.email == self.credentials["email"]))
        user.reset_requested_at = datetime.now(timezone.utc) - timedelta(minutes=2)
        self.db.commit()
        second = self.request_link(guest)
        self.assertNotEqual(first, second)
        for token in (first, "invalid", "", second):
            if token == second:
                user.reset_requested_at = datetime.now(timezone.utc) - timedelta(minutes=31)
                self.db.commit()
            data = {"token": token, "password": "NewTest1234!", "confirm_password": "NewTest1234!"}
            response = guest.post("/auth/reset-password", data=data)
            self.assertEqual(response.status_code, 400)
            self.assertIn("Link unavailable", response.text)
        self.assertEqual(self.client.get("/my-events").status_code, 200)

    def test_reset_requires_mail_configuration(self):
        self.configure_mail(host="")
        result = self.client.post("/auth/forgot-password", data={"email": self.credentials["email"]})
        self.assertEqual(result.status_code, 503)
        self.assertIn("unavailable", result.text)

    @patch("app.services.reset_email.smtplib.SMTP")
    def test_reset_email_uses_configured_origin_and_tls(self, smtp):
        self.configure_mail()
        self.register()
        response = self.browser().post("/auth/forgot-password", data={"email": self.credentials["email"]})
        self.assertEqual(response.status_code, 200)
        client = smtp.return_value
        client.starttls.assert_called_once()
        message = client.send_message.call_args.args[0]
        self.assertEqual(str(message["To"]), self.credentials["email"])
        self.assertIn("https://photos.example.org/auth/reset-password#", message.get_content())
        self.assertNotIn("testserver", message.get_content())

    @patch("app.services.reset_email.smtplib.SMTP", side_effect=OSError("private error data"))
    def test_reset_delivery_failure_logs_no_address_or_exception_text(self, smtp):
        self.configure_mail()
        self.register()
        with self.assertLogs("app.services.reset_email", level="ERROR") as logs:
            result = self.browser().post("/auth/forgot-password", data={"email": self.credentials["email"]})
        self.assertEqual(result.status_code, 200)
        self.assertNotIn("private error data", str(logs.output))
        self.assertNotIn(self.credentials["email"], str(logs.output))
        self.assertIn("Check your email", result.text)

    def test_existing_long_password_still_works(self):
        credentials = self.credentials | {"password": "Existing long password"}
        self.db.add(User(email=credentials["email"], password_hash=password_hasher.hash(credentials["password"])))
        self.db.commit()
        self.assertEqual(self.client.post("/auth/login", data=credentials).status_code, 303)
