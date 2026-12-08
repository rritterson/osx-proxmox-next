from __future__ import annotations

import os
import stat
import tempfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from .infrastructure import ProxmoxAdapter, get_proxmox_adapter


@dataclass
class RollbackSnapshot:
    vmid: int
    path: Path


class SnapshotError(RuntimeError):
    """A destructive operation cannot proceed without a usable rollback snapshot."""


def _snapshot_directory() -> Path:
    if os.geteuid() != 0:
        return Path(tempfile.mkdtemp(prefix="osx-next-snapshots-"))
    directory = Path("/var/lib/osx-proxmox-next/snapshots")
    for item in (*reversed(directory.parents), directory):
        if item in (directory.parent, directory):
            item.mkdir(mode=0o700, exist_ok=True)
        mode = item.lstat()
        if not stat.S_ISDIR(mode.st_mode) or mode.st_uid != 0 or mode.st_mode & 0o022:
            raise SnapshotError(f"Unsafe snapshot directory: {item}")
    return directory


def create_snapshot(vmid: int, adapter: ProxmoxAdapter | None = None) -> RollbackSnapshot:
    runtime = adapter if adapter is not None else get_proxmox_adapter()
    result = runtime.run(["qm", "config", str(vmid)])
    if not result.ok or not result.output.strip():
        raise SnapshotError(f"Could not capture a rollback configuration for VM {vmid}")
    try:
        ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        fd, name = tempfile.mkstemp(prefix=f"vm-{vmid}-{ts}-", suffix=".conf", dir=_snapshot_directory())
        path = Path(name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as output:
                output.write(result.output.rstrip() + "\n")
                output.flush()
                os.fsync(output.fileno())
        except OSError:
            path.unlink(missing_ok=True)
            raise
    except OSError as exc:
        raise SnapshotError(f"Could not save rollback configuration for VM {vmid}") from exc
    return RollbackSnapshot(vmid=vmid, path=path)


def rollback_hints(snapshot: RollbackSnapshot) -> list[str]:
    return [
        f"Review snapshot: {snapshot.path}",
        f"If needed: qm destroy {snapshot.vmid} --purge",
        "Re-apply previous known-good config from snapshot content.",
    ]
