"""Real local HTTP benchmark against an isolated database created by run.sh."""
import argparse
from contextlib import contextmanager
from importlib.metadata import version
import json
import os
from pathlib import Path
import platform
import secrets
import socket
import subprocess
import sys
import threading
from time import perf_counter, sleep

import cv2
import httpx
import psutil
from sqlalchemy import func, select, text

from benchmarks.common import save, timings


@contextmanager
def server():
    # Bind once. Pass only this loopback socket to the single Uvicorn worker.
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        proc = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "app.main:app", "--fd", str(sock.fileno()),
             "--no-access-log", "--log-level", "warning"], pass_fds=(sock.fileno(),))
        try:
            origin = f"http://127.0.0.1:{port}"
            with httpx.Client(base_url=origin, headers={"Origin": origin},
                              trust_env=False, timeout=120) as client:
                for _ in range(300):
                    if proc.poll() is not None:
                        raise RuntimeError("Uvicorn startup failed")
                    try:
                        if client.get("/").status_code == 200:
                            break
                    except httpx.TransportError:
                        pass
                    sleep(.1)
                else:
                    raise TimeoutError("Uvicorn not ready")
                yield client, port, psutil.Process(proc.pid)
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=20)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()


@contextmanager
def resources(worker, result):
    """Measure the single app process only. CPU uses 100% per logical core."""
    stop = threading.Event()
    rss = [worker.memory_info().rss]

    def sample():
        while not stop.wait(.1):
            rss.append(worker.memory_info().rss)

    thread = threading.Thread(target=sample, daemon=True)
    thread.start()
    before = worker.cpu_times()
    start = perf_counter()
    try:
        yield
    finally:
        elapsed = perf_counter() - start
        after = worker.cpu_times()
        stop.set()
        thread.join()
        result.update(worker_peak_rss_mib=round(max(rss) / 2**20, 1),
                      worker_cpu_percent=round(100 * (after.user + after.system -
                                                      before.user - before.system) / elapsed, 1))


def upload(client, event, files, timeout=600):
    from app.db.database import SessionLocal
    from app.db.models import Photo, PhotoFace

    with SessionLocal() as db:
        previous = db.scalar(select(func.max(Photo.id))) or 0
    start = perf_counter()
    response = client.post(f"/upload/{event}", files=[("photos", f) for f in files])
    if response.status_code != 303:
        raise RuntimeError(f"Upload failed ({response.status_code})")
    ack = perf_counter() - start
    while perf_counter() - start < timeout:
        with SessionLocal() as db:
            rows = db.execute(select(Photo.id, Photo.face_status).where(
                Photo.event_id == event, Photo.id > previous).order_by(Photo.id)).all()
            if len(rows) != len(files) or any(s == "failed" for _, s in rows):
                raise RuntimeError("Missing upload or failed scan. Inspect server logs.")
            if all(s == "done" for _, s in rows):
                elapsed = perf_counter() - start
                ids = [i for i, _ in rows]
                faces = db.scalar(select(func.count()).select_from(PhotoFace).where(
                    PhotoFace.photo_id.in_(ids)))
                return dict(images=len(ids), embeddings=faces, seconds=round(elapsed, 4),
                            ack_ms=round(ack * 1000, 2), images_per_second=round(len(ids)/elapsed, 3))
        sleep(.02)
    raise TimeoutError("Indexing did not complete")


def fixture():
    from skimage.data import astronaut

    image = cv2.cvtColor(astronaut(), cv2.COLOR_RGB2BGR)

    def jpg(index):
        ok, data = cv2.imencode(".jpg", image, [cv2.IMWRITE_JPEG_QUALITY, 70 + index])
        if not ok:
            raise RuntimeError("JPEG encoding failed")
        return f"fixture{index}.jpg", data.tobytes(), "image/jpeg"

    return [jpg(i) for i in range(25)], jpg(26)


