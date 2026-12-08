"""Assemble the OpenCore boot ISO locally from pinned upstream releases.

Replaces the prebuilt opencore-osx-proxmox-vm.iso release asset: every
component is downloaded from its upstream project at a pinned version,
verified against a pinned SHA-256, and assembled into the same GPT+ESP
image the rest of the pipeline already consumes.

Keep the pins and the assembly layout in sync with the bash installer
(scripts/bash/osx-proxmox-next.sh); tests/test_oc_builder.py diffs both.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import stat
import shutil
import tarfile
import tempfile
import zipfile
from dataclasses import dataclass
from importlib import resources
from pathlib import Path

from .downloader import (
    _OPENCORE_UNIVERSAL,
    DownloadError,
    DownloadProgress,
    ProgressCallback,
    _download_file,
)

from . import igpu_engine
from .infrastructure import get_proxmox_adapter

log = logging.getLogger(__name__)

__all__ = [
    "OC_COMPONENTS",
    "ChecksumError",
    "AMFIPASS",
    "Component",
    "IGPU_ROMS",
    "AMFIPASS_MOD",
    "build_opencore_iso",
    "ensure_amfipass",
    "ensure_opencore_iso",
    "is_current",
    "pins_stamp",
    "stamp_path",
]


class ChecksumError(DownloadError):
    """A pinned component failed SHA-256 verification.

    Deliberately NOT recovered by the prebuilt-ISO fallback: a mismatch is
    the tamper signal, and silently downgrading to the unpinned prebuilt
    image would defeat the verification entirely."""


@dataclass(frozen=True)
class Component:
    version: str
    url: str
    sha256: str

    @property
    def filename(self) -> str:
        return self.url.rsplit("/", 1)[1]


_ACID = "https://github.com/acidanthera"

# OcBinaryData has no releases; pin a commit archive instead. GitHub only
# promises checksum stability for release assets, so if this tarball is ever
# regenerated differently assembly fails until the new artifact is reviewed.
_OCBD_COMMIT = "e74e533d8f89c1d5014cfb47c185502bf415741f"

OC_COMPONENTS: dict[str, Component] = {
    "OpenCorePkg": Component(
        "1.0.7",
        f"{_ACID}/OpenCorePkg/releases/download/1.0.7/OpenCore-1.0.7-RELEASE.zip",
        "2ffab6ebf58c7aefb0bcb3a1a385d207746823d6dd87d44bd666e1286939943e",
    ),
    "Lilu": Component(
        "1.7.2",
        f"{_ACID}/Lilu/releases/download/1.7.2/Lilu-1.7.2-RELEASE.zip",
        "53967d7dcfaab01023a33df2e969a89522f13d6654a6a56ac4711b62dabf3ab8",
    ),
    "VirtualSMC": Component(
        "1.3.7",
        f"{_ACID}/VirtualSMC/releases/download/1.3.7/VirtualSMC-1.3.7-RELEASE.zip",
        "12f1d379969f926306fa92d94ddbf33b32b31176589dc42089d864a26b31b700",
    ),
    "WhateverGreen": Component(
        "1.7.0",
        f"{_ACID}/WhateverGreen/releases/download/1.7.0/WhateverGreen-1.7.0-RELEASE.zip",
        "6d6ffe8334ad60f784a662794e67b2560b79d757d506841dc8ca9994ab39979b",
    ),
    "AppleALC": Component(
        "1.9.7",
        f"{_ACID}/AppleALC/releases/download/1.9.7/AppleALC-1.9.7-RELEASE.zip",
        "81a8ba79986130e8c845fff595950226cbc30e588f8d37089e467f776469c29d",
    ),
    "CryptexFixup": Component(
        "1.0.5",
        f"{_ACID}/CryptexFixup/releases/download/1.0.5/CryptexFixup-1.0.5-RELEASE.zip",
        "25041d94a0fe9a0261caf0ba89b36dfcb21682bf3c697a34bcaddc839576ab30",
    ),
    "RestrictEvents": Component(
        "1.1.6",
        f"{_ACID}/RestrictEvents/releases/download/1.1.6/RestrictEvents-1.1.6-RELEASE.zip",
        "98170dfae195ddd28b5d95e3f040125a13ca783bcb9bd1e5b8c588e217b14ee6",
    ),
    "OcBinaryData": Component(
        _OCBD_COMMIT[:12],
        f"{_ACID}/OcBinaryData/archive/{_OCBD_COMMIT}.tar.gz",
        "397c676372794bf0b63ac6fa5e3b1924caafad7da28f82d3ecad996eea5842ea",
    ),
}

# AMFIPass is not part of the base image: only the opt-in NullMoth NVIDIA
# attach (nullmoth.py) adds it. Acidanthera does not publish it; the build
# Dortania's OpenCore Legacy Patcher ships is pinned by commit, and the same
# zip (same SHA-256) is fetched by an independent NullMoth VM setup. Mirrored
# in the bash installer (NULLMOTH_AMFIPASS_*); tests diff both.
_OCLP_COMMIT = "76516394fddb7ce4526ccbcc5b806795c30e9a89"
AMFIPASS = Component(
    "1.4.1",
    "https://github.com/dortania/OpenCore-Legacy-Patcher/raw/"
    f"{_OCLP_COMMIT}/payloads/Kexts/Acidanthera/AMFIPass-v1.4.1-RELEASE.zip",
    "07b266145906db41f4b13a7938fbb173ea28888cc1fa65f84417f8820adc961e",
)

# Kexts extracted straight from their release zip root into EFI/OC/Kexts.
_ROOT_KEXTS = ("Lilu", "WhateverGreen", "AppleALC", "CryptexFixup", "RestrictEvents")

# OpenCorePkg release members copied into the image, relative to X64/.
_OC_PKG_FILES = {
    "X64/EFI/BOOT/BOOTx64.efi": "EFI/BOOT/BOOTx64.efi",
    "X64/EFI/OC/OpenCore.efi": "EFI/OC/OpenCore.efi",
    "X64/EFI/OC/Drivers/OpenRuntime.efi": "EFI/OC/Drivers/OpenRuntime.efi",
    "X64/EFI/OC/Drivers/OpenHfsPlus.efi": "EFI/OC/Drivers/OpenHfsPlus.efi",
    "X64/EFI/OC/Drivers/OpenCanopy.efi": "EFI/OC/Drivers/OpenCanopy.efi",
    "X64/EFI/OC/Drivers/OpenPartitionDxe.efi": "EFI/OC/Drivers/OpenPartitionDxe.efi",
    "X64/EFI/OC/Drivers/ResetNvramEntry.efi": "EFI/OC/Drivers/ResetNvramEntry.efi",
    # config.plist Misc->Tools references Shell.efi, the historical name.
    "X64/EFI/OC/Tools/OpenShell.efi": "EFI/OC/Tools/Shell.efi",
    "X64/EFI/OC/Tools/ResetSystem.efi": "EFI/OC/Tools/ResetSystem.efi",
}

# OcBinaryData subtrees needed by OpenCanopy with PickerVariant
# Acidanthera\Syrah. Audio is skipped: AudioDxe stays disabled.
_OCBD_SUBTREES = ("Resources/Font/", "Resources/Label/", "Resources/Image/Acidanthera/Syrah/")

_ISO_SIZE_MB = 128


# Intel iGPU passthrough (igpu_attach.py, igpu_finish.py). The pins live in igpu_engine.py because the bash
# installer embeds that file; these are the same values as Components so the downloads share the verified,
# progress-reporting fetch above. WhateverXe and WhateverXe-Graphics are not pinned: igpu_engine.resolve picks a
# GitHub release (the newest unless the user chose one) and its asset digest is the hash the download must match.
# WhateverXe-Graphics carries Apple binaries: it is downloaded at setup time and never committed.
def _pin(key: str, version: str) -> Component:
    _name, url, sha = igpu_engine.PINS[key]
    return Component(version, url, sha)


# AMFIPass-v1.4.1-Mod from the WhateverXe-Graphics repo, pinned by commit (the NullMoth build above is a
# different file)
AMFIPASS_MOD = _pin("amfipass", igpu_engine.AMFIPASS_VERSION)
IGPU_ROMS: dict[str, Component] = {key: Component("v0.1", url, sha) for key, (_n, url, sha) in igpu_engine.ROMS.items()}


def _sha256(path: Path) -> str:
    with path.open("rb") as f:
        return _sha256_stream(f)


def _sha256_stream(stream) -> str:
    h = hashlib.sha256()
    for chunk in iter(lambda: stream.read(1 << 20), b""):
        h.update(chunk)
    return h.hexdigest()


def _open_component(path: Path):
    """Open an archive once with cache ownership and file type checks."""
    try:
        archive = os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb")
    except OSError as exc:
        raise ChecksumError(f"Could not open cached OpenCore archive: {path.name}") from exc
    try:
        st = os.fstat(archive.fileno())
        if (not stat.S_ISREG(st.st_mode) or st.st_uid != os.geteuid()
                or st.st_mode & 0o022 or st.st_nlink != 1 or st.st_size > 4 * 1024**3):
            raise ChecksumError(f"Unsafe cached OpenCore archive: {path.name}")
    except BaseException:
        archive.close()
        raise
    return archive


def _fetch_component(name: str, comp: Component, dest_dir: Path,
                     on_progress: ProgressCallback = None) -> Path:
    """Download (or reuse) a component archive and verify its pinned hash."""
    dest = dest_dir / comp.filename
    if dest.is_symlink() or (dest.exists() and not dest.is_file()):
        raise ChecksumError(f"{name}: refusing symlink cache")
    if dest.exists():
        with _open_component(dest) as archive:
            if _sha256_stream(archive) != comp.sha256:
                raise ChecksumError(f"{name}: cached artifact integrity mismatch; quarantine before retry")
        log.debug("%s cache hit: %s", name, dest)
        return dest
    _download_file(comp.url, dest, on_progress, "opencore")
    with _open_component(dest) as archive:
        actual = _sha256_stream(archive)
    if actual != comp.sha256:
        dest.unlink(missing_ok=True)
        raise ChecksumError(
            f"{name} checksum mismatch: expected {comp.sha256}, got {actual}. "
            "Upstream file changed or the download was tampered with."
        )
    return dest


def _check_member(name: str) -> None:
    if name.startswith("/") or ".." in name.split("/") or "\\" in name or ":" in name or "\x00" in name:
        raise DownloadError(f"Refusing archive member with unsafe path: {name}")


def _validate_zip(z: zipfile.ZipFile) -> None:
    seen = set()
    for info in z.infolist():
        _check_member(info.orig_filename)
        mode = info.external_attr >> 16
        if (info.filename in seen or stat.S_IFMT(mode) not in (0, stat.S_IFREG, stat.S_IFDIR)
                or info.file_size > 512 * 1024 * 1024):
            raise DownloadError("Unsafe archive entry type, duplicate, or size")
        seen.add(info.filename)


def _extract_zip_subtree(zip_path: Path, prefix: str, dest: Path,
                         strip: int = 0) -> int:
    """Extract members under *prefix* into *dest*, stripping *strip* leading
    path components. Returns the number of files written."""
    count = 0
    with zipfile.ZipFile(zip_path) as z:
        _validate_zip(z)
        for info in z.infolist():
            if not info.filename.startswith(prefix) or info.is_dir():
                continue
            _check_member(info.orig_filename)
            rel = "/".join(info.filename.split("/")[strip:])
            out = dest / rel
            out.parent.mkdir(parents=True, exist_ok=True)
            with z.open(info) as src, open(out, "wb") as dst:
                shutil.copyfileobj(src, dst)
            count += 1
    if count == 0:
        raise DownloadError(f"No members under '{prefix}' in {zip_path.name}")
    return count


def _extract_zip_files(zip_path: Path, mapping: dict[str, str], dest: Path) -> None:
    with zipfile.ZipFile(zip_path) as z:
        _validate_zip(z)
        names = set(z.namelist())
        for member, rel in mapping.items():
            if member not in names:
                raise DownloadError(f"Missing '{member}' in {zip_path.name}")
            out = dest / rel
            out.parent.mkdir(parents=True, exist_ok=True)
            with z.open(member) as src, open(out, "wb") as dst:
                shutil.copyfileobj(src, dst)


def _extract_ocbd_resources(tar_path: Path, dest: Path) -> None:
    """Copy the OpenCanopy resource subtrees out of the OcBinaryData archive.

    The tarball has a single OcBinaryData-<commit>/ root directory."""
    count = 0
    with tarfile.open(tar_path, "r:gz") as tar:
        for member in tar:
            _check_member(member.name)
            if not (member.isfile() or member.isdir()):
                raise DownloadError("Unsafe tar member type")
            if not member.isfile():
                continue
            _check_member(member.name)
            rel = member.name.split("/", 1)[1] if "/" in member.name else member.name
            if not any(rel.startswith(sub) for sub in _OCBD_SUBTREES):
                continue
            out = dest / "EFI/OC" / rel
            out.parent.mkdir(parents=True, exist_ok=True)
            src = tar.extractfile(member)
            with open(out, "wb") as dst:
                shutil.copyfileobj(src, dst)
            count += 1
    if count == 0:
        raise DownloadError(f"No OpenCanopy resources found in {tar_path.name}")


def _repo_inputs():
    root = resources.files("osx_proxmox_next") / "data/opencore"
    return {
        name: (root / name).read_bytes()
        for name in (
            "config.plist", "ACPI/SSDT-DTGP.aml", "ACPI/SSDT-EC.aml",
            "ACPI/SSDT-EHCI.aml", "ACPI/SSDT-PLUG.aml",
            "MCEReporterDisabler.kext/Contents/Info.plist",
        )
    }


def _write_repo_data(dest: Path) -> None:
    for name, data in _repo_inputs().items():
        target = dest / "EFI/OC" / ("Kexts/" + name if name.endswith(".plist") and name != "config.plist" else name)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)


def _freeze_component(source: Path, dest: Path, expected: str) -> Path:
    """Freeze same-user, single-link archives before parsing the verified bytes."""
    with _open_component(source) as src:
        with dest.open("xb") as dst:
            shutil.copyfileobj(src, dst)
    if _sha256(dest) != expected:
        raise ChecksumError(f"OpenCore archive changed during staging: {source.name}")
    return dest


def _scaled_progress(on_progress: ProgressCallback, index: int,
                     count: int) -> ProgressCallback:
    """Map one component's 0-100% into its slice of the overall phase.

    Without this the UI progress bar would reset to 0% for each of the
    downloaded components; with it the bar climbs monotonically across all
    of them (equal weight per component)."""
    if on_progress is None:
        return None

    def _cb(p: DownloadProgress) -> None:
        if p.total > 0:
            done = int((index + p.downloaded / p.total) * 1000)
            on_progress(DownloadProgress(downloaded=done, total=count * 1000,
                                         phase=p.phase))

    return _cb


def assemble_efi_tree(cache_dir: Path, work_dir: Path,
                      on_progress: ProgressCallback = None) -> Path:
    """Download all pinned components and lay out the EFI tree in *work_dir*."""
    items = list(OC_COMPONENTS.items())
    staging = work_dir / "archives"
    staging.mkdir(mode=0o700)
    archives = {}
    for idx, (name, comp) in enumerate(items):
        source = _fetch_component(name, comp, cache_dir, _scaled_progress(on_progress, idx, len(items)))
        archives[name] = _freeze_component(source, staging / comp.filename, comp.sha256)

    tree = work_dir / "tree"
    _extract_zip_files(archives["OpenCorePkg"], _OC_PKG_FILES, tree)
    kexts = tree / "EFI/OC/Kexts"
    for name in _ROOT_KEXTS:
        _extract_zip_subtree(archives[name], f"{name}.kext/", kexts)
    # VirtualSMC nests its kexts under Kexts/; only VirtualSMC.kext is needed.
    _extract_zip_subtree(archives["VirtualSMC"], "Kexts/VirtualSMC.kext/", kexts, strip=1)
    _extract_ocbd_resources(archives["OcBinaryData"], tree)
    _write_repo_data(tree)
    return tree


def _iso_build_script(tree: Path, iso_tmp: Path) -> str:
    """Bash that packs *tree* into a GPT+ESP FAT32 image at *iso_tmp*.

    Mirrors the layout of the historical prebuilt ISO so every downstream
    consumer (loop-mount, blkid vfat detection) behaves identically."""
    from shlex import quote as shquote

    qt = shquote(str(tree))
    qi = shquote(str(iso_tmp))
    return (
        "ILOOP=''; IMNT=$(mktemp -d) && "
        "trap 'umount $IMNT 2>/dev/null; [ -n \"$ILOOP\" ] && losetup -d $ILOOP 2>/dev/null; "
        "rmdir $IMNT 2>/dev/null' EXIT; "
        f"truncate -s {_ISO_SIZE_MB}M {qi} && "
        f"sgdisk -Z {qi} >/dev/null && "
        f"sgdisk -n 1:0:0 -t 1:EF00 -c 1:OPENCORE {qi} >/dev/null && "
        f"ILOOP=$(losetup -fP --show {qi}) && "
        # a bare partprobe re-reads every disk of the host (partition maps on the logical volumes of running VMs), so
        # it only runs once the loop device is known
        "{ [ -n \"$ILOOP\" ] && { partprobe \"$ILOOP\" 2>/dev/null; "
        "for _i in $(seq 1 10); do [ -b \"${ILOOP}p1\" ] && break; sleep 1; "
        "partprobe \"$ILOOP\" 2>/dev/null; done; true; }; }; "
        "[ -b \"${ILOOP}p1\" ] && "
        "mkfs.fat -F 32 -n OPENCORE ${ILOOP}p1 >/dev/null && "
        'mount -o nodev,nosuid,noexec "${ILOOP}p1" "$IMNT" && '
        # FAT stores no owners: -a fails when the tree sits on root-squashed
        # NFS (files owned by nobody), which silently forced the stale prebuilt.
        f"cp -r {qt}/. $IMNT/ && "
        "umount $IMNT && losetup -d $ILOOP && ILOOP=''"
    )


def pins_stamp() -> str:
    """What a locally assembled image was built from: the sorted pinned SHA-256s.

    The bash installer writes the same text (oc_pins_stamp), so either tool
    accepts the other's image and both rebuild once a pin moves."""
    return "".join(f"{sha}\n" for sha in sorted(c.sha256 for c in OC_COMPONENTS.values()))


