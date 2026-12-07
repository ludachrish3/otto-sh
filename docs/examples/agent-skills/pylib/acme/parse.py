"""Parse `df -P` output into one record per filesystem."""

from dataclasses import dataclass


@dataclass(frozen=True)
class DiskUsage:
    """One filesystem's line of `df -P`: sizes in KiB."""

    filesystem: str
    used_kb: int
    available_kb: int
    mount: str


def parse_df(output: str) -> list[DiskUsage]:
    """Return one DiskUsage per line of `df -P` output, skipping its header."""
    rows = []
    for line in output.splitlines()[1:]:
        filesystem, _size, used, available, _capacity, mount = line.split(maxsplit=5)
        rows.append(DiskUsage(filesystem, int(used), int(available), mount))
    return rows
