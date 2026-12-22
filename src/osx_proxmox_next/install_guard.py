"""Validate the local inputs handed to privileged VM creation."""
from __future__ import annotations

import argparse
import json
import os
import platform
import re
import socket
import stat
from pathlib import Path

from .domain import MAX_VMID, MIN_VMID, SUPPORTED_MACOS
from .downloader import DownloadError, verify_recovery_cache
from .infrastructure import get_proxmox_adapter
from .oc_builder import is_current


def trusted_directory(path: Path) -> None:
    """Reject aliases, writable ancestors and directories owned by another user."""
    if not path.is_absolute() or path == path.parent or ".." in path.parts:
        raise ValueError("Use an absolute installation directory below the filesystem root without parent traversal")
    for part in (*reversed(path.parents), path):
        mode = part.lstat()
        sticky_root = part != path and mode.st_uid == 0 and bool(mode.st_mode & stat.S_ISVTX)
        if (not stat.S_ISDIR(mode.st_mode) or mode.st_uid not in (0, os.geteuid())
                or (mode.st_mode & 0o022 and not sticky_root)):
            raise ValueError(f"Unsafe installation directory: {part}")


def trusted_file(path: Path) -> None:
    mode = path.lstat()
    if (not stat.S_ISREG(mode.st_mode) or mode.st_uid != os.geteuid()
            or mode.st_mode & 0o022 or mode.st_nlink != 1):
        raise ValueError(f"Unsafe installation file: {path.name}")


def check_media(cache: Path, macos: str) -> dict:
    trusted_directory(cache)
    oc = cache / "opencore-osx-proxmox-vm.iso"
    raw = cache / f"{macos}-recovery.img"
    dmg = cache / f"{macos}-BaseSystem.dmg"
    chunks = cache / f"{macos}-BaseSystem.chunklist"
    oc_receipt = cache / (oc.name + ".sha256.json")
    for path in (oc, oc.with_name(oc.name + ".pins"), oc_receipt,
                 raw, raw.with_name(raw.name + ".verified.json"), dmg, chunks):
        trusted_file(path)
    if not is_current(oc):
        raise ValueError("OpenCore image lacks matching integrity evidence")
    recovery = verify_recovery_cache(raw, dmg, chunks)
    return {"recovery": recovery, "opencore": json.loads(oc_receipt.read_text())}


def check_target(vmid: int, storage: str, bridge: str, headless: bool, adapter=None) -> None:
    if not MIN_VMID <= vmid <= MAX_VMID or not re.fullmatch(r"[a-zA-Z0-9_-]+", storage):
        raise ValueError("Invalid VM ID or storage identifier")
    if not re.fullmatch(r"vmbr[0-9]+", bridge):
        raise ValueError("Invalid bridge")
    adapter = adapter or get_proxmox_adapter()
    result = adapter.run(["pvesh", "get", "/cluster/nextid", "--vmid", str(vmid), "--output-format", "json"])
    if not result.ok or result.output.strip() not in (str(vmid), json.dumps(str(vmid))):
        raise ValueError(f"Could not confirm VM ID {vmid} is unused cluster-wide")
    node = socket.gethostname().split(".")[0]
    if not re.fullmatch(r"[a-zA-Z0-9_-]+", node):
        raise ValueError("Could not determine the local Proxmox node name")
    prefix = ["pvesh", "get", f"/nodes/{node}/storage/{storage}"]
    options = ["--output-format", "json"]
    result = adapter.run([*prefix[:-1], prefix[-1] + "/content", "--vmid", str(vmid), *options])
    if not result.ok or json.loads(result.output) != []:
        raise ValueError("Could not confirm there are no existing storage volumes for this VM ID")
    if headless:
        if platform.machine() != "x86_64" or not Path(f"/sys/class/net/{bridge}/bridge").is_dir():
            raise ValueError("Headless CI needs an x86-64 node and an existing Linux bridge")
        result = adapter.run([*prefix[:-1], prefix[-1] + "/status", *options])
        if not result.ok:
            raise ValueError("Could not read storage status")
        status = json.loads(result.output)
        if not isinstance(status, dict) or status.get("type") != "rbd" or status.get("active") != 1:
            raise ValueError("Headless CI needs active Ceph RBD storage")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("cache", type=Path)
    parser.add_argument("macos", choices=SUPPORTED_MACOS)
    parser.add_argument("vmid", type=int)
    parser.add_argument("storage")
    parser.add_argument("bridge")
    parser.add_argument("--headless", action="store_true")
    args = parser.parse_args()
    try:
        check_target(args.vmid, args.storage, args.bridge, args.headless)
        evidence = check_media(args.cache, args.macos)
        evidence["target"] = {
            "node": socket.gethostname().split(".")[0], "vmid": args.vmid,
            "storage": args.storage, "bridge": args.bridge, "macos": args.macos,
        }
        print(json.dumps(evidence, sort_keys=True))
    except (OSError, ValueError, DownloadError) as exc:
        print(f"Install preflight refused: {exc}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