def stamp_path(iso: Path) -> Path:
    return iso.with_name(iso.name + ".pins")


def image_receipt(iso: Path) -> dict:
    return {
        "sha256": _sha256(iso),
        "components": component_manifest(),
        "recipe_sha256": _sha256(Path(__file__)),
        "package_inputs": {name: hashlib.sha256(data).hexdigest() for name, data in _repo_inputs().items()},
    }


def is_current(iso: Path) -> bool:
    """True when *iso* was assembled locally from the current pins."""
    try:
        receipt = json.loads(iso.with_name(iso.name + ".sha256.json").read_text())
        return (not iso.is_symlink() and stamp_path(iso).read_text() == pins_stamp()
                and receipt == image_receipt(iso))
    except (OSError, ValueError, KeyError, TypeError):
        return False


def build_opencore_iso(dest_dir: Path, on_progress: ProgressCallback = None) -> Path:
    """Assemble the OpenCore ISO from pinned components into *dest_dir*."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    iso = dest_dir / _OPENCORE_UNIVERSAL
    # mkdtemp: 0700 with an unpredictable name, so a hostile sibling in a
    # user-chosen iso_dir cannot pre-create or race the assembly tree. Kept
    # inside dest_dir so the final rename stays on one filesystem.
    work_dir = Path(tempfile.mkdtemp(prefix=".oc-build-", dir=dest_dir))
    iso_tmp = work_dir / "opencore.part"
    try:
        tree = assemble_efi_tree(dest_dir, work_dir, on_progress)
        result = get_proxmox_adapter().run(["bash", "-c", _iso_build_script(tree, iso_tmp)])
        if not result.ok or not iso_tmp.exists():
            iso_tmp.unlink(missing_ok=True)
            raise DownloadError(f"OpenCore image build failed: {result.output}")
        pins = work_dir / "pins"
        receipt = work_dir / "receipt"
        pins.write_text(pins_stamp())
        receipt.write_text(json.dumps(image_receipt(iso_tmp), sort_keys=True))
        published = []
        try:
            for src, dest in ((pins, stamp_path(iso)), (receipt, iso.with_name(iso.name + ".sha256.json")), (iso_tmp, iso)):
                os.link(src, dest)
                published.append(dest)
        except OSError as exc:
            for dest in published:
                dest.unlink()
            raise DownloadError("OpenCore cache already exists or cannot be written") from exc
        log.info("Assembled OpenCore ISO at %s", iso)
        return iso
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)


def ensure_opencore_iso(
    macos: str,
    dest_dir: Path,
    on_progress: ProgressCallback = None,
    force: bool = False,
) -> Path:
    """Reuse a verified local image or build one from pinned components."""
    iso = dest_dir / _OPENCORE_UNIVERSAL
    if iso.exists() or iso.is_symlink():
        if not force and is_current(iso):
            return iso
        raise ChecksumError("OpenCore cache exists; quarantine the image and receipts before rebuilding")
    return build_opencore_iso(dest_dir, on_progress)


def component_manifest() -> list[dict]:
    return [{"name": name, "version": comp.version, "url": comp.url, "sha256": comp.sha256}
            for name, comp in OC_COMPONENTS.items()]


def ensure_amfipass(dest_dir: Path, on_progress: ProgressCallback = None) -> Path:
    """Return the verified AMFIPass release zip, downloading it when missing.

    A checksum mismatch raises ChecksumError and is never retried or
    downgraded, same as the base image components."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    return _fetch_component("AMFIPass", AMFIPASS, dest_dir, on_progress)


