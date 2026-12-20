"""The survey engine's scripted tiers: a unix host, its userland and each seam's stand-in."""

from pathlib import Path

from otto.host.element import Element
from otto.host.login_proxy import Cred
from otto.host.options import FtpOptions, SshOptions, TelnetOptions
from otto.host.survey.own_commands import OwnCommandsCheck
from otto.host.unix_host import UnixHost
from otto.logger.mode import LogMode
from otto.result import CommandResult
from otto.utils import Status

FIX = Path(__file__).parent / "_fixtures"
CREDS = [Cred(login="admin", password="pw")]


def unix(**extra):
    extra.setdefault("ssh_options", SshOptions(port=1))
    extra.setdefault("telnet_options", TelnetOptions(port=1))
    extra.setdefault("ftp_options", FtpOptions(port=1))
    extra.setdefault("valid_terms", ["ssh", "telnet"])
    extra.setdefault("valid_transfers", ["scp", "sftp", "ftp", "nc", "shell"])
    extra.setdefault("transfer", extra["valid_transfers"][0])
    extra.setdefault("creds", list(CREDS))
    return UnixHost(
        element=Element(name="u1"), name="u1", ip="127.0.0.1", log=LogMode.QUIET, **extra
    )


class Userland:
    def __init__(self, *, elevation="sudo", scp="present", nc="present", settled=True):
        self.elevation, self._scp, self._nc, self._settled = elevation, scp, nc, settled
        self.resolved = False

    async def resolve(self):
        self.resolved = True

    def is_settled(self, *, name):
        return self._settled

    def _sudo_refused_by(self, *, login):
        return False

    def has_applet(self, *, applet):
        return {"scp": self._scp, "nc": self._nc}[applet]


def row(survey, protocol, port):
    return next(v for v in survey.verdicts if v.protocol == protocol and v.port == port)


async def no_rung_exec(self, cmd, **kw):
    return CommandResult(status=Status.Success, output="", retcode=0)


def own_commands_seam(calls: list):
    """The own-command check, scripted: it records the vantage and runs nothing on the host."""

    async def check(host, deadline, *, vantage):
        calls.append(vantage)
        return OwnCommandsCheck(vantage, "passed", "", "passed", (), "")

    return check
