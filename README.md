# GrabPic

A shared event photo album built with FastAPI, PostgreSQL, InsightFace and
Qdrant. Store gallery images in a private Cloudflare R2 bucket or on local
disk. Only UI files under `static/ui/` are publicly mounted.

## Private Cloudflare R2 storage

Follow the [R2 setup and migration guide](R2_SETUP.md) for the current
release. The default remains local until the R2 wizard verifies access.
Stop the app, back up your database and uploads, install the updated
requirements, then apply the included Alembic revision `e9e8f16b2d37`.
Use `python -m app.r2_setup` to configure a new private bucket after
activating R2. Run `python -m app.r2_migrate plan` before copying data.

In R2 mode browsers upload directly and follow short-lived signed links
after membership checks. PostgreSQL holds stable object references. The
face scanner still needs read access to each image. Local deletion after
migration requires a separate verified prune command. Review Cloudflare
billing and participant consent before activation.

## Benchmarks

[Reproduce the tests](benchmarks/README.md) · [Sample report and charts](benchmarks/RESULTS.md)

On a shared Linux CPU runner with a two-core quota and one Uvicorn worker,
25 application tests passed with **84.66% statement coverage**. The table
summarises one controlled run on commit `ebbc6b1`.

| Workload | Measured result |
| --- | --- |
| 100 warm owner searches over 25 JPEG variants of one public portrait | 1.54 s median, 2.10 s p95 over local HTTP |
| Warm batch of 24 images from upload through indexing | 0.596 images/s |
| Embedded Qdrant with 10,000 synthetic points, 8,000 in the selected event | 163.06 ms p95 over 100 queries |
| Locust, authenticated GET /my-events, 10 concurrent sessions for 15 s | 100.05 successful requests/s, 0 failures in 1,501 requests |

The load test covers the event list. Face search was measured separately.
The fixture measures performance only. Use the private labelled evaluation
before reporting precision, recall, F1 or a tuned threshold.

## Upgrade an existing installation

