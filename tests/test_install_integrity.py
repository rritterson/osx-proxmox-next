from __future__ import annotations

import hashlib
import json
import os
import stat
from types import SimpleNamespace
import subprocess
import zipfile
from pathlib import Path

import pytest

from osx_proxmox_next import downloader, install_guard, recovery_verify
from osx_proxmox_next.cli import run_cli
from osx_proxmox_next.domain import VmConfig
from osx_proxmox_next.executor import apply_plan
from osx_proxmox_next.infrastructure import CommandResult
from osx_proxmox_next.oc_builder import _extract_zip_subtree
from osx_proxmox_next.planner import build_plan


@pytest.fixture(autouse=True)
def _normal_linux_root_ownership(monkeypatch):
    # Some container mounts expose / and /tmp as nobody. PVE uses uid 0.
    real = Path.lstat

    def lstat(path, *args, **kwargs):
        mode = real(path, *args, **kwargs)
        if path in (Path("/"), Path("/tmp")):
            return SimpleNamespace(st_uid=0, st_mode=mode.st_mode, st_nlink=mode.st_nlink)
        return mode

    monkeypatch.setattr(Path, "lstat", lstat)


@pytest.fixture
def signed_recovery(tmp_path, monkeypatch):
    """Sign synthetic chunks with a disposable RSA-2048 key using OpenSSL."""
    key = tmp_path / "test-key.pem"
    subprocess.run(["openssl", "genpkey", "-algorithm", "RSA", "-pkeyopt", "rsa_keygen_bits:2048",
                    "-out", str(key)], check=True, capture_output=True)
    modulus = subprocess.check_output(["openssl", "rsa", "-in", str(key), "-noout", "-modulus"])
    monkeypatch.setattr(recovery_verify, "APPLE_EFI_ROM_KEY_1", int(modulus.split(b"=")[1], 16))
    parts = (b"first synthetic chunk", b"second synthetic chunk")
    signed = recovery_verify.HEADER.pack(b"CNKL", 36, 1, 1, 1, len(parts), 36, 36 + 36 * len(parts))
    signed += b"".join(recovery_verify.CHUNK.pack(len(p), hashlib.sha256(p).digest()) for p in parts)
    signature = subprocess.check_output(["openssl", "dgst", "-sha256", "-sign", str(key)], input=signed)
    dmg, chunks = tmp_path / "recovery.dmg", tmp_path / "recovery.chunklist"
    dmg.write_bytes(b"".join(parts))
    chunks.write_bytes(signed + signature[::-1])
    return dmg, chunks


@pytest.mark.parametrize("fault", ["signature", "malformed", "unsigned", "short", "mismatch", "extra"])
def test_bad_recovery_rejected_before_converter(signed_recovery, fault, monkeypatch, tmp_path):
    dmg, chunks = signed_recovery
    if fault == "signature":
        chunks.write_bytes(chunks.read_bytes()[:-1] + bytes([chunks.read_bytes()[-1] ^ 1]))
    elif fault == "malformed":
        chunks.write_bytes(b"CNKL")
    elif fault == "unsigned":
        data = bytearray(chunks.read_bytes())
        data[10] = 2
        chunks.write_bytes(data)
    elif fault == "short":
        dmg.write_bytes(dmg.read_bytes()[:-1])
    elif fault == "mismatch":
        dmg.write_bytes(b"x" + dmg.read_bytes()[1:])
    else:
        dmg.write_bytes(dmg.read_bytes() + b"x")
    monkeypatch.setattr(downloader, "get_proxmox_adapter", lambda: pytest.fail("converter reached"))
    cache = tmp_path / "cache"
    cache.mkdir()
    with pytest.raises(downloader.DownloadError, match="authentication failed"):
        downloader.import_recovery("tahoe", cache, dmg, chunks)
    assert list(cache.iterdir()) == []


def test_signed_recovery_import_and_tampered_cache(signed_recovery, monkeypatch, tmp_path):
    class Converter:
        def run(self, argv):
            assert argv[0] == "dmg2img"
            Path(argv[2]).write_bytes(b"raw image")
            return CommandResult(True, 0, "")

    monkeypatch.setattr(downloader, "get_proxmox_adapter", Converter)
    cache = tmp_path / "cache"
    cache.mkdir()
    raw = downloader.import_recovery("tahoe", cache, *signed_recovery)
    assert downloader.download_recovery("tahoe", cache) == raw
    receipt = json.loads(raw.with_name(raw.name + ".verified.json").read_text())
    assert receipt["chunks"] == 2
    raw.write_bytes(b"changed")
    with pytest.raises(downloader.DownloadError, match="integrity mismatch"):
        downloader.download_recovery("tahoe", cache)


def test_reject_zip_symlink(tmp_path):
    path = tmp_path / "Kext.zip"
    member = zipfile.ZipInfo("Kext/alias")
    member.create_system = 3
    member.external_attr = (stat.S_IFLNK | 0o777) << 16
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(member, "elsewhere")
    with pytest.raises(downloader.DownloadError, match="Unsafe archive"):
        _extract_zip_subtree(path, "Kext/", tmp_path / "work")
    assert not (tmp_path / "work").exists()


