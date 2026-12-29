"""Closed-loop Locust test, restricted to the disposable local server."""
import locust  # apply gevent patches before importing HTTP clients
import gevent
import json
import sys
from collections import deque
from time import perf_counter
from locust.env import Environment

# Fresh sessions for the same fixture account, issued outside timed requests.
params = json.load(sys.stdin)
tokens = deque(params["sessions"])
rows = []
measuring = False


class Reader(locust.HttpUser):
    host = "http://127.0.0.1:" + str(int(params["port"]))
    wait_time = locust.constant(0)

    def on_start(self):
        self.client.trust_env = False
        self.client.cookies.set("grabpic_session", tokens.popleft())

    @locust.task
    def events(self):
        with self.client.get("/my-events", catch_response=True, allow_redirects=False,
                             timeout=10) as response:
            if response.status_code != 200 or b"Benchmark Album" not in response.content:
                response.failure("Missing fixture event")


env = Environment(user_classes=[Reader])
runner = env.create_local_runner()


@env.events.request.add_listener
def record(response_time, exception, **kwargs):
    if measuring:
        rows.append((response_time, exception is None))


reports = []
for users in params["users"]:
    runner.start(users, spawn_rate=20, wait=True)
    gevent.sleep(2)
    if runner.user_count != users:
        raise RuntimeError("Incomplete ramp")
    rows.clear()
    measuring = True
    t = perf_counter()
    gevent.sleep(params["seconds"])
    elapsed = perf_counter() - t
    measuring = False
    ok = sorted(ms for ms, success in rows if success)
    if not ok or runner.user_count != users:
        raise RuntimeError("No valid load result")
    reports.append(dict(users=users, seconds=round(elapsed, 3), requests=len(rows),
                        failures=len(rows)-len(ok), successful_rps=round(len(ok)/elapsed, 2),
                        p95_ms=round(ok[(95*len(ok)-1)//100], 3)))
runner.quit()
print(json.dumps(dict(version=locust.__version__, loads=reports)))
