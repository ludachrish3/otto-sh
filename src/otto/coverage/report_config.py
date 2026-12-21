"""``[coverage.report]`` runtime resolution — render thresholds and the floor.

Mirrors :mod:`otto.coverage.tiers`: the pydantic spec
(:class:`otto.models.settings.CoverageReportSpec`) validates the block at
settings-parse time; this module re-reads the raw dict at report time.
"""

import math
from typing import Any

from .store.model import Breakdown, Thresholds
from .tickets import TicketSpec, load_ticket_spec  # noqa: F401 — re-export for reporter


def load_report_thresholds(cov_config: dict[str, Any]) -> Thresholds:
    """Build render thresholds from a raw ``[coverage]`` settings dict."""
    report = cov_config.get("report") or {}
    return Thresholds(
        high=float(report.get("high", 80.0)),
        medium=float(report.get("medium", 70.0)),
    )


def load_fail_under(cov_config: dict[str, Any]) -> float | None:
    """Read ``[coverage.report] fail_under`` from a raw ``[coverage]`` dict; ``None`` when unset."""
    floor = (cov_config.get("report") or {}).get("fail_under")
    return None if floor is None else float(floor)


def resolve_breakdown(
    cov_config: dict[str, Any], *, contexts: bool | None = None, products: bool | None = None
) -> Breakdown:
    """Resolve the report's breakdown choice: ``[coverage.report]``, then the CLI flags.

    The only place the settings and the ``--contexts``/``--products`` flags
    combine. Both default on; a flag that is not ``None`` wins over the setting.
    """
    report = cov_config.get("report") or {}
    return Breakdown(
        contexts=report.get("contexts", True) if contexts is None else contexts,
        products=report.get("products", True) if products is None else products,
    )


_HALF = 0.5
"""A fraction at or above which :func:`printed_pct` rounds up."""


def printed_pct(pct: float) -> float:
    """Round a coverage percentage to the one decimal place otto prints, half up.

    The same rule as the HTML report's ``fmtPct`` (``web/src/covapp/stats.ts``),
    so the total a command logs, the report's summary and the ``fail_under``
    floor agree on a tie such as 72.25%.

    >>> from otto.coverage.report_config import printed_pct
    >>> printed_pct(72.25), printed_pct(72.24), printed_pct(79.96)
    (72.3, 72.2, 80.0)
    """
    # Not floor(x + 0.5): that sum rounds 0.49999999999999994 up to 1, which JS's
    # Math.round does not. x minus its floor is exact, so the comparison is too.
    tenths = pct * 10
    whole = math.floor(tenths)
    return (whole + (1 if tenths - whole >= _HALF else 0)) / 10
