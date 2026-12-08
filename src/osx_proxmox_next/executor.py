from __future__ import annotations

import json
import os
import sys
import tempfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from collections.abc import Callable
from typing import Optional

from .infrastructure import ProxmoxAdapter, get_proxmox_adapter
from .domain import PlanStep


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
        # Keep the live log in the already approved cache. Do not create files
        # relative to an administrator's potentially untrusted current directory.
        from .install_guard import trusted_directory
        out_dir = Path(steps[0].argv[4])
        trusted_directory(out_dir)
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
        for idx, step in enumerate(steps, start=1):
            if on_step:
                on_step(idx, total, step, None)
            cmd_result = runtime.run(step.argv)
            if install_audit:
                timestamp = datetime.now(timezone.utc).isoformat()
                handle.write(f"{timestamp} step={step.title!r} returncode={cmd_result.returncode}\n")
                if idx == 1 and cmd_result.ok:
                    handle.write(f"verified_artifacts={json.dumps(json.loads(cmd_result.output), sort_keys=True)}\n")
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
                handle.write(f"{datetime.now(timezone.utc).isoformat()} disposition=failed\n")
                return ApplyResult(ok=False, results=results, log_path=log_path)

        handle.write(f"{datetime.now(timezone.utc).isoformat()} disposition=complete\n")
    return ApplyResult(ok=True, results=results, log_path=log_path)
