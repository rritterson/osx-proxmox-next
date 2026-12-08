from __future__ import annotations

import logging
from collections.abc import Callable

from ..preflight import PreflightCheck, run_preflight

log = logging.getLogger(__name__)

__all__ = ["run_preflight_worker"]


def run_preflight_worker(
    on_status: Callable[[str], None] | None = None,
) -> list[PreflightCheck]:
    """Report host requirements without installing packages."""
    return run_preflight()
