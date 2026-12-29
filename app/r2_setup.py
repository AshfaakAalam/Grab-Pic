"""Local wizard for a dedicated private Cloudflare R2 Standard bucket."""
import argparse
import base64
from getpass import getpass
import os
from pathlib import Path
import re
import tempfile
from uuid import uuid4

from botocore.exceptions import BotoCoreError, ClientError
from dotenv import dotenv_values, set_key
from pydantic import HttpUrl, SecretStr
import requests

from app.core.config import BASE_DIR, Settings, get_settings
from app.db.models import PendingUpload
from app.services.r2 import R2Storage, TEMP_PREFIX, client_for, destination, incoming

LOCAL = ["http://127.0.0.1:8000", "http://localhost:8000"]
RULE = "GrabPicDirectUpload"
PROBE = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=")


def origins(extra):
    result = LOCAL.copy()
    for value in extra:
        if "*" in value:
            raise ValueError("Use the exact app origin, without wildcards")
        url = Settings.validate_origin(HttpUrl(value))
        origin = str(url).rstrip("/")
        if origin not in result:
            result.append(origin)
    return result


def configure(admin, bucket, allowed, create):
    if create:
        # Only ever configure a new bucket or one explicitly selected in --update-cors.
        try:
            admin.head_bucket(Bucket=bucket)
        except ClientError as exc:
            if exc.response["ResponseMetadata"]["HTTPStatusCode"] != 404:
                raise
        else:
            raise ValueError("Bucket already exists. Choose a new name or use --update-cors on your dedicated bucket.")
        admin.create_bucket(Bucket=bucket)
    try:
        existing = admin.get_bucket_cors(Bucket=bucket)["CORSRules"]
    except ClientError as exc:
        if exc.response["Error"]["Code"] not in ("NoSuchCORSConfiguration", "NoSuchCORS"):
            raise
        existing = []
    if any(r.get("ID") != RULE for r in existing):
        raise ValueError("Unmanaged CORS rules found. Merge the GrabPic origins manually.")
    admin.put_bucket_cors(Bucket=bucket, CORSConfiguration={"CORSRules": [{
        "ID": RULE, "AllowedOrigins": allowed, "AllowedMethods": ["PUT", "GET", "HEAD"],
        "AllowedHeaders": ["Content-Type", "If-None-Match"], "MaxAgeSeconds": 300,
    }]})
    if create:
        admin.put_bucket_lifecycle_configuration(Bucket=bucket, LifecycleConfiguration={"Rules": [
            {"ID": "ExpireUnfinishedUploads", "Status": "Enabled",
             "Filter": {"Prefix": TEMP_PREFIX}, "Expiration": {"Days": 1}},
            {"ID": "AbortMultipart", "Status": "Enabled", "Filter": {"Prefix": ""},
             "AbortIncompleteMultipartUpload": {"DaysAfterInitiation": 7}},
        ]})


def probe(storage, allowed):
    """Use only a tiny generated test object. Never print a signed URL."""
    ticket = PendingUpload(id=uuid4(), event_id=0, file_size=len(PROBE), content_type="image/png")
    url = storage.presign_upload(ticket)
    with requests.Session() as http:
        http.trust_env = False
        for origin in allowed:
            preflight = http.options(url, headers={
                "Origin": origin, "Access-Control-Request-Method": "PUT",
                "Access-Control-Request-Headers": "content-type,if-none-match",
            }, timeout=15, allow_redirects=False)
            headers = preflight.headers
            if (not 200 <= preflight.status_code < 300 or headers.get("Access-Control-Allow-Origin") != origin
                    or "PUT" not in headers.get("Access-Control-Allow-Methods", "")
                    or not {"content-type", "if-none-match"}.issubset(
                        h.strip().lower() for h in headers.get("Access-Control-Allow-Headers", "").split(","))):
                raise ValueError(f"CORS preflight failed for {origin}. Check the bucket and retry after propagation.")
        try:
            put = http.put(url, headers={"Origin": allowed[0], "Content-Type": "image/png",
                                         "If-None-Match": "*"}, data=PROBE, timeout=30, allow_redirects=False)
            if not 200 <= put.status_code < 300 or put.headers.get("Access-Control-Allow-Origin") != allowed[0]:
                raise ValueError(f"Presigned upload or CORS failed (HTTP {put.status_code}).")
            key = storage.promote(ticket)
            get = http.get(storage.link(key, None), timeout=30, allow_redirects=False)
            if get.status_code != 200 or get.content != PROBE or storage.read(key) != PROBE:
                raise ValueError("Read verification failed")
        finally:
            for obj in (incoming(ticket), destination(ticket)):
                storage.remove(storage.prefix + obj)
    print("Private upload, CORS, copy, signed read, scanner read and cleanup succeeded.")


