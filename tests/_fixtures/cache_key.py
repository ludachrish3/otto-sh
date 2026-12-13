"""Hashable snapshots of test inputs, including mutable tables inside tuples."""


def snapshot(value: object) -> object:
    """Keep order and container type, and retain references to functions and immutable leaves."""
    if isinstance(value, dict):
        return dict, tuple((snapshot(k), snapshot(v)) for k, v in value.items())
    if isinstance(value, (tuple, list)):
        return type(value), tuple(snapshot(item) for item in value)
    if isinstance(value, (set, frozenset)):
        return type(value), frozenset(snapshot(item) for item in value)
    return value
