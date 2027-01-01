import shutil
from pathlib import Path
from typing import BinaryIO


class StorageError(OSError):
    """Storage cannot safely complete the requested operation."""


class LocalStorage:
    """Stores files on the local disk under `base_dir`.

    The authenticated photo route uses full_path to stream the file.
    """

    def __init__(self, base_dir: Path):
        self.base_dir = base_dir.resolve()

    def full_path(self, key: str) -> Path:
        if "://" in key:
            raise StorageError("Remote object requires the configured storage backend")
        path = (self.base_dir / key).resolve()
        if not path.is_relative_to(self.base_dir):
            raise ValueError("Invalid storage key")
        return path

    def save(self, key: str, fileobj: BinaryIO) -> None:
        path = self.full_path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("wb") as out:
            shutil.copyfileobj(fileobj, out)

    def read(self, key: str) -> bytes:
        return self.full_path(key).read_bytes()

    def remove(self, key: str) -> None:
        self.full_path(key).unlink(missing_ok=True)

    def delete(self, key: str) -> None:
        try:
            self.remove(key)
        except OSError:
            pass  # best-effort cleanup
