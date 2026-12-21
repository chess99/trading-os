"""Two-layer composable valuation kernels for Trading OS (pure Python stdlib)."""

from __future__ import annotations

import hashlib
from pathlib import Path

KERNEL_VERSION = "1.2.1"

_KERNEL_FILES = ("__init__.py", "primitives.py", "runners.py")


def kernel_manifest_sha256() -> str:
    """Return a deterministic SHA-256 digest covering all kernel source modules."""
    here = Path(__file__).resolve().parent
    hasher = hashlib.sha256()
    for name in _KERNEL_FILES:
        path = here / name
        if path.is_file():
            hasher.update(name.encode("utf-8"))
            hasher.update(b"\0")
            hasher.update(path.read_bytes())
            hasher.update(b"\0")
    return hasher.hexdigest()


from .primitives import (  # noqa: E402
    CURRENCY_RF_ANCHORS,
    DISCOUNT_RATE_SCHEDULE_AS_OF,
    SCENARIO_NAMES,
    assert_scenario_monotonicity,
    audit_discount_rate,
    build_standard_output,
    cents,
    diluted_shares,
    gordon_terminal_value,
    present_value,
    reference_discount_rate_band,
    two_stage_terminal_value,
)
from .runners import (  # noqa: E402
    dispatch_kernel,
    run_ah_fx_adapter,
    run_buyback_total_yield,
    run_cyclical_cost_curve,
    run_dividend_dcf_v1,
    run_growth_terminal_matrix,
    run_kernel_cli,
)

__all__ = [
    "CURRENCY_RF_ANCHORS",
    "DISCOUNT_RATE_SCHEDULE_AS_OF",
    "KERNEL_VERSION",
    "SCENARIO_NAMES",
    "assert_scenario_monotonicity",
    "audit_discount_rate",
    "build_standard_output",
    "cents",
    "diluted_shares",
    "dispatch_kernel",
    "gordon_terminal_value",
    "kernel_manifest_sha256",
    "present_value",
    "reference_discount_rate_band",
    "run_ah_fx_adapter",
    "run_buyback_total_yield",
    "run_cyclical_cost_curve",
    "run_dividend_dcf_v1",
    "run_growth_terminal_matrix",
    "run_kernel_cli",
    "two_stage_terminal_value",
]
