"""A property of the parser: whatever rows df prints, parse_df reads them back."""

from acme.parse import DiskUsage, parse_df
from hypothesis import given
from hypothesis import strategies as st

devices = st.from_regex(r"/[a-z0-9_/]{0,20}", fullmatch=True)
# A mount point may hold a space, the character df's columns are split on: generate it.
mounts = st.from_regex(r"/[a-z0-9_/ ]{0,20}", fullmatch=True)
kib = st.integers(min_value=0, max_value=2**40)
rows = st.lists(st.builds(DiskUsage, devices, kib, kib, mounts))


def render(usages: list[DiskUsage]) -> str:
    """Print usages the way `df -P` does: a header, then one line per filesystem."""
    lines = ["Filesystem 1024-blocks Used Available Capacity Mounted on"]
    for u in usages:
        size = u.used_kb + u.available_kb
        lines.append(f"{u.filesystem} {size} {u.used_kb} {u.available_kb} 0% {u.mount}")
    return "\n".join(lines)


@given(rows)
def test_parse_df_reads_back_what_df_prints(usages: list[DiskUsage]) -> None:
    """A plain `def`, and no per-test fixture: Hypothesis runs it once per example."""
    assert parse_df(render(usages)) == usages
