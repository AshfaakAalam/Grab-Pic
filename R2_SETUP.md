# Store GrabPic photos in private Cloudflare R2

GrabPic uses local storage by default. With R2 enabled, browsers upload and
download gallery photos directly from a private bucket. PostgreSQL, Qdrant
and InsightFace still run on the GrabPic host.

**Privacy:** The server reads each image to scan faces. Anyone with sufficient
bucket permissions can also read the originals. Tell participants where their
photos and face embeddings are stored and obtain their consent.

## 1. Prepare the project

Run all commands from the repository root. Stop Uvicorn, Quick Tunnel and
indexing tasks. Back up PostgreSQL, the upload directory, Qdrant, the current
code and your existing `.env`. Protect the backups and keep them outside Git.
For a new installation, [configure GrabPic](README.md#fresh-installation) and set `DATABASE_URL`
in `.env` first.

Activate your virtual environment and run the following commands.

```bash
source .venv/bin/activate  # Use venv/bin/activate if your environment is named venv.
python -m pip install -r requirements.txt
python -m alembic current
python -m alembic upgrade head
python -m app.r2_migrate plan
```

Revision `e9e8f16b2d37` follows `cfd74624a5bc` and adds `pending_uploads`.
The schema change preserves photo keys, event membership, face IDs and
Qdrant vectors. The plan prints the number and size of local photos without
writing to R2. If earlier deletions failed, run
`python -m app.services.photo_cleanup` with the original storage settings
before switching backends.

## 2. Activate R2 and review costs

Open **Storage & databases → R2 → Overview** in the
[Cloudflare dashboard](https://dash.cloudflare.com/). Review the subscription
terms and payment details before activating R2. Choose **Standard** storage
and copy your Cloudflare **Account ID**. The wizard uses the default global
R2 endpoint. Buckets with jurisdiction-specific endpoints require a different
configuration.

Check [current R2 pricing](https://developers.cloudflare.com/r2/pricing/).
The monthly Standard free allowance covers 10 GB-month of storage, one
million Class A operations and ten million Class B operations across the
account. Internet egress is free. Usage above the allowance can incur charges.
One photo can require several operations, including upload, validation, copy,
cleanup and scanning. Gallery views and rescans add reads.

`R2_BUDGET_BYTES=8000000000` limits the gallery to 8 GB by default. Upload
reservations count gallery records and active reservations. Migration checks
the total gallery size. **This setting cannot cap your Cloudflare bill.**
Temporary objects, retries, other buckets and request charges can add to
usage. Monitor the dashboard, restrict invitations to trusted participants
and add rate limits and per-user quotas before a public deployment.

## 3. Connect a private bucket

Choose either the wizard or manual setup. Keep public access through
`r2.dev` and public custom domains disabled. Never put keys in commands,
screenshots, chat or version control.

### Option A. Create a bucket with the wizard

1. In **R2 → Overview → Manage R2 API Tokens**, create a short-lived
   **Admin Read & Write** token. It can manage all buckets in the account.
   The wizard uses it in memory to create the bucket and set CORS and
   lifecycle rules.
2. Run the wizard and enter your Account ID and a new bucket name such as
   `grabpic-private`. The wizard refuses to overwrite an existing bucket.

   ```bash
   python -m app.r2_setup
   ```

3. At the hidden prompts, enter the temporary token's **Access Key ID**
   and **Secret Access Key**. Both come from the R2 token creation screen.
   The Account ID and the API token value are separate fields.
4. When prompted, **revoke the admin token** in the dashboard. Revoke it
   even if setup fails. Create a different **Object Read & Write** token
   restricted to the new bucket. Enter this second key pair at the next
   prompts. Only the bucket-scoped credentials are saved.
5. The wizard checks CORS, a signed upload, image headers, a server-side
   copy, a signed download, scanner access and deletion with a test image.
   After these checks pass, it writes the R2 settings and
   `STORAGE_BACKEND=r2` to `.env`, preserving database and SMTP settings.
   Keep the file private.

The wizard allows localhost and 127.0.0.1 on port 8000. It expires objects
under `grabpic/incoming/` after one day and aborts incomplete multipart
uploads after seven days. If setup stops after bucket creation, check the
settings below and resume with `python -m app.r2_setup --connect`. To test
a configured bucket again, run `python -m app.r2_setup --check`.

### Option B. Configure the bucket in the dashboard

Create a dedicated private Standard bucket. Add this CORS policy in the
bucket settings. For a phone demo, include the exact HTTPS tunnel origin
in `AllowedOrigins` as well.

```json
[
  {
    "AllowedOrigins": ["http://127.0.0.1:8000", "http://localhost:8000"],
    "AllowedMethods": ["PUT", "GET", "HEAD"],
    "AllowedHeaders": ["Content-Type", "If-None-Match"],
    "MaxAgeSeconds": 300
  }
]
```

Under **Object Lifecycle**, expire objects after one day **only** under
`grabpic/incoming/`. Keep `grabpic/events/` and `grabpic/legacy/` free of
expiration rules. Set incomplete multipart uploads to abort after seven
days. Confirm public access is off. Create an **Object Read & Write** token
restricted to this bucket and run the connection wizard.

```bash
python -m app.r2_setup --connect
```

This path requires only the bucket-scoped key pair. Maintain manual CORS
rules in the dashboard. The wizard refuses to overwrite unmanaged rules.

## 4. Migrate existing photos

Keep the server stopped. Check the database, `UPLOAD_DIR` and available
capacity before copying. Skip the copy and verification steps for an empty
gallery.

```bash
python -m app.r2_migrate plan
python -m app.r2_migrate copy
python -m app.r2_migrate verify
python -m uvicorn app.main:app --reload
```

The copy step checks each local image's size and format. It avoids
overwriting existing R2 objects and compares the downloaded bytes with the
original before committing the new `storage_key` for that photo. Resolve any
error and rerun `copy` to resume. R2 mode can read a mix of local and remote
keys. The `grabpic/legacy/` prefix identifies migrated files from any account.
Photo IDs and face mappings stay intact, so a rescan is usually unnecessary.

Test existing galleries, downloads, a new upload and selfie search as both
an owner and a member. Test deletion with a disposable photo. In the
browser's Network panel, look for two small application POSTs around a PUT
to `cloudflarestorage.com`. For an R2 photo, `/photos/{id}` checks access
and returns a 307 redirect. Treat signed URLs as secrets.

### Optional permanent cleanup

After checking your backups and testing the app, stop the server again.
The following command compares each migrated file with R2 again and
permanently removes only matching local copies. It leaves unrelated files
and backups in place.

```bash
python -m app.r2_migrate prune --delete-verified-local-copies
```

**Rollback:** Local mode cannot read R2 keys. Preserve new uploads and any
other changes made since the backup before restoring the matching database,
local uploads and Qdrant backup. The Alembic downgrade blocks while remote
photo references remain.

## 5. Test on a phone with Quick Tunnel

Quick Tunnel exposes FastAPI. R2 separately checks the browser origin for
direct uploads. Start the tunnel, then use the exact HTTPS origin in a
second terminal. Omit invite paths, query strings and tokens.

```bash
python -m app.r2_setup --update-cors --origin https://YOUR-SUBDOMAIN.trycloudflare.com
```

For wizard-managed CORS, this command requires a fresh temporary admin key.
Revoke it after use. It replaces the list with both local origins and the
origins provided on the command line. Repeat `--origin` to keep multiple
origins. For manual CORS, update the dashboard instead. The tunnel hostname
can change on restart. Remove old origins and avoid wildcards.

## 6. Understand the data flow

```text
Browser → FastAPI checks session and event access → signed PUT (5 minutes)
Browser → private R2 incoming object
Browser → FastAPI checks membership and upload ticket again
        → checks size, content type and file signature with a range read
        → copies the R2 object to a server-controlled key
        → commits the photo record in PostgreSQL
        → background task reads R2 image → InsightFace → Qdrant

Viewer → FastAPI checks event access → signed GET (60 seconds) → private R2
Owner deletes photos → database transaction → cleanup job → storage and Qdrant
```

- PostgreSQL stores metadata and a stable `r2://bucket/grabpic/...` key.
  Anyone holding a signed link can use it until expiry, even after losing
  membership. Previously downloaded copies remain with their recipients.
- File type checks leave original metadata such as EXIF intact. The scanner
  loads the image into memory. Search selfies still reach FastAPI as
  multipart uploads and the parser may use temporary files. Qdrant stores
  face embeddings for indexed gallery photos.
- Direct transfers reduce gallery traffic through FastAPI. The server still
  handles authorization, image validation, scanning and face search.
  Measure performance on your own network with representative images.

## 7. Maintenance and tests

- Run `python -m app.r2_migrate sweep` periodically to clean up expired
  reservations, temporary uploads and uncommitted copies.
- To retry failed deletions, stop the app if using embedded Qdrant, then
  run `python -m app.services.photo_cleanup`. Verify the configured database
  and bucket before either maintenance command.
- For automated tests, use a separate migrated PostgreSQL test database and
  `STORAGE_BACKEND=local`. Install `requirements-test.txt` alongside the
  runtime dependencies and run `python -m pytest tests -q`. The R2 tests
  use Moto to simulate object storage.

## Cloudflare references

[R2 activation](https://developers.cloudflare.com/r2/get-started/) ·
[R2 credentials](https://developers.cloudflare.com/r2/api/tokens/) ·
[CORS](https://developers.cloudflare.com/r2/buckets/cors/) ·
[Presigned URLs](https://developers.cloudflare.com/r2/api/s3/presigned-urls/)
