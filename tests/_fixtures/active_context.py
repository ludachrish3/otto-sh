"""The run context a test installs around a block."""

import contextlib
import dataclasses
from pathlib import Path

from otto.invocation import current_policy
from otto.labs.loader import Lab
from otto.run_context import OttoContext, reset_context, set_context


@contextlib.contextmanager
def active_context(
    lab=None,
    *,
    dry_run: bool = False,
    log_command_output: bool = True,
    output_dir: "Path | None" = None,
    **kwargs,
):
    """Install an OttoContext for the duration of the block (test helper).

    The three run flags become the context's policy (``OttoContext`` takes
    them only through ``policy=``), copying the current variant and teardown
    deadline as a policy-less context does.
    """
    policy = dataclasses.replace(
        current_policy(),
        dry_run=dry_run,
        log_command_output=log_command_output,
        output_dir=output_dir,
    )
    lab = lab if lab is not None else Lab(name="test")
    token = set_context(OttoContext(lab=lab, policy=policy, **kwargs))
    try:
        yield
    finally:
        reset_context(token)
