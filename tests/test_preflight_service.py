from osx_proxmox_next.preflight import PreflightCheck
from osx_proxmox_next.services.preflight_service import run_preflight_worker


def test_report_missing_packages_without_running_fixes(monkeypatch):
    checks = [PreflightCheck("dmg2img available", False, "Install from the signed Debian repository")]
    monkeypatch.setattr("osx_proxmox_next.services.preflight_service.run_preflight", lambda: checks)
    monkeypatch.setattr("osx_proxmox_next.preflight.install_missing_packages",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("preflight attempted APT")))
    assert run_preflight_worker() == checks
