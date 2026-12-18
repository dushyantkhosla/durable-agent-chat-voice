"""Small, dependency-free model cache downloader with atomic writes."""

from __future__ import annotations

import hashlib
import logging
import os
import shutil
import threading
import urllib.request
from pathlib import Path

log = logging.getLogger(__name__)

_locks: dict[str, threading.Lock] = {}
_locks_guard = threading.Lock()


def _lock_for(path: Path) -> threading.Lock:
    key = str(path)
    with _locks_guard:
        lock = _locks.get(key)
        if lock is None:
            lock = threading.Lock()
            _locks[key] = lock
        return lock


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def revision_kwargs(model: str, default_model: str, revision: str | None) -> dict[str, str]:
    """Pin the default model repo to an immutable commit; leave local/user overrides alone."""
    if revision and model == default_model:
        return {"revision": revision}
    return {}


def ensure_cached_file(
    url: str,
    destination: Path,
    *,
    sha256: str | None = None,
    label: str | None = None,
) -> Path:
    """Download *url* to *destination* once, optionally verifying a SHA-256.

    Downloads go to a temporary sibling and are moved into place atomically, so
    an interrupted first start never leaves a half-written model behind.
    """
    destination = destination.expanduser()
    destination.parent.mkdir(parents=True, exist_ok=True)
    with _lock_for(destination):
        if destination.exists():
            if sha256 and sha256_file(destination).lower() != sha256.lower():
                log.warning("Cached %s failed checksum verification; re-downloading", destination.name)
                destination.unlink(missing_ok=True)
            else:
                return destination
        name = label or destination.name
        log.info("Downloading %s -> %s (first use only)", name, destination)
        tmp = destination.with_suffix(destination.suffix + f".part-{os.getpid()}")
        try:
            request = urllib.request.Request(url, headers={"User-Agent": "voice-gateway/0.1"})
            with urllib.request.urlopen(request, timeout=60) as response, tmp.open("wb") as out:
                shutil.copyfileobj(response, out, length=1024 * 1024)
            if sha256 and sha256_file(tmp).lower() != sha256.lower():
                raise RuntimeError(f"checksum mismatch while downloading {name}")
            tmp.replace(destination)
        finally:
            tmp.unlink(missing_ok=True)
        return destination
