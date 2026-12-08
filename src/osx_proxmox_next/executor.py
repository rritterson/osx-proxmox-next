from __future__ import annotations

import json
import os
import re
import socket
import sys
import tempfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from collections.abc import Callable
from typing import Optional

from .infrastructure import ProxmoxAdapter, get_proxmox_adapter
from .domain import PlanStep
from .install_guard import trusted_directory


@dataclass
class StepResult:
    title: str
    command: str
    ok: bool
    returncode: int
    output: str


@dataclass
class ApplyResult:
    ok: bool
    results: list[StepResult]
    log_path: Path | None


StepCallback = Callable[[int, int, PlanStep, Optional[StepResult]], None]


def _install_failure_reason(step: PlanStep, returncode: int, output: str) -> str:
    if step.argv[1:4] == ["-I", "-m", "osx_proxmox_next.install_guard"] and output.startswith("Install preflight refused: "):
        return output.splitlines()[0][:512]
    return f"{step.title} exited with status {returncode}"


def _install_guard_step(steps: list[PlanStep]) -> PlanStep:
    """Find the integrity gate before any step with side effects."""
    for step in steps:
        if len(step.argv) >= 9 and step.argv[1:4] == ["-I", "-m", "osx_proxmox_next.install_guard"]:
            return step
        if step.argv[:1] != ["echo"]:
            break
    raise ValueError("Installation audit requires an authenticated install plan")


def apply_plan(
    steps: list[PlanStep],
    execute: bool = False,
    adapter: ProxmoxAdapter | None = None,
    on_step: StepCallback | None = None,
    install_audit: bool = False,
    record_preview: bool = False,
) -> ApplyResult:
    if not execute:
        previews = []
        for idx, step in enumerate(steps, start=1):
            if on_step:
                on_step(idx, len(steps), step, None)
            result = StepResult(step.title, step.command, True, 0, f"[DRY-RUN] {step.title}: {step.command}")
            previews.append(result)
            if on_step:
                on_step(idx, len(steps), step, result)
        log_path = None
        if record_preview:
            # Preserve an explicitly requested report for existing preview callers.
            out_dir = Path.cwd() / "generated" / "logs"
            out_dir.mkdir(parents=True, exist_ok=True)
            fd, name = tempfile.mkstemp(prefix="apply-", suffix=".log", dir=out_dir)
            log_path = Path(name)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                for preview in previews:
                    handle.write(preview.output + "\n")
        return ApplyResult(ok=True, results=previews, log_path=log_path)

    out_dir = Path.cwd() / "generated" / "logs"
    if install_audit:
        guard_step = _install_guard_step(steps)
        guard = guard_step.argv
        out_dir = Path(guard[4])
        vmid, storage, bridge = guard[6:9]
        trusted_directory(out_dir)
        owned_volume = re.compile(
            rf"(?m)^(?:ide\d+|virtio\d+|efidisk0|unused\d+):\s*"
            rf"({re.escape(storage)}:(?:{vmid}/)?vm-{vmid}-disk-\d+(?:\.[a-z0-9]+)?)(?=,|\s|$)"
        )
    else:
        out_dir.mkdir(parents=True, exist_ok=True)
    fd, path = tempfile.mkstemp(prefix="apply-", suffix=".log", dir=out_dir)
    log_path = Path(path)

    if adapter is None:
        adapter = get_proxmox_adapter()
    runtime = adapter
    results: list[StepResult] = []
    total = len(steps)

    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(f"{datetime.now(timezone.utc).isoformat()} start execute=True\n")
        if install_audit:
            marker = Path(sys.prefix).parent / ".installed"
            source = marker.read_text().strip() if marker.is_file() else "unrecorded"
            if len(source) != 40 or any(c not in "0123456789abcdef" for c in source):
                source = "unrecorded"
            handle.write(f"source_commit={source}\n")
            node = socket.gethostname().split(".")[0]
            handle.write(f"run_id={log_path.stem} vmid={vmid} storage={storage} bridge={bridge} node={node!r}\n")
            owns_vm = False
            handle.flush()
        for idx, step in enumerate(steps, start=1):
            if on_step:
                on_step(idx, total, step, None)
            try:
                cmd_result = runtime.run(step.argv)
            except (Exception, KeyboardInterrupt) as exc:
                if install_audit:
                    handle.write(f"disposition=interrupted step={step.title!r} reason={type(exc).__name__}\n")
                raise
            if install_audit:
                timestamp = datetime.now(timezone.utc).isoformat()
                handle.write(f"{timestamp} step={step.title!r} returncode={cmd_result.returncode}\n")
                if step is guard_step and cmd_result.ok:
                    try:
                        evidence = json.loads(cmd_result.output)
                    except ValueError:
                        handle.write("disposition=failed reason='Invalid installation evidence'\n")
                        raise
                    handle.write(f"verified_artifacts={json.dumps(evidence, sort_keys=True)}\n")
                if step.argv[:3] == ["qm", "create", vmid] and cmd_result.ok:
                    owns_vm = True
                if owns_vm and step.argv[:1] == ["qm"]:
                    observed = runtime.run(["qm", "config", vmid])
                    if observed.ok:
                        handle.write(f"owned_volumes={json.dumps(sorted(set(owned_volume.findall(observed.output))))}\n")
                    else:
                        handle.write(f"volume_inventory_returncode={observed.returncode}\n")
            else:
                handle.write(f"## {step.title}\n$ {step.command}\n{cmd_result.output}\n")
            handle.flush()
            result = StepResult(
                title=step.title,
                command=step.command,
                ok=cmd_result.ok,
                returncode=cmd_result.returncode,
                output=cmd_result.output,
            )
            results.append(result)
            if on_step:
                on_step(idx, total, step, result)
            if not cmd_result.ok:
                reason = f" reason={_install_failure_reason(step, cmd_result.returncode, cmd_result.output)!r}" if install_audit else ""
                handle.write(f"{datetime.now(timezone.utc).isoformat()} disposition=failed{reason}\n")
                return ApplyResult(ok=False, results=results, log_path=log_path)

        handle.write(f"{datetime.now(timezone.utc).isoformat()} disposition=complete\n")
    return ApplyResult(ok=True, results=results, log_path=log_path)
