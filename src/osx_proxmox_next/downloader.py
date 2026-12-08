from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import tempfile
import secrets
import shutil
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from json import loads as json_loads
from pathlib import Path
from collections.abc import Callable
from typing import Optional
from urllib.parse import urlparse

from .infrastructure import get_proxmox_adapter

log = logging.getLogger(__name__)


@dataclass
class DownloadProgress:
    downloaded: int
    total: int  # 0 if unknown
    phase: str  # "opencore" | "recovery"


ProgressCallback = Optional[Callable[[DownloadProgress], None]]


class DownloadError(Exception):
    pass


# Some storage backends (ZFS, Ceph, certain NFS mounts) require attached raw
# images to be a multiple of the request alignment, typically 512B or 4096B.
# dmg2img output isn't guaranteed to land on that boundary, and QEMU refuses
# to start with "Image size is not a multiple of request alignment" if it
# doesn't. 1MiB covers both alignments.
_RAW_IMAGE_ALIGNMENT = 1024 * 1024


RECOVERY_BOARD_IDS: dict[str, str] = {
    "monterey": "Mac-FFE5EF870D7BA81A",
    "ventura": "Mac-4B682C642B45593E",
    "sonoma": "Mac-827FAC58A8FDFA22",
    "sequoia": "Mac-27AD2F918AE68F61",
    "tahoe": "Mac-27AD2F918AE68F61",  # Sequoia board ID + os=latest → returns Tahoe
}

# osrecovery returns "latest" OS for Tahoe (macOS 26), "default" for others
_RECOVERY_OS_TYPE: dict[str, str] = {
    "tahoe": "latest",
}

_OSRECOVERY_URL = "https://osrecovery.apple.com/"
_OSRECOVERY_IMAGE_URL = "https://osrecovery.apple.com/InstallationPayload/RecoveryImage"
_MLB_ZERO = "00000000000000000"

_GITHUB_API = "https://api.github.com/repos/lucid-fabrics/osx-proxmox-next/releases"
_CHUNK_SIZE = 65536
_MAX_RETRIES = 3
_BACKOFF_SECONDS = [1, 2, 4]


_OPENCORE_UNIVERSAL = "opencore-osx-proxmox-vm.iso"
_ASSETS_TAG = "assets"

# RestrictEvents silences the cosmetic "Memory Modules Misconfigured"
# notification that macOS shows on every boot with the MacPro7,1 SMBIOS
# (the real Mac Pro has 12 RAM slots; a VM's flat layout trips the check).
# It is shipped and configured (revblock=pci via script_renderer.BOOT_ARGS_BASE)
# but does NOT actually suppress the banner on Sequoia: measured with every
# precondition met and the notifier still running. See the note there. The kext
# is kept because it is correct configuration and costs nothing.
RESTRICTEVENTS_VERSION = "1.1.6"
RESTRICTEVENTS_ZIP = f"RestrictEvents-{RESTRICTEVENTS_VERSION}-RELEASE.zip"
RESTRICTEVENTS_URL = (
    "https://github.com/acidanthera/RestrictEvents/releases/download/"
    f"{RESTRICTEVENTS_VERSION}/{RESTRICTEVENTS_ZIP}"
)


def download_restrictevents(
    dest_dir: Path,
    on_progress: ProgressCallback = None,
    force: bool = False,
) -> Path:
    from .oc_builder import ensure_component
    return ensure_component("RestrictEvents", dest_dir, on_progress)


def ensure_restrictevents(dest_dir: Path) -> Optional[Path]:
    """Integrity failure is fatal, including for cosmetic components."""
    return download_restrictevents(dest_dir)


def download_opencore(
    macos: str, dest_dir: Path, on_progress: ProgressCallback = None, force: bool = False,
) -> Path:
    """Compatibility entry point; unverified prebuilt downloads are disabled."""
    from .oc_builder import ensure_opencore_iso
    return ensure_opencore_iso(macos, dest_dir, on_progress, force=force)


