# GrabPic (FastAPI + PostgreSQL)

Create events and upload photos to them. Metadata lives in PostgreSQL;
image files live in `static/uploads/` (to be replaced by S3/MinIO later).

## Upgrade an existing installation

This update targets the face-search checkout at `d91ebbc`. Back up your
database and code before merging the changed files into your project root.
Keep your current `.env`, `static/uploads` and Qdrant data. Stop the server,
activate the existing virtual environment and run from the project root.

```bash
python -m pip install -r requirements.txt
python -m alembic current
python -m alembic upgrade head
python -m uvicorn app.main:app --reload
```

The supplied migration goes from `383807d956ef` to `a90461b82ced`.
If already at that head, the upgrade is a no-op. If your local branch has
its own authentication migration, reconcile the histories before applying
this update. Do not generate another revision or stamp a different schema.
The existing Cloud revision includes two unused invitation tables for schema
compatibility. This version exposes only owner access. Downgrading that
revision deletes password hashes, sessions and those invitation tables.

Open http://127.0.0.1:8000/auth/register to create an account. Use a password
of 12 to 128 characters. Registration signs you in. Use **Sign out**, then
http://127.0.0.1:8000/auth/login to sign back in. New accounts start with
empty galleries. No application signing key is required.

### Access events from the old demo account

Old users keep their events. They cannot sign in until a trusted local
administrator sets a password. To keep using your old demo account, run
this once after the upgrade, replacing the address if you previously set
`DEFAULT_USER_EMAIL`. Use the old address on the sign-in page.

```bash
python -m app.set_legacy_password demo@example.com
```

The command prompts privately and only works on an existing user with a
null password hash. It cannot reset passwords or transfer events. Avoid
creating a new account with the old email address.

### Security and testing

Passwords use Argon2id. A random HttpOnly, SameSite=Lax cookie identifies a
seven-day database session. Only its digest is stored. Sign-out revokes it.
HTTPS requests set Secure automatically. Set `SESSION_COOKIE_SECURE=true`
in HTTPS deployments and configure trusted proxy forwarding for the public
scheme and host. Browser POSTs need a matching Origin or Referer. For
scripted form requests send an Origin matching the server URL and keep cookies.
Serve photos through FastAPI. Never expose the upload directory via a proxy.
Add login throttling before public deployment. Email verification and
password recovery are outside this release.

To test, point `DATABASE_URL` at a separate PostgreSQL test database.
The suite uses transaction rollback and temporary uploads. It mocks face
indexing and checks access to search, without downloading models.

```bash
python -m pip install httpx
python -m alembic upgrade head
python -m unittest discover -s tests -p test_auth.py -v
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