def write_env(path: Path, values):
    if not path.is_file() or path.is_symlink():
        raise ValueError("Create a regular project .env with your existing DATABASE_URL first.")
    # Atomic replacement leaves the original file intact on configuration errors.
    with tempfile.TemporaryDirectory(dir=path.parent) as folder:
        tmp = Path(folder) / "config"
        tmp.write_bytes(path.read_bytes())
        for key, value in values.items():
            set_key(str(tmp), key, value, quote_mode="always")
        tmp.chmod(0o600)
        if any(dotenv_values(tmp).get(k) != v for k, v in values.items()):
            raise ValueError("Failed to verify the .env update")
        os.replace(tmp, path)


def credentials(label):
    print(label)
    access = getpass("Access Key ID (hidden): ").strip()
    secret = getpass("Secret Access Key (hidden): ").strip()
    if not access or not secret or any(c.isspace() for c in access + secret):
        raise ValueError("Invalid R2 credentials")
    return access, secret


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--check", action="store_true", help="Test the current R2 configuration")
    modes.add_argument("--update-cors", action="store_true", help="Replace GrabPic origins on the configured bucket")
    modes.add_argument("--connect", action="store_true", help="Connect an already configured private bucket")
    parser.add_argument("--origin", action="append", default=[], help="Extra trusted HTTPS origin, repeat as needed")
    args = parser.parse_args()
    allowed = origins(args.origin)
    path = BASE_DIR / ".env"
    settings = get_settings()
    if args.check:
        probe(R2Storage(settings), allowed)
        return
    if args.update_cors:
        storage = R2Storage(settings)
        account, bucket = settings.r2_account_id, settings.r2_bucket
    else:
        if settings.storage_backend == "r2":
            raise ValueError("R2 already connected. Use --check or --update-cors.")
        if not path.is_file():
            raise ValueError("Configure the project .env with DATABASE_URL first.")
        account = input("Cloudflare account ID: ").strip()
        bucket = input("Dedicated private bucket name (e.g. grabpic-private): ").strip()
    if not re.fullmatch(r"[a-f0-9]{32}", account) or not re.fullmatch(r"[a-z0-9][a-z0-9-]{1,61}[a-z0-9]", bucket):
        raise ValueError("Invalid Cloudflare account ID or bucket name")
    admin_access = None
    if not args.connect:
        admin_access, secret = credentials("Temporary R2 Admin Read & Write credentials, used in memory only.")
        admin = client_for(account, SecretStr(admin_access), SecretStr(secret))
        try:
            configure(admin, bucket, allowed, create=not args.update_cors)
        finally:
            admin.close()
            client_for.cache_clear()
            print("Revoke the temporary R2 admin token now. Keep the bucket private.")
        print("Configured origins:", ", ".join(allowed))
    if args.update_cors:
        probe(storage, allowed)
        return
    access, secret = credentials("Now use a DIFFERENT Object Read & Write key scoped only to this bucket.")
    if access == admin_access:
        raise ValueError("Do not use the admin key for the app")
    values = dict(R2_ACCOUNT_ID=account, R2_BUCKET=bucket, R2_ACCESS_KEY_ID=access,
                  R2_SECRET_ACCESS_KEY=secret, STORAGE_BACKEND="r2")
    if any(k in os.environ and os.environ[k] != v for k, v in values.items()):
        raise ValueError("Unset conflicting exported R2 or STORAGE_BACKEND values and retry with --connect")
    config = Settings(**{k.lower(): v for k, v in values.items()})
    probe(R2Storage(config), allowed)
    write_env(path, values)
    print("R2 enabled in .env. Run migrations and restart GrabPic.")


if __name__ == "__main__":
    try:
        main()
    except ClientError as exc:
        raise SystemExit("R2 rejected the operation: " + exc.response["Error"]["Code"]) from None
    except (BotoCoreError, requests.RequestException, OSError) as exc:
        raise SystemExit(f"R2 setup failed ({type(exc).__name__}). Check network and key permissions.") from None
    except ValueError as exc:
        raise SystemExit(str(exc)) from None