def download_recovery(
    macos: str,
    dest_dir: Path,
    on_progress: ProgressCallback = None,
) -> Path:
    if macos not in RECOVERY_BOARD_IDS:
        raise DownloadError(f"No recovery board ID for '{macos}'.")

    dest = dest_dir / f"{macos}-recovery.img"
    dmg_path = dest_dir / f"{macos}-BaseSystem.dmg"
    chunklist_path = dest_dir / f"{macos}-BaseSystem.chunklist"
    if dest.exists():
        verify_recovery_cache(dest, dmg_path, chunklist_path)
        return dest

    board_id = RECOVERY_BOARD_IDS[macos]
    os_type = _RECOVERY_OS_TYPE.get(macos, "default")
    log.debug("Fetching %s recovery (board=%s, os_type=%s)", macos, board_id, os_type)
    session = _get_recovery_session()
    image_info = _get_recovery_image_info(session, board_id, os_type)
    image_url = image_info["AU"]
    chunklist_url = image_info["CU"]
    asset_token = image_info["AT"]
    chunklist_token = image_info["CT"]

    dest_dir.mkdir(parents=True, exist_ok=True)
    def fetch(dmg: Path, chunks: Path) -> None:
        _download_file_with_token(chunklist_url, chunklist_token, chunks, None, "recovery")
        _download_file_with_token(image_url, asset_token, dmg, on_progress, "recovery")

    return _stage_recovery(dest, dmg_path, chunklist_path, fetch)


def import_recovery(macos: str, cache: Path, dmg: Path, chunklist: Path) -> Path:
    if macos not in RECOVERY_BOARD_IDS:
        raise DownloadError("Unsupported recovery version")
    for path in (dmg, chunklist):
        if path.is_symlink() or not path.is_file():
            raise DownloadError("Provide regular DMG and chunklist files")

    def copy_pair(dmg_out: Path, chunklist_out: Path) -> None:
        shutil.copyfile(dmg, dmg_out)
        shutil.copyfile(chunklist, chunklist_out)

    return _stage_recovery(cache / f"{macos}-recovery.img", cache / f"{macos}-BaseSystem.dmg",
                           cache / f"{macos}-BaseSystem.chunklist", copy_pair)


def _stage_recovery(dest: Path, dmg_path: Path, chunklist_path: Path,
                    prepare: Callable[[Path, Path], None]) -> Path:
    with tempfile.TemporaryDirectory(prefix=".recovery-", dir=dest.parent) as name:
        stage = Path(name)
        dmg_tmp, chunklist_tmp, raw_tmp = (stage / path.name for path in (dmg_path, chunklist_path, dest))
        prepare(dmg_tmp, chunklist_tmp)
        _build_recovery_image(dmg_tmp, chunklist_tmp, raw_tmp)
        receipt = raw_tmp.with_name(raw_tmp.name + ".verified.json")
        targets = (dmg_path, chunklist_path, dest.parent / receipt.name, dest)
        published = []
        try:
            for src, target in zip((dmg_tmp, chunklist_tmp, receipt, raw_tmp), targets):
                os.link(src, target)
                published.append(target)
        except OSError as exc:
            for target in published:
                target.unlink()
            raise DownloadError("Recovery cache already exists or cannot be written") from exc
    return dest


def _build_recovery_image(dmg_path: Path, chunklist_path: Path, dest: Path) -> None:
    from .recovery_verify import verify_image, RecoveryVerificationError
    try:
        evidence = verify_image(dmg_path, chunklist_path)
    except (OSError, RecoveryVerificationError) as exc:
        raise DownloadError(f"Apple recovery authentication failed: {exc}") from exc
    if dest.exists() or dest.is_symlink():
        raise DownloadError("Refusing to overwrite recovery image")
    adapter = get_proxmox_adapter()
    result = adapter.run(["dmg2img", str(dmg_path), str(dest)])
    if not result.ok:
        if dest.exists():
            dest.unlink()
        if result.returncode == 127:
            raise DownloadError(
                "dmg2img is required but not installed. "
                "Install it with: apt install dmg2img"
            )
        raise DownloadError(f"Failed to convert recovery DMG: {result.output}")
    # Unlike the cache-hit path, a freshly built image that can't be aligned
    # WILL fail at VM start, so fail loud through the normal error channel.
    try:
        _align_raw_image(dest)
    except OSError as exc:
        dest.unlink(missing_ok=True)
        raise DownloadError(f"Failed to align recovery image: {exc}") from exc
    evidence["raw_sha256"] = file_sha256(dest)
    dest.with_name(dest.name + ".verified.json").write_text(json.dumps(evidence, sort_keys=True))


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def verify_recovery_cache(raw: Path, dmg: Path, chunklist: Path) -> dict:
    from .recovery_verify import verify_image
    try:
        evidence = verify_image(dmg, chunklist)
        receipt = json.loads(raw.with_name(raw.name + ".verified.json").read_text())
        evidence["raw_sha256"] = file_sha256(raw)
        if receipt != evidence:
            raise DownloadError("Recovery cache integrity mismatch")
        return evidence
    except (OSError, ValueError) as exc:
        raise DownloadError("Recovery cache lacks valid authentication evidence; quarantine and download again") from exc