Stop the server and back up the current source, PostgreSQL database, uploads
and Qdrant data. Keep your existing `.env`. After updating the source, activate
your virtual environment and run these commands from the repository root.
For a new database, see [Fresh installation](#fresh-installation).

```bash
python -m pip install -r requirements.txt
python -m alembic current
python -m alembic upgrade head
python -m uvicorn app.main:app --reload
```

Revision `cfd74624a5bc` assigns earlier uploads to event owners and adds a
cleanup table. Revision `e9e8f16b2d37` adds upload reservations. If your
migration history differs, reconcile it before upgrading. Do not stamp
over an unknown schema.

Open http://127.0.0.1:8000/auth/register to create an account. New passwords
are 8–12 characters. Registration signs you in. Returning users can open
http://127.0.0.1:8000/auth/login.

## Sharing an event

1. Open an event in **My events**. Choose **Invite people → Create invite link**
   and copy the complete link, including the part after `#`, before leaving the page.
2. Invitees open the link with JavaScript enabled, sign in or register, then
   confirm **Join event**. If interrupted for over 30 minutes, reopen the link.
   The event appears in each member's **My events**.
3. Members can view, upload and download all photos in the event. **My uploads**
   shows files added by the current account. **Find my photos** searches just
   this event using a single-face selfie. The selfie does not enter the gallery
   or vector index. A match is a suggestion, not proof of identity.
4. Owners can replace or turn off the reusable seven-day link. Existing
   members keep access until removed. Removing a person also disables the link
   to prevent immediate rejoining. Their contributions stay in the event.

**Sharing across devices.** A link with localhost or 127.0.0.1 opens only
on the server machine. For remote guests, deploy GrabPic at a reachable
HTTPS origin, set `APP_BASE_URL` to that origin, set `SESSION_COOKIE_SECURE=true`,
restart, and generate a new link. During local development, links use the
address in the browser if the configured origin is loopback. Use separate
browser profiles to test an owner and a guest locally. Share the link only
with trusted people. Anyone who receives it can join while it is active.
Use photos with permission and tell guests about face indexing and downloads.

## Photo deletion and recovery from cleanup failures

Only the owner can use **Select → Delete**. Check up to 500 images, then
confirm permanent deletion. Removing a selection deletes the database rows
and prevents further access through the app. Copies people already downloaded
are outside the app's control.

GrabPic records pending storage keys and vector IDs in the same transaction.
It then attempts local or R2 deletion and Qdrant cleanup. If cleanup fails or
the server stops mid-operation, fix storage access, stop the server if using
embedded Qdrant, then run the following from the same environment.

```bash
python -m app.services.photo_cleanup
```

The command only retries already committed deletions. Drain the queue before
downgrading. Downgrading past
`cfd74624a5bc` drops uploader attribution and pending cleanup records.

### Forgot password

Add these settings to your existing `.env`. For example, Gmail users with
two-step verification and app passwords enabled can use the following settings.
Replace the address and app password with your own values. Keep secrets out of Git.

```dotenv
APP_BASE_URL=http://127.0.0.1:8000
SMTP_HOST=smtp.gmail.com
SMTP_PORT=587
SMTP_USERNAME=your-address@gmail.com
SMTP_PASSWORD=your-app-password
SMTP_FROM=your-address@gmail.com
```

Use the SMTP credentials and verified sender from your provider. Port 465 uses
implicit TLS. Port 587 uses STARTTLS. Set `APP_BASE_URL` to the trusted HTTPS
origin in deployment. Localhost links work only on the machine running GrabPic.
Keep email link tracking off so that the URL fragment reaches the browser.

For a local test inbox, run Mailpit with Docker on your development machine.

```bash
docker run --rm -p 127.0.0.1:1025:1025 -p 127.0.0.1:8025:8025 axllent/mailpit
```

Use the following settings **instead** of the Gmail example, then check
http://127.0.0.1:8025 for test emails. Keep this test inbox private.

```dotenv
APP_BASE_URL=http://127.0.0.1:8000
SMTP_HOST=127.0.0.1
SMTP_PORT=1025
SMTP_USERNAME=
SMTP_PASSWORD=
SMTP_FROM=grabpic@example.org
```

Restart with `python -m uvicorn app.main:app --reload`. Open **Sign in → Forgot
password?**, enter your registered email and open the link in a browser with
JavaScript enabled. Use the latest link within 30 minutes. It works once.
A successful reset revokes every active session for that user.

The server stores only a digest of the reset token. It accepts at most one
request per eligible account per minute. Unknown and passwordless accounts get
the same response without an email. Missing mail settings return a service
unavailable message. Delivery runs in the background. A disconnect during authentication triggers
one reconnect before submission. For smtp.gmail.com on port 587, the second
attempt uses implicit TLS on port 465. No message is automatically resubmitted.
If delivery fails, check the server log for the error type and retry after one
minute. The application never prints reset links.

### Retired demo accounts

Pre-authentication accounts with a null password hash retain their email and
ownership of existing events. They cannot sign in, use old sessions, reset a
password or be activated through registration. Their photos and face vectors
remain in place. Accounts that already have a password are unaffected.

### Security and testing

Passwords use Argon2id. A random HttpOnly, SameSite=Lax cookie identifies a
seven-day database session. Only its digest is stored. Sign-out revokes it.
HTTPS requests set Secure automatically. Set `SESSION_COOKIE_SECURE=true`
in HTTPS deployments and configure trusted proxy forwarding for the public
scheme and host. Browser POSTs need a matching Origin or Referer. For
scripted form requests send an Origin matching the server URL and keep cookies.
Authorize photo access through FastAPI. Keep R2 private and never expose the upload directory via a proxy.
Add login and per-IP request throttling before public deployment. Registration
does not yet verify email ownership.

To test, point `DATABASE_URL` at a separate PostgreSQL test database.
The suite uses transaction rollback and temporary uploads. It mocks face
indexing and checks access to search, without downloading models.

```bash
python -m pip install -r requirements-test.txt
export STORAGE_BACKEND=local
python -m alembic upgrade head
python -m unittest discover -s tests -v
```

## Fresh installation

### 1. Create the PostgreSQL database

Install PostgreSQL first if needed:

```bash
# Ubuntu/Debian
sudo apt install postgresql
# macOS (Homebrew)
brew install postgresql@16 && brew services start postgresql@16
# Windows: use the installer from postgresql.org
```

Open a `psql` shell as the superuser (`sudo -u postgres psql` on Linux, `psql postgres` on macOS, `psql -U postgres` on Windows) and run:

```sql
CREATE USER event_app WITH PASSWORD 'choose-a-strong-password';
CREATE DATABASE event_photo_app OWNER event_app;
\q
```

Check the login works:

```bash
psql "postgresql://event_app:choose-a-strong-password@localhost:5432/event_photo_app" -c "SELECT 1;"
```

### 2. Install dependencies

```bash
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements.txt
```

### 3. Configure `.env`

```bash
cp .env.example .env
```

Edit `DATABASE_URL` with your real password. If the password contains special
characters (`@ : / %`), URL-encode them.

### 4. Apply the included migrations and run

```bash
python -m alembic upgrade head
python -m uvicorn app.main:app --reload
```

Open http://127.0.0.1:8000 and choose **Create account**.

## UI assets

DM Sans, Fraunces and Caveat are bundled locally via Fontsource. Their SIL
Open Font Licenses are in `static/ui/`. The cover photos are generated
illustrations of events, separate from real user galleries.