def demo(samples, seconds):
    from app.db.database import engine
    report = dict(fixture="skimage.astronaut 512x512 JPEG quality 70-94, reference 96",
                  python=platform.python_version(), packages={k: version(k) for k in (
                      "fastapi", "uvicorn", "httpx", "numpy", "sqlalchemy", "qdrant-client",
                      "insightface", "onnxruntime", "scikit-image", "psutil", "pytest-cov")})
    with engine.connect() as conn:
        report["postgres"] = conn.scalar(text("SHOW server_version"))
    files, reference = fixture()
    credentials = dict(email="benchmark@example.org", password=secrets.token_hex(6))
    with server() as (client, port, worker):
        if client.post("/auth/register", data=credentials).status_code != 303:
            raise RuntimeError("Fixture registration failed")
        created = client.post("/create-event", data={"event_name": "Benchmark Album"})
        if created.status_code != 303:
            raise RuntimeError("Fixture event missing")
        event = int(httpx.URL(created.headers["location"]).path.split("/")[-1])
        report["cold_single"] = upload(client, event, files[:1])
        print("Cold scan", report["cold_single"], flush=True)
        if report["cold_single"]["embeddings"] != 1:
            raise RuntimeError("Expected one face in public fixture")
        bulk = {}
        with resources(worker, bulk):
            bulk.update(upload(client, event, files[1:]))
        report["bulk"] = bulk
        print("Warm batch", bulk, flush=True)
        if bulk["embeddings"] != len(files) - 1:
            raise RuntimeError("Unexpected number of embeddings")
        search = {}
        with resources(worker, search):
            durations = []
            for i in range(samples + 5):
                t = perf_counter()
                r = client.post(f"/events/{event}/find-me", files={"reference": reference})
                duration = (perf_counter() - t) * 1000
                if r.status_code != 200 or b"25 possible matches" not in r.content:
                    raise RuntimeError(f"Unexpected search result ({r.status_code})")
                if i >= 5:
                    durations.append(duration)
        report["search"] = {**timings(durations), **search}
        save("demo.json", report)
        users = [1, 5, 10]
        tokens = []
        for _ in range(max(users)):
            client.cookies.clear()
            r = client.post("/auth/login", data=credentials)
            if r.status_code != 303:
                raise RuntimeError("Could not initialise load test")
            tokens.append(client.cookies["grabpic_session"])
        options = dict(port=port, users=users, seconds=seconds, sessions=tokens)
        env = os.environ.copy()
        if env.get("BENCH_LOCUST_PATH"):
            env["PYTHONPATH"] = env["BENCH_LOCUST_PATH"]
        run = subprocess.run([sys.executable, "-m", "benchmarks.load"],
                             env=env, input=json.dumps(options), text=True,
                             stdout=subprocess.PIPE, check=True, timeout=seconds*3 + 90)
        report["locust"] = json.loads(run.stdout)
        print("Load", report["locust"], flush=True)
        save("demo.json", report)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=["sample", "demo", "quality"])
    parser.add_argument("--samples", type=int, default=100)
    parser.add_argument("--seconds", type=int, default=15)
    parser.add_argument("--dataset", type=Path)
    parser.add_argument("--consent-confirmed", action="store_true")
    args = parser.parse_args()
    folder = os.environ.get("GRABPIC_BENCH_TEMP")
    if not folder or os.getenv("DATABASE_URL") != f"postgresql+psycopg:///postgres?host={folder}":
        parser.error("Use bash benchmarks/run.sh with a disposable DB")
    if args.samples < 1 or not 1 <= args.seconds <= 300:
        parser.error("Use positive samples and 1–300 seconds")
    if args.mode == "quality":
        if not args.dataset or not args.consent_confirmed:
            parser.error("Provide --dataset and confirm participant consent")
        from benchmarks.quality import evaluate
        from app.dependencies import get_vector_store
        try:
            evaluate(args.dataset)
        finally:
            # Drop the cached store while Qdrant can still release its file lock.
            get_vector_store.cache_clear()
    else:
        demo(args.samples, args.seconds)


if __name__ == "__main__":
    main()
