"""Print pytest's -o override for a leg whose data another leg reports."""

from pathlib import Path

try:
    import tomllib
except ModuleNotFoundError:  # Python 3.10
    import tomli as tomllib


def data_only_override() -> str:
    """Keep every suite default except the intermediate terminal report.

    pytest-cov adds reports together. Appending --cov-report= to the command
    line leaves term-missing active, so replace it in the original addopts.
    """
    config = tomllib.loads((Path(__file__).resolve().parents[1] / "pyproject.toml").read_text())
    defaults = config["tool"]["pytest"]["ini_options"]["addopts"]
    return "addopts=" + defaults.replace("--cov-report term-missing", "--cov-report=")


if __name__ == "__main__":
    print(data_only_override())
