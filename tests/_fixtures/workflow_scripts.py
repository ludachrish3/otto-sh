"""The shell a workflow job runs, for the tests that read what a job's commands are."""

import re


def run_scripts(job: dict) -> "list[str]":
    """Return the script of each run step of *job*, with the job's own ``env`` values filled in.

    A job may name a command once in its ``env`` and run it as ``$NAME``: a reader that looks for
    the command's text finds it all the same.
    """
    env = {name: str(value) for name, value in (job.get("env") or {}).items()}
    named = re.compile(r"\$(?:\{(\w+)\}|(\w+))")
    return [
        named.sub(lambda m: env.get(m.group(1) or m.group(2), m.group(0)), str(step["run"]))
        for step in job.get("steps", [])
        if "run" in step
    ]