def ensure_component(name: str, dest_dir: Path, on_progress: ProgressCallback = None) -> Path:
    """Return the verified release zip of a pinned OpenCore component (Lilu, WhateverGreen, ...), downloading it
    when missing. A checksum mismatch raises ChecksumError and is never retried."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    return _fetch_component(name, OC_COMPONENTS[name], dest_dir, on_progress)


class IgpuAssets(dict):
    """name -> downloaded path; `picks` holds the chosen WhateverXe and Graphics releases."""

    picks: dict


def ensure_igpu_assets(dest_dir: Path, rom_key: str | None, on_progress: ProgressCallback = None,
                       wex: str = igpu_engine.LATEST, graphics: str = igpu_engine.LATEST,
                       get=None) -> IgpuAssets:
    """Download (and verify) everything the iGPU setup needs: the two kext zips, the option ROM for
    *rom_key* and the WhateverXe Graphics package. *wex* and *graphics* are "latest" or a release tag.
    Raises igpu_engine.ReleaseError when GitHub cannot be asked or a release cannot be verified, and
    ChecksumError on a hash mismatch."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    picks = igpu_engine.select_assets(wex, graphics, get)
    wanted = {"whateverxe": Component(picks["whateverxe"]["version"], picks["whateverxe"]["url"],
                                      picks["whateverxe"]["sha256"]),
              "amfipass": AMFIPASS_MOD}
    if rom_key:   # an update of a Mac that has its ROM on the host already needs none
        wanted["rom"] = IGPU_ROMS[rom_key]
    wanted["graphics"] = Component(picks["graphics"]["version"], picks["graphics"]["url"], picks["graphics"]["sha256"])
    assets = IgpuAssets({name: _fetch_component(name, comp, dest_dir, on_progress) for name, comp in wanted.items()})
    assets.picks = picks
    return assets