@pytest.mark.parametrize("fault", ["symlink", "writable", "relative", "traversal", "filesystem-root"])
def test_unsafe_cache_directory_rejected(tmp_path, fault):
    cache = tmp_path / "cache"
    cache.mkdir()
    if fault == "symlink":
        alias = tmp_path / "alias"
        alias.symlink_to(cache)
        cache = alias
    elif fault == "writable":
        cache.chmod(0o777)
    elif fault == "relative":
        cache = Path("cache")
    elif fault == "traversal":
        cache = cache / ".."
    else:
        cache = Path("/")
    with pytest.raises(ValueError):
        install_guard.trusted_directory(cache)


@pytest.mark.parametrize("output,ok", [("VM 901 already exists", False), ("unexpected", True)])
def test_existing_or_unknown_vmid_rejected_before_storage(output, ok):
    class Adapter:
        def run(self, argv):
            assert argv[2] == "/cluster/nextid"
            return CommandResult(ok, 0 if ok else 1, output)

    with pytest.raises(ValueError, match="unused cluster-wide"):
        install_guard.check_target(901, "local-rbd", "vmbr3", False, Adapter())


def _cli_args(cache):
    return ["apply", "--profile", "headless-ci", "--vmid", "901", "--name", "mac-ci",
            "--bridge", "vmbr3", "--vlan", "87", "--storage", "ci-rbd", "--iso-dir", str(cache)]


def test_headless_preview_does_not_touch_cache_or_run_apply(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr("osx_proxmox_next.cli.apply_plan", lambda *a, **k: pytest.fail("execution reached"))
    cache = tmp_path / "uncreated"
    assert run_cli(_cli_args(cache)) == 0
    output = capsys.readouterr().out
    assert "4 cores, 8192 MiB RAM, 100 GiB" in output
    assert ",tag=87,firewall=1,link_down=1" in output
    assert "qm start 901" not in output
    assert "--machine q35 --bios ovmf" in output
    assert "--agent enabled=0 --onboot 0" in output
    assert "DmgLoading" in output and "Signed" in output
    assert not cache.exists()


@pytest.mark.parametrize("flag,invalid", [("--vlan", "0"), ("--bridge", "vmbr3,tag=87"),
                                        ("--storage", "pool:other"), ("--iso-dir", "relative")])
def test_headless_refuses_ambiguous_or_unsafe_values(tmp_path, flag, invalid):
    args = _cli_args(tmp_path)
    args[args.index(flag) + 1] = invalid
    assert run_cli(args) == 2


def test_install_audit_logs_evidence_and_failure_without_command_output(tmp_path):
    evidence = {"recovery": {"dmg_sha256": "c" * 64}}
    calls = []

    class Adapter:
        def run(self, argv):
            calls.append(argv)
            if len(calls) == 1:
                return CommandResult(True, 0, json.dumps(evidence))
            return CommandResult(False, 1, "sensitive diagnostic output")

    config = VmConfig(901, "mac-ci", "tahoe", 4, 8192, 100, "vmbr3", "ci-rbd", iso_dir=str(tmp_path))
    result = apply_plan(build_plan(config), execute=True, adapter=Adapter(), install_audit=True)
    assert len(calls) == 2
    assert not result.ok
    assert result.log_path is not None
    log = result.log_path.read_text()
    assert "disposition=failed" in log
    assert "vmid=901 storage=ci-rbd bridge=vmbr3" in log
    assert "reason=" in log
    assert "source_commit=" in log
    assert "c" * 64 in log
    assert "sensitive diagnostic output" not in log
    assert os.stat(result.log_path).st_mode & 0o777 == 0o600


def test_install_audit_inventory_only_records_the_owned_volumes(tmp_path):
    class Adapter:
        def run(self, argv):
            if "osx_proxmox_next.install_guard" in argv:
                return CommandResult(True, 0, '{"target":{"node":"test-node","vmid":901}}')
            if argv[:2] == ["qm", "config"]:
                return CommandResult(True, 0, "ide0: ci-rbd:vm-901-disk-0,size=1G\n"
                                     "ide2: ci-rbd:vm-902-disk-4,size=3G\n"
                                     "unused0: ci-rbd:vm-901-disk-1\n")
            return CommandResult(True, 0, "")

    config = VmConfig(901, "mac-ci", "tahoe", 4, 8192, 100, "vmbr3", "ci-rbd", iso_dir=str(tmp_path))
    result = apply_plan(build_plan(config), execute=True, adapter=Adapter(), install_audit=True)
    assert result.ok and result.log_path is not None
    log = result.log_path.read_text()
    assert '"node": "test-node"' in log and "run_id=" in log
    assert 'owned_volumes=["ci-rbd:vm-901-disk-0", "ci-rbd:vm-901-disk-1"]' in log
    assert "vm-902-disk-4" not in log
