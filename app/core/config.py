import re
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, HttpUrl, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

BASE_DIR = Path(__file__).resolve().parent.parent.parent


class Settings(BaseSettings):
    """All configuration comes from environment variables / the .env file."""

    model_config = SettingsConfigDict(
        env_file=BASE_DIR / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
        hide_input_in_errors=True,
    )

    # Required: the app refuses to start without it. No default on purpose.
    database_url: str

    redis_url: SecretStr = SecretStr("")
    face_search_concurrency: int = Field(default=2, ge=1)

    sql_echo: bool = False
    upload_dir: Path = BASE_DIR / "static" / "uploads"
    max_upload_size_mb: int = 10

    storage_backend: Literal["local", "r2"] = "local"
    r2_budget_bytes: int = 8_000_000_000
    r2_account_id: str = ""
    r2_bucket: str = ""
    r2_access_key_id: SecretStr = SecretStr("")
    r2_secret_access_key: SecretStr = SecretStr("")

    @model_validator(mode="after")
    def validate_storage(self):
        if self.storage_backend == "r2":
            if not re.fullmatch(r"[a-f0-9]{32}", self.r2_account_id):
                raise ValueError("R2_ACCOUNT_ID must be the 32-character Cloudflare account ID")
            if not re.fullmatch(r"[a-z0-9][a-z0-9-]{1,61}[a-z0-9]", self.r2_bucket):
                raise ValueError("Set R2_BUCKET to a valid dedicated private R2 bucket")
            if not all(x.get_secret_value().strip() for x in
                       (self.r2_access_key_id, self.r2_secret_access_key)):
                raise ValueError("R2_ACCESS_KEY_ID and R2_SECRET_ACCESS_KEY are required")
        return self

    session_cookie_secure: bool = False  # Set true behind HTTPS-only proxies.

    # Reset links must use a trusted origin, never the incoming Host header.
    app_base_url: HttpUrl = HttpUrl("http://127.0.0.1:8000")
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_username: str = ""
    smtp_password: SecretStr = SecretStr("")
    smtp_from: str = ""

    @field_validator("app_base_url")
    @classmethod
    def validate_origin(cls, url: HttpUrl) -> HttpUrl:
        if url.username or url.password or url.query or url.fragment or url.path != "/":
            raise ValueError("APP_BASE_URL must be an origin, e.g. https://photos.example.com")
        if url.scheme != "https" and url.host not in {"localhost", "127.0.0.1", "[::1]"}:
            raise ValueError("APP_BASE_URL requires HTTPS outside localhost")
        return url

    # --- Vector database (Qdrant) ---
    # QDRANT_URL set  -> talk to a Qdrant server (e.g. Docker).
    # QDRANT_URL empty -> embedded mode, data stored in QDRANT_PATH (no server needed).
    qdrant_url: str | None = None
    qdrant_api_key: str | None = None
    qdrant_path: Path = BASE_DIR / "qdrant_data"
    qdrant_collection: str = "grabpic_faces"

    # --- Face recognition (InsightFace, runs fully locally) ---
    face_model_name: str = "buffalo_l"          # SCRFD detector + ArcFace R50, 512-d
    face_model_root: str = "~/.insightface"     # where model files are downloaded
    face_use_gpu: bool = True                   # falls back to CPU automatically
    face_det_size: int = 960                    # detector input size (multiple of 32)
    face_min_det_score: float = 0.6             # ignore low-confidence detections
    face_min_size_px: int = 40                  # ignore tiny background faces
    face_match_threshold: float = 0.40          # cosine similarity needed to call it a match
    face_review_threshold: float = 0.34         # separate, lower-confidence suggestions
    face_search_limit: int = 500                # max matching faces fetched per search
    show_match_scores: bool = True              # show similarity on the results page (dev aid)

    @property
    def max_upload_size_bytes(self) -> int:
        return self.max_upload_size_mb * 1024 * 1024


@lru_cache
def get_settings() -> Settings:
    return Settings()
