"""Use a disposable Redis over a private Unix socket, never the configured DB."""
import shutil
import subprocess
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import BoundedSemaphore
from unittest.mock import patch

from fastapi import HTTPException
from fastapi.testclient import TestClient
from redis import Redis
from redis.exceptions import ConnectionError as RedisConnectionError
from sqlalchemy import select

from app.core.config import Settings
from app.core.rate_limit import (
    COMPLETE, CREATE_EVENT, DELETE, FORGOT, GLOBAL, INVITE, LOGIN, PHOTO, REGISTER, RESET, UPLOAD,
    Limiter, Rule, get_limiter,
)
from app.db.models import Event
from app.main import app
from share_grabpic import demo_app

if __package__:
    from . import test_shared_events as shared
else:
    import test_shared_events as shared


class RedisFixture(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not shutil.which("redis-server"):
            raise unittest.SkipTest("Install redis-server for Redis integration tests")
        directory = tempfile.TemporaryDirectory()
        cls.addClassCleanup(directory.cleanup)
        socket = str(Path(directory.name) / "test.sock")
        server = subprocess.Popen([
            "redis-server", "--port", "0", "--unixsocket", socket,
            "--save", "", "--appendonly", "no", "--dir", directory.name,
        ], stdout=subprocess.DEVNULL)
        cls.addClassCleanup(server.wait, timeout=5)
        cls.addClassCleanup(server.terminate)
        cls.url = "unix://" + socket
        cls.redis = Redis.from_url(cls.url)
        cls.addClassCleanup(cls.redis.close)
        for _ in range(100):
            if server.poll() is not None:
                raise RuntimeError("Test Redis exited early")
            if Path(socket).exists() and cls.redis.ping():
                return
            time.sleep(0.03)
        raise RuntimeError("Test Redis did not start")

    def setUp(self):
        self.redis.flushdb()  # Only the private server created above.
        self.limiter = Limiter(self.redis)

    def enable(self):
        override = patch("app.main.get_limiter", return_value=self.limiter)
        override.start()
        self.addCleanup(override.stop)


class BucketTests(RedisFixture):
    def test_atomic_across_clients_and_isolation(self):
        other = Redis.from_url(self.url)
        self.addCleanup(other.close)
        clients = [self.limiter, Limiter(other)]

        def attempt(i):
            try:
                clients[i % 2].check(LOGIN, "email", "private@example.org")
                return 200
            except HTTPException as exc:
                return exc.status_code

        with ThreadPoolExecutor(max_workers=12) as workers:
            results = list(workers.map(attempt, range(30)))
        self.assertEqual(results.count(200), 5)
        self.assertEqual(results.count(429), 25)
        self.assertNotIn(b"private@example.org", self.redis.keys()[0])
        self.limiter.check(LOGIN, "email", "other@example.org")
        self.limiter.check(LOGIN, "ip", "private@example.org")
        self.limiter.check(FORGOT, "email", "private@example.org")

    def test_credit_refill_expiry_and_rejected_batch(self):
        rule = Rule("test", 3, 1, 1)
        self.limiter.check(rule, "user", 9, 3)
        key, = self.redis.keys()
        self.assertTrue(0 < self.redis.pttl(key) <= 3000)
        with self.assertRaises(HTTPException) as caught:
            self.limiter.check(rule, "user", 9, 2)
        self.assertEqual(caught.exception.headers["Retry-After"], "2")
        # Simulate elapsed time without slowing down the suite.
        self.redis.hincrby(key, "at", -1100)
        self.limiter.check(rule, "user", 9)
        with self.assertRaises(HTTPException):
            self.limiter.check(rule, "user", 9)

    def test_config_and_outage(self):
        settings = Settings(_env_file=None, database_url="unused", redis_url=self.url)
        get_limiter.cache_clear()
        self.addCleanup(get_limiter.cache_clear)
        with patch("app.core.rate_limit.get_settings", return_value=settings):
            limiter = get_limiter()
            self.addCleanup(limiter.consume.registered_client.close)
            limiter.check(GLOBAL, "ip", "test")
            with patch.object(limiter, "consume", side_effect=RedisConnectionError("sensitive")):
                response = TestClient(app).get("/")
                self.assertEqual(response.status_code, 503)
                self.assertEqual(response.headers["Retry-After"], "5")
                self.assertNotIn("sensitive", response.text)

    def test_global_precedes_body_parsing_and_ignores_untrusted_headers(self):
        self.enable()
        client = TestClient(app)
        self.addCleanup(client.close)
        self.assertEqual(client.get("/ui/mark.svg").status_code, 200)
        headers = {"X-Forwarded-For": "203.0.113.9", "CF-Connecting-IP": "203.0.113.9"}
        with patch("app.main.GLOBAL", Rule("test_global", 1, 1, 60)):
            self.assertEqual(client.get("/missing").status_code, 404)
            response = client.post("/auth/register", headers=headers)
            self.assertEqual(response.status_code, 429)
            self.assertGreater(int(response.headers["Retry-After"]), 0)
            self.assertIn("detail", response.json())
            html = client.get("/", headers={"Accept": "text/html"})
            self.assertEqual(html.status_code, 429)
            self.assertIn("data-retry-after", html.text)
            self.assertIn("no-store", html.headers["cache-control"])

    def test_demo_unlock(self):
        origin = "https://testserver"
        with patch("app.core.rate_limit.get_limiter", return_value=self.limiter):
            guarded = demo_app(app, origin, "private")
            client = TestClient(guarded, base_url=origin, headers={"Origin": origin})
            self.addCleanup(client.close)
            codes = [client.post("/_demo/unlock", content="wrong").status_code for _ in range(6)]
        self.assertEqual(codes, [403] * 5 + [429])


class RouteTests(RedisFixture):
    fixture = shared.SharedEventTests
    browser = fixture.browser
    register = fixture.register
    create_event = fixture.create_event
    join = fixture.join
    issue = fixture.issue

    def setUp(self):
        super().setUp()
        self.fixture.setUp(self)
        self.enable()
        self.uid = self.db.get(Event, self.event_id).user_id

    def test_auth_limits_apply_before_expensive_work(self):
        guest = self.browser()
        for path, rule in [("login", LOGIN), ("register", REGISTER),
                           ("forgot-password", FORGOT), ("reset-password", RESET)]:
            self.limiter.check(rule, "ip", "unknown", rule.capacity)
            response = guest.post("/auth/" + path, data={})
            self.assertEqual(response.status_code, 429)
            self.assertIn("retry-after", response.headers)

    def test_normalized_login_and_recovery_buckets(self):
        guest = self.browser()
        for rule in (LOGIN, FORGOT):
            self.limiter.check(rule, "email", "person@example.org", rule.capacity)
        fields = {"email": "  Person@Example.org ", "password": "Test123!"}
        with patch("app.routes.auth.password_matches") as verify:
            result = guest.post("/auth/login", data=fields)
            self.assertEqual(result.status_code, 429)
            verify.assert_not_called()
        with patch("app.routes.recovery.send_reset_email") as send:
            from app.core.config import get_settings
            app.dependency_overrides[get_settings] = lambda: Settings(
                _env_file=None, database_url="unused", smtp_host="smtp.example.org",
                smtp_from="test@example.org")
            self.assertEqual(guest.post("/auth/forgot-password", data=fields).status_code, 429)
            send.assert_not_called()

    def test_search_is_per_user_and_separate_from_page_views(self):
        guest, _ = self.join(self.issue())
        path = self.event + "/find-me"
        for _ in range(5):
            self.assertEqual(self.owner.post(path, files={"reference": self.image}).status_code, 200)
        result = self.owner.post(path, files={"reference": self.image}, headers={"Accept": "text/html"})
        self.assertEqual(result.status_code, 429)
        self.assertIn("Retry-After", result.headers)
        self.assertEqual(self.analyzer.analyze.call_count, 5)
        self.assertEqual(self.owner.get(path).status_code, 200)
        self.assertEqual(guest.post(path, files={"reference": self.image}).status_code, 200)

    def test_search_slot_and_release(self):
        path = self.event + "/find-me"
        slots = BoundedSemaphore(1)
        with patch("app.rate_limits._search_slots", slots):
            with slots:
                busy = self.owner.post(path, files={"reference": self.image})
            self.assertEqual(busy.status_code, 503)
            self.assertEqual(busy.headers["Retry-After"], "2")
            self.analyzer.analyze.assert_not_called()
            self.assertEqual(self.owner.post(path).status_code, 400)
            self.assertEqual(self.owner.post(path, files={"reference": self.image}).status_code, 200)

    def test_rescan_checks_owner_before_consuming_event_quota(self):
        guest, _ = self.join(self.issue())
        path = self.event + "/reindex-faces"
        self.assertEqual(guest.post(path).status_code, 404)
        self.assertEqual(self.owner.post(path).status_code, 303)
        self.assertEqual(self.owner.post(path).status_code, 429)
        other = self.create_event("Other")
        self.assertEqual(self.owner.post(f"/events/{other}/reindex-faces").status_code, 303)

    def test_uploads_charge_per_file_and_separate_completion(self):
        self.limiter.check(UPLOAD, "user", self.uid, UPLOAD.capacity - 1)
        files = [("photos", self.image)] * 2
        self.assertEqual(self.owner.post(self.gallery, files=files).status_code, 429)
        self.assertFalse(list(self.storage.base_dir.rglob("*.png")))
        self.limiter.check(UPLOAD, "user", self.uid)
        self.assertEqual(self.owner.post(self.event + "/uploads", json={}).status_code, 429)
        finish = self.event + "/uploads/aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa/complete"
        self.assertEqual(self.owner.post(finish).status_code, 404)  # local storage
        self.limiter.check(COMPLETE, "user", self.uid, COMPLETE.capacity - 1)
        self.assertEqual(self.owner.post(finish).status_code, 429)

    def test_user_operations_have_separate_limits(self):
        self.limiter.check(CREATE_EVENT, "user", self.uid, CREATE_EVENT.capacity)
        self.assertEqual(self.owner.post("/create-event", data={"event_name": "Test"}).status_code, 429)
        self.assertEqual(self.owner.get("/photos/1234567").status_code, 404)
        self.limiter.check(PHOTO, "user", self.uid, PHOTO.capacity - 1)
        self.assertEqual(self.owner.get("/photos/1234567").status_code, 429)
        self.limiter.check(INVITE, "user", self.uid, INVITE.capacity)
        self.assertEqual(self.owner.post(self.invite).status_code, 429)
        self.limiter.check(DELETE, "user", self.uid, DELETE.capacity)
        self.assertEqual(self.owner.post(self.delete, data={"photo_ids": 1}).status_code, 429)
