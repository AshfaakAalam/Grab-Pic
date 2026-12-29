from urllib.parse import urlsplit

from fastapi import FastAPI, Request
from fastapi.responses import PlainTextResponse
from fastapi.staticfiles import StaticFiles

from app.core.config import BASE_DIR, get_settings
from app.errors import register_exception_handlers
from app.routes import auth, direct_uploads, events, face_search, invites, photos, recovery

app = FastAPI(title="GrabPic")
# Only packaged UI assets are public. Photos always go through event authorization.
app.mount("/ui", StaticFiles(directory=BASE_DIR / "static" / "ui"), name="ui")


@app.middleware("http")
async def protect_browser_requests(request: Request, call_next):
    # Browser form submissions carry Origin, or Referer on older clients.
    if request.method not in {"GET", "HEAD", "OPTIONS"}:
        source = request.headers.get("origin") or request.headers.get("referer", "")
        try:
            origin = urlsplit(source)
            same_origin = (origin.scheme, origin.netloc) == (request.url.scheme, request.url.netloc)
        except ValueError:
            same_origin = False
        if not same_origin:
            return PlainTextResponse("A same-origin form submission is required.", status_code=403)
    # Reject legacy multipart gallery uploads before the form parser can spool files.
    if (request.method == "POST" and request.url.path.startswith("/upload/")
            and get_settings().storage_backend == "r2"):
        return PlainTextResponse("Refresh the gallery to upload directly.", status_code=409)
    response = await call_next(request)
    if not request.url.path.startswith("/ui/"):
        response.headers["Cache-Control"] = "private, no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


app.include_router(auth.router)
app.include_router(recovery.router)
app.include_router(events.router)
app.include_router(invites.router)
app.include_router(photos.router)
app.include_router(direct_uploads.router)
app.include_router(face_search.router)

register_exception_handlers(app)
