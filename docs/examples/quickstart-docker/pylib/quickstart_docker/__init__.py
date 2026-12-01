"""The docker track's project code: the test helpers (``tools``) and the options classes.

otto imports this module at startup (``init`` in ``.otto/settings.toml``), so
the options classes it registers put their flags on the commands they name.
"""

import logging

import otto
from otto import OttoContext
from otto.instructions import instruction

# doc: begin option-registrations
# The four options classes of options.py, registered by name: otto imports
# that module only under a command that offers their flags.
otto.register_options("quickstart_docker.options:DockerOptions", verbs=otto.EVERY_VERB)
otto.register_options("quickstart_docker.options:DockerSuiteOptions", verbs=["test"])
otto.register_options("quickstart_docker.options:DockerRunOptions", verbs=["run"])
otto.register_options("quickstart_docker.options:DockerGreetOptions", verbs=["run docker-greet"])

logger = logging.getLogger(__name__)


@instruction("docker-greet")
async def greet(ctx: OttoContext) -> None:
    """Greet someone, with no host.

    It takes ``--docker-greeting`` (every command), ``--docker-loud`` (every
    instruction) and ``--docker-name`` (this instruction alone).
    """
    from .options import DockerGreetOptions, DockerOptions, DockerRunOptions

    greeting = ctx.options(DockerOptions).docker_greeting
    text = f"{greeting}, {ctx.options(DockerGreetOptions).docker_name}"
    logger.info(text.upper() if ctx.options(DockerRunOptions).docker_loud else text)


@instruction("docker-wave")
async def wave(ctx: OttoContext) -> None:
    """Log the greeting alone, with no host.

    It takes ``--docker-greeting`` and ``--docker-loud``; ``--docker-name`` is
    ``docker-greet``'s alone.
    """
    from .options import DockerOptions, DockerRunOptions

    text = ctx.options(DockerOptions).docker_greeting
    logger.info(text.upper() if ctx.options(DockerRunOptions).docker_loud else text)


# doc: end option-registrations
