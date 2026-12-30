"""Run GrabPic on a temporary Cloudflare Quick Tunnel from your Linux laptop."""
import argparse
import hashlib
import os
import platform
import queue
import re
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent
VERSION = "2026.12.2"
# Official Cloudflare GitHub release asset digests, for installations without cloudflared.
BINARIES = {
    "x86_64": ("amd64", "758796d8fdea3c095a6899865e50a7a80b99d12d63a6e0e881ac14dcb1da51c2"),
    "aarch64": ("arm64", "4dcab96c353485a9b7f3919c2762f2875560553469460c821a696b6f16e2d947"),
}
QUICK_URL = re.compile(r"https://[a-z0-9-]+\.trycloudflare\.com(?=[\s|/]|$)")
COOKIE = "__Host-grabpic_demo"


def cloudflared():
    installed = shutil.which("cloudflared")
    if installed:
        return installed
    machine = platform.machine()
    if sys.platform != "linux" or machine not in BINARIES:
        raise SystemExit("Install cloudflared from Cloudflare for this system, then rerun.")
    arch, digest = BINARIES[machine]
    directory = Path.home() / ".cache" / "grabpic"
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    binary = directory / f"cloudflared-{VERSION}-{arch}"
    if binary.exists() and hashlib.sha256(binary.read_bytes()).hexdigest() == digest:
        return str(binary)
    print("Downloading Cloudflare's official Linux client to ~/.cache/grabpic …", flush=True)
    url = f"https://github.com/cloudflare/cloudflared/releases/download/{VERSION}/cloudflared-linux-{arch}"
    with tempfile.TemporaryDirectory(dir=directory) as folder:
        tmp = Path(folder) / "cloudflared"
        with urllib.request.urlopen(url, timeout=60) as response, tmp.open("wb") as out:
            shutil.copyfileobj(response, out)
        if hashlib.sha256(tmp.read_bytes()).hexdigest() != digest:
            raise SystemExit("cloudflared checksum mismatch. Stopping without running it.")
        tmp.chmod(0o700)
        tmp.replace(binary)
    return str(binary)


def find_url(process):
    """Drain cloudflared logs continuously without printing secrets or request URLs."""
    messages = queue.Queue()
    done = threading.Event()

    def reader():
        for line in process.stdout:
            if not done.is_set():
                messages.put(line)
        messages.put(None)

    threading.Thread(target=reader, daemon=True).start()
    deadline = time.monotonic() + 60
    url = None
    reason = "Check your internet connection and allow Cloudflare Tunnel outbound port 7844."
    try:
        while time.monotonic() < deadline:
            try:
                line = messages.get(timeout=max(0.1, deadline - time.monotonic()))
            except queue.Empty:
                break
            if line is None:
                break
            match = QUICK_URL.search(line)
            if match:
                url = match.group()
            if "registered tunnel connection" in line.lower() and url:
                return url
            if "failed to request quick tunnel" in line.lower() or "provision" in line.lower():
                reason = "Cloudflare could not issue a temporary address. Check your network and try later."
    finally:
        done.set()
    raise SystemExit("Quick Tunnel did not connect. " + reason)


def start_tunnel(binary, port, home):
    # Do not pass the app's environment, database URL or mail settings to cloudflared.
    return subprocess.Popen(
        [binary, "tunnel", "--no-autoupdate", "--metrics", "127.0.0.1:0",
         "--url", f"http://127.0.0.1:{port}"],
        env={"HOME": home, "PATH": os.environ.get("PATH", os.defpath)},
        cwd=home, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, errors="replace", start_new_session=True,
    )


def stop_tunnel(process):
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


def demo_app(app, origin, code):
    """Protect all demo routes, including registration, without changing the regular app."""
    from starlette.concurrency import run_in_threadpool
    from starlette.exceptions import HTTPException
    from starlette.requests import Request
    from app.core.rate_limit import DEMO_UNLOCK, client_ip, get_limiter
    from starlette.responses import HTMLResponse, PlainTextResponse, RedirectResponse

    ticket = secrets.token_urlsafe(32)
    headers = {"Cache-Control": "private, no-store", "X-Frame-Options": "DENY"}

    async def valid_code(request):
        if request.headers.get("origin") != origin:
            return False
        # Some proxies forward a streamed request without a Content-Length header.
        entered = bytearray()
        async for chunk in request.stream():
            if len(entered) + len(chunk) > len(code):
                return False
            entered.extend(chunk)
        return secrets.compare_digest(entered, code.encode())

    async def guarded(scope, receive, send):
        if scope["type"] != "http":
            return await app(scope, receive, send)
        request = Request(scope, receive)
        if request.headers.get("host") != origin.removeprefix("https://"):
            response = PlainTextResponse("Use the current GrabPic tunnel URL.", 400)
        elif request.url.scheme != "https":
            response = RedirectResponse(origin + request.url.path, 307) if request.method == "GET" else PlainTextResponse("HTTPS required.", 403)
        elif request.url.path == "/_demo/unlock" and request.method == "POST":
            limiter = get_limiter()
            if limiter is not None:
                try:
                    await run_in_threadpool(limiter.check, DEMO_UNLOCK, "ip", client_ip(request))
                except HTTPException as exc:
                    response = PlainTextResponse(exc.detail, exc.status_code, headers={**headers, **exc.headers})
                    return await response(scope, receive, send)
            if await valid_code(request):
                response = PlainTextResponse("OK", headers=headers)
                response.set_cookie(COOKIE, ticket, secure=True, httponly=True, samesite="lax", path="/")
            else:
                response = PlainTextResponse("Incorrect code", 403, headers=headers)
        elif secrets.compare_digest(request.cookies.get(COOKIE, "").encode(), ticket.encode()):
            return await app(scope, receive, send)
        elif request.method == "GET":
            response = HTMLResponse(GATE, headers=headers)
        else:
            response = PlainTextResponse("Open the demo URL and enter the friend code first.", 403)
        await response(scope, receive, send)

    return guarded