def _align_raw_image(path: Path, alignment: int = _RAW_IMAGE_ALIGNMENT) -> None:
    """Pad a raw image up to the next alignment boundary, in place.

    Padding with zero bytes at the end doesn't touch the GPT primary header
    or any partition contents; only the backup GPT header ends up pointing
    at a stale last-LBA, which is harmless for a read-only recovery boot.
    """
    size = path.stat().st_size
    aligned = -(-size // alignment) * alignment
    if aligned != size:
        with path.open("r+b") as f:
            f.truncate(aligned)


def _fetch_github_releases(version: str) -> list[dict]:
    """Return a list of releases to search for assets, in priority order.

    Order: version-tagged → latest → permanent 'assets' tag.
    """
    releases: list[dict] = []
    seen_tags: set[str] = set()

    for url in (
        f"{_GITHUB_API}/tags/v{version}",
        f"{_GITHUB_API}/latest",
        f"{_GITHUB_API}/tags/{_ASSETS_TAG}",
    ):
        try:
            data = _http_get_json(url)
            tag = data.get("tag_name", "")
            if tag and tag not in seen_tags:
                seen_tags.add(tag)
                releases.append(data)
        except (urllib.error.HTTPError, DownloadError) as exc:
            log.debug("Release fetch failed for %s: %s", url, exc)

    if not releases:
        raise DownloadError(
            f"Could not fetch any GitHub release (tried v{version}, latest, {_ASSETS_TAG})."
        )
    return releases


def _find_release_asset(release: dict, asset_name: str, *, required: bool = True) -> str:
    for asset in release.get("assets", []):
        if asset.get("name") == asset_name:
            url = asset.get("browser_download_url", "")
            if url:
                return url
    if required:
        raise DownloadError(
            f"Asset '{asset_name}' not found in release '{release.get('tag_name', '?')}'."
        )
    return ""


def _generate_id(length: int) -> str:
    return secrets.token_hex(length // 2).upper()


def _get_recovery_session() -> str:
    headers = {
        "Host": "osrecovery.apple.com",
        "Connection": "close",
        "User-Agent": "InternetRecovery/1.0",
    }
    req = urllib.request.Request(_OSRECOVERY_URL, headers=headers)
    try:
        with _open_https(req, 15, apple=True) as resp:
            for key, value in resp.headers.items():
                if key.lower() == "set-cookie":
                    for part in value.split("; "):
                        if re.fullmatch(r"session=[A-Za-z0-9._~+/=:%-]+", part):
                            return part
    except (OSError, urllib.error.URLError) as exc:
        raise DownloadError(f"Failed to get recovery session: {exc}") from exc
    raise DownloadError("No session cookie in Apple recovery response.")


def _get_recovery_image_info(
    session: str, board_id: str, os_type: str = "default"
) -> dict[str, str]:
    headers = {
        "Host": "osrecovery.apple.com",
        "Connection": "close",
        "User-Agent": "InternetRecovery/1.0",
        "Cookie": session,
        "Content-Type": "text/plain",
    }
    post_data = {
        "cid": _generate_id(16),
        "sn": _MLB_ZERO,
        "bid": board_id,
        "k": _generate_id(64),
        "fg": _generate_id(64),
        "os": os_type,
    }
    body = "\n".join(f"{k}={v}" for k, v in post_data.items()).encode()
    req = urllib.request.Request(_OSRECOVERY_IMAGE_URL, data=body, headers=headers)
    try:
        with _open_https(req, 30, apple=True) as resp:
            response = resp.read(65537)
            if len(response) > 65536:
                raise DownloadError("Oversized Apple recovery response")
            output = response.decode("utf-8")
    except (OSError, UnicodeError) as exc:
        raise DownloadError("Failed to get recovery image info") from exc

    info: dict[str, str] = {}
    for line in output.split("\n"):
        if ": " in line:
            key, value = line.split(": ", 1)
            if key in info:
                raise DownloadError("Duplicate recovery metadata key")
            info[key] = value

    for required_key in ("AU", "AT", "CU", "CT"):
        if required_key not in info:
            raise DownloadError(
                f"Missing key '{required_key}' in Apple recovery response."
            )
    for key in ("AU", "CU"):
        try:
            parsed = urlparse(info[key])
            host = parsed.hostname or ""
            port = parsed.port
        except ValueError as exc:
            raise DownloadError("Malformed recovery artifact URL") from exc
        if (parsed.scheme not in ("http", "https") or parsed.username or parsed.password
                or port not in (None, 80, 443) or not _apple_host(host) or not parsed.path.startswith("/")
                or parsed.fragment):
            raise DownloadError("Recovery artifact URL is not an Apple endpoint")
        info[key] = parsed._replace(scheme="https", netloc=host).geturl()
    if any(not re.fullmatch(r"[A-Za-z0-9._~+/=:%-]+", info[k]) for k in ("AT", "CT")):
        raise DownloadError("Invalid recovery asset token")
    return info


def _apple_host(host: str) -> bool:
    return host.endswith((".apple.com", ".cdn-apple.com")) and bool(re.fullmatch(r"[a-z0-9.-]+", host))


class _SafeRedirect(urllib.request.HTTPRedirectHandler):
    def __init__(self, apple: bool):
        self.apple = apple

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        target = urlparse(newurl)
        source = urlparse(req.full_url)
        if (target.scheme != "https" or target.username or target.password
                or (self.apple and target.netloc != source.netloc)):
            raise DownloadError("Refusing an insecure or cross-origin credentialed redirect")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _open_https(req: urllib.request.Request, timeout: int, *, apple: bool = False):
    target = urlparse(req.full_url)
    if target.scheme != "https" or target.username or target.password or (apple and not _apple_host(target.hostname or "")):
        raise DownloadError("Refusing an untrusted download endpoint")
    return urllib.request.build_opener(_SafeRedirect(apple)).open(req, timeout=timeout)


def _retry_download(
    url: str,
    dest: Path,
    on_progress: ProgressCallback,
    phase: str,
    extra_headers: dict[str, str] | None = None,
) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.is_symlink():
        raise DownloadError("Refusing symlink download destination")
    fd, name = tempfile.mkstemp(prefix=".download-", suffix=dest.suffix, dir=dest.parent)
    os.close(fd)
    part_path = Path(name)

    last_error: Exception | None = None
    try:
        for attempt in range(_MAX_RETRIES):
            try:
                _do_download(url, part_path, on_progress, phase, extra_headers=extra_headers)
                os.link(part_path, dest)
                return
            except FileExistsError as exc:
                raise DownloadError("Refusing to overwrite an existing artifact") from exc
            except OSError as exc:
                last_error = exc
                log.debug("Download attempt %d/%d failed (%s)", attempt + 1, _MAX_RETRIES, type(exc).__name__)
                if attempt < _MAX_RETRIES - 1:
                    time.sleep(_BACKOFF_SECONDS[attempt])
        raise DownloadError(f"Download failed after {_MAX_RETRIES} attempts") from last_error
    finally:
        part_path.unlink(missing_ok=True)


def _download_file_with_token(
    url: str,
    asset_token: str,
    dest: Path,
    on_progress: ProgressCallback,
    phase: str,
) -> None:
    parsed = urlparse(url)
    headers = {
        "Host": parsed.hostname,
        "Connection": "close",
        "User-Agent": "InternetRecovery/1.0",
        "Cookie": f"AssetToken={asset_token}",
    }
    _retry_download(url, dest, on_progress, phase, extra_headers=headers)


def _download_file(
    url: str,
    dest: Path,
    on_progress: ProgressCallback,
    phase: str,
) -> None:
    _retry_download(url, dest, on_progress, phase)


def _do_download(
    url: str,
    dest: Path,
    on_progress: ProgressCallback,
    phase: str,
    extra_headers: dict[str, str] | None = None,
) -> None:
    headers = extra_headers or {"User-Agent": "osx-proxmox-next"}
    req = urllib.request.Request(url, headers=headers)
    with _open_https(req, 60, apple=extra_headers is not None) as resp:
        try:
            total = int(resp.headers.get("Content-Length", 0))
        except ValueError as exc:
            raise DownloadError("Invalid artifact length") from exc
        max_bytes = 36 * 1024 * 1024 if dest.name.endswith(".chunklist") else 4 * 1024**3
        if not 0 <= total <= max_bytes:
            raise DownloadError("Invalid artifact length")
        downloaded = 0
        with open(dest, "wb") as f:
            while True:
                chunk = resp.read(_CHUNK_SIZE)
                if not chunk:
                    break
                f.write(chunk)
                downloaded += len(chunk)
                if downloaded > max_bytes:
                    raise DownloadError("Download exceeds size limit")
                if on_progress:
                    on_progress(DownloadProgress(
                        downloaded=downloaded,
                        total=total,
                        phase=phase,
                    ))

        if total and downloaded != total:
            raise OSError("Incomplete artifact download")


def _http_get_json(url: str) -> dict:
    req = urllib.request.Request(url, headers={
        "User-Agent": "osx-proxmox-next",
        "Accept": "application/vnd.github+json",
    })
    with urllib.request.urlopen(req, timeout=15) as resp:
        return json_loads(resp.read())