# A reload leaves #invite and #reset fragments in the browser, out of server logs.
GATE = """<!doctype html><html lang="en"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>GrabPic · Private demo</title>
<style>
*{box-sizing:border-box}body{margin:0;display:grid;min-height:100svh;place-items:center;
background:#faf9f4;color:#1d3029;font:16px/1.5 system-ui}main{border:1px solid #dfdfd5;
background:white;border-radius:22px;width:min(92%,420px);padding:clamp(24px,6vw,42px)}
b{font-size:21px;color:#235642;letter-spacing:-1px}h1{font:36px Georgia,serif;margin-bottom:8px}
p{color:#5d6861}button,input{display:block;width:100%;font:inherit;margin-top:10px;
border:1px solid #cdd3cb;border-radius:12px;padding:12px}button{cursor:pointer;
border:0;background:#235642;color:white;border-radius:40px;margin-top:18px;font-weight:600}
#msg{color:#933229;margin-bottom:0}#msg:empty{display:none}</style>
<main><b>GrabPic</b><h1>Private demo</h1>
<p>Enter the code your host shared with you. You can sign in or create an account next.</p>
<form id="gate" method="post"><label for="code">Friend code</label>
<input id="code" autocomplete="one-time-code" spellcheck="false" autocapitalize="none" required>
<button>Continue</button><p id="msg" role="alert"></p></form>
<noscript>Enable JavaScript to continue.</noscript></main>
<script>
document.querySelector('#gate').onsubmit=async e=>{
  e.preventDefault();
  const code=document.querySelector('#code').value.trim().toLowerCase();
  const msg=document.querySelector('#msg');
  try {
    const result=await fetch('/_demo/unlock',{method:'POST',body:code});
    if(result.ok) location.reload();
    else if(result.headers.has('Retry-After')) msg.textContent='Please try again in '+result.headers.get('Retry-After')+' seconds.';
    else msg.textContent='Check the code with your host and try again.';
  } catch {msg.textContent='Could not connect. Ask your host if the demo is still running.'}
};
</script></html>"""


def serve(process, sock, origin):
    # Set these before the first app import because get_settings is cached.
    os.environ.update(APP_BASE_URL=origin, SESSION_COOKIE_SECURE="true", SQL_ECHO="false")
    import uvicorn
    from app.main import app

    code = secrets.token_hex(6)
    server = uvicorn.Server(uvicorn.Config(
        demo_app(app, origin, code), proxy_headers=True, forwarded_allow_ips="127.0.0.1",
        ws="none", access_log=False, workers=1,
    ))

    def supervise():
        while not server.started and process.poll() is None and not server.should_exit:
            time.sleep(0.1)
        if server.started and process.poll() is None:
            print(f"\nGrabPic demo URL    {origin}\nFriend code         {code}\n"
                  "Share both privately. Press Ctrl+C to stop.\n", flush=True)
        process.wait()
        if not server.should_exit:
            print("Tunnel closed. Stopping the demo.", flush=True)
            server.should_exit = True

    threading.Thread(target=supervise, daemon=True).start()
    server.run(sockets=[sock])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="Check setup without opening a tunnel")
    args = parser.parse_args()
    os.chdir(ROOT)
    from app.core.config import Settings
    from sqlalchemy import create_engine, text

    settings = Settings()
    engine = create_engine(settings.database_url)
    try:
        with engine.connect() as db:
            db.execute(text("SELECT uploaded_by_id FROM photos LIMIT 0"))
            db.execute(text("SELECT token_hash FROM event_invites LIMIT 0"))
    except Exception:
        raise SystemExit("Check PostgreSQL, DATABASE_URL and migrations (python -m alembic current).")
    finally:
        engine.dispose()
    print("GrabPic database available.")
    binary = cloudflared()
    subprocess.run([binary, "--version"], check=True)
    if args.check:
        print("Checks passed. No tunnel opened.")
        return

    def stop(*_):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGHUP, stop)
    with socket.socket() as sock, tempfile.TemporaryDirectory() as home:
        # Reserve an unused port first so the tunnel cannot point at another app.
        sock.bind(("127.0.0.1", 0))
        print("Connecting to Cloudflare Quick Tunnel …", flush=True)
        process = start_tunnel(binary, sock.getsockname()[1], home)
        try:
            origin = find_url(process)
            serve(process, sock, origin)
        finally:
            stop_tunnel(process)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\nDemo stopped.")
    except OSError as exc:
        raise SystemExit(f"Could not start GrabPic sharing: {exc}")
