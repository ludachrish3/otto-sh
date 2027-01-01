import dataclasses

import pytest
from pydantic import ValidationError

from otto.host.option_specs import (
    OPTION_SPEC_RUNTIME_PAIRS,
    ConsoleOptionsSpec,
    FtpOptionsSpec,
    NcOptionsSpec,
    RebootOptionsSpec,
    ScpOptionsSpec,
    SftpOptionsSpec,
    SnmpOptionsSpec,
    SshOptionsSpec,
    TelnetOptionsSpec,
    TftpOptionsSpec,
    UserlandOptionsSpec,
)
from otto.host.options import (
    ConsoleOptions,
    FtpOptions,
    LocalPortForward,
    NcOptions,
    RebootOptions,
    RemotePortForward,
    ScpOptions,
    SftpOptions,
    SnmpOptions,
    SocksForward,
    SshOptions,
    TelnetOptions,
    TftpOptions,
    UserlandOptions,
)
from otto.models.base import OttoModel


class _Sample(OttoModel):
    x: int = 1


def test_otto_model_forbids_unknown_fields():
    # extra='forbid' surfaces the offending key — pin it, so a complaint about
    # some *other* field can never stand in for the rejection under test.
    with pytest.raises(
        ValidationError, match=r"(?m)^nope\n\s+Extra inputs are not permitted"
    ) as exc:
        _Sample(x=1, nope=2)
    assert "nope" in str(exc.value)


def test_otto_model_accepts_known_fields():
    assert _Sample(x=5).x == 5


def test_local_port_forward_from_dict_and_positional():
    fwd = LocalPortForward(
        listen_host="127.0.0.1", listen_port=8080, dest_host="10.0.0.1", dest_port=80
    )
    assert fwd == LocalPortForward(
        listen_host="127.0.0.1", listen_port=8080, dest_host="10.0.0.1", dest_port=80
    )


def test_remote_port_forward_from_dict_and_positional():
    fwd = RemotePortForward(
        listen_host="0.0.0.0", listen_port=2222, dest_host="127.0.0.1", dest_port=22
    )
    assert fwd == RemotePortForward("0.0.0.0", 2222, "127.0.0.1", 22)


def test_socks_forward_from_dict_and_positional():
    assert SocksForward(listen_host="127.0.0.1", listen_port=1080) == SocksForward(
        "127.0.0.1", 1080
    )


def test_forward_rejects_unknown_key():
    # A pydantic *dataclass* reports an unknown kwarg as unexpected_keyword_argument
    # rather than extra_forbidden; pin both the key and that wording.
    with pytest.raises(ValidationError, match=r"(?m)^bogus\n\s+Unexpected keyword argument"):
        LocalPortForward(listen_host="x", listen_port=1, dest_host="y", dest_port=2, bogus=3)


def test_ssh_spec_defaults_match_runtime_defaults():
    rt_obj = SshOptionsSpec().to_runtime()
    assert isinstance(rt_obj, SshOptions)
    assert rt_obj.port == 22
    assert rt_obj.known_hosts == "~/.ssh/known_hosts"
    assert rt_obj.verify_host_key is True
    assert rt_obj.agent_forwarding is False


def test_ssh_spec_builds_forwards_and_extra():
    spec = SshOptionsSpec(
        port=2222,
        connect_timeout=5.0,
        local_forwards=[
            {
                "listen_host": "127.0.0.1",
                "listen_port": 8080,
                "dest_host": "10.0.0.1",
                "dest_port": 80,
            }
        ],
        extra={"rekey_bytes": 1000000},
    )
    rt_obj = spec.to_runtime()
    assert rt_obj.port == 2222
    assert rt_obj.connect_timeout == 5.0
    assert rt_obj.local_forwards[0].dest_port == 80
    assert rt_obj.extra == {"rekey_bytes": 1000000}


def test_ssh_spec_rejects_unknown_top_level_key():
    with pytest.raises(
        ValidationError, match=r"(?m)^connet_timeout\n\s+Extra inputs are not permitted"
    ) as exc:
        SshOptionsSpec(connet_timeout=5.0)  # typo
    assert "connet_timeout" in str(exc.value)


def test_ssh_spec_has_no_post_connect_field():
    assert "post_connect" not in SshOptionsSpec.model_fields


def test_ssh_spec_carries_kex_and_mac_lists_to_runtime():
    spec = SshOptionsSpec(kex_algs=["diffie-hellman-group1-sha1"], mac_algs=["hmac-md5"])
    rt_obj = spec.to_runtime()
    assert rt_obj.kex_algs == ["diffie-hellman-group1-sha1"]
    assert rt_obj.mac_algs == ["hmac-md5"]
    kw = rt_obj._kwargs(alias="router1")
    assert kw["kex_algs"] == ["diffie-hellman-group1-sha1"]
    assert kw["mac_algs"] == ["hmac-md5"]
    # Unset on the spec stays unset at runtime, so asyncssh's defaults apply.
    assert "kex_algs" not in SshOptionsSpec().to_runtime()._kwargs(alias="router1")
    assert "mac_algs" not in SshOptionsSpec().to_runtime()._kwargs(alias="router1")


def test_telnet_spec_defaults_match_runtime():
    rt_obj = TelnetOptionsSpec().to_runtime()
    assert isinstance(rt_obj, TelnetOptions)
    assert rt_obj.port == 23
    assert rt_obj.cols == 400
    assert rt_obj.login_prompt == b":"


def test_telnet_spec_encodes_login_prompt_from_str():
    rt_obj = TelnetOptionsSpec(login_prompt="Password:").to_runtime()
    assert rt_obj.login_prompt == b"Password:"


def test_telnet_spec_accepts_encoding_false():
    rt_obj = TelnetOptionsSpec(encoding=False).to_runtime()
    assert rt_obj.encoding is False


@pytest.mark.parametrize("spec", [TelnetOptionsSpec, ConsoleOptionsSpec])
def test_accepts_iac_nop_reaches_the_runtime_options(spec):
    assert spec().to_runtime().accepts_iac_nop is False
    assert spec(accepts_iac_nop=True).to_runtime().accepts_iac_nop is True


def test_console_spec_defaults_match_runtime():
    rt_obj = ConsoleOptionsSpec().to_runtime()
    assert isinstance(rt_obj, ConsoleOptions)
    assert rt_obj.server == ""
    assert rt_obj.port == 0
    assert rt_obj.dial == "ssh"
    assert rt_obj.login is True
    assert rt_obj.login_prompt is None
    assert rt_obj.password_prompt is None
    assert rt_obj.login_timeout == 10.0
    assert rt_obj.settle == 0.5
    assert rt_obj.logout is True


def test_console_spec_rejects_unknown_dial():
    with pytest.raises(ValidationError, match="dial"):
        ConsoleOptionsSpec(dial="telnet")


def test_console_spec_rejects_a_bad_prompt_regex():
    with pytest.raises(ValidationError, match="login_prompt"):
        ConsoleOptionsSpec(login_prompt="login: (")


def test_console_spec_rejects_an_out_of_range_port():
    with pytest.raises(ValidationError, match="port"):
        ConsoleOptionsSpec(port=70000)


def test_sftp_spec_defaults_and_extra():
    rt_obj = SftpOptionsSpec(extra={"block_size": 32768}).to_runtime()
    assert isinstance(rt_obj, SftpOptions)
    assert rt_obj.env is None
    assert rt_obj.extra == {"block_size": 32768}


def test_scp_spec_defaults_match_runtime():
    rt_obj = ScpOptionsSpec().to_runtime()
    assert isinstance(rt_obj, ScpOptions)
    assert rt_obj.recurse is True
    assert rt_obj.block_size == 16384


def test_ftp_spec_coerces_passive_commands_to_tuple():
    rt_obj = FtpOptionsSpec(passive_commands=["pasv"]).to_runtime()
    assert isinstance(rt_obj, FtpOptions)
    assert rt_obj.passive_commands == ("pasv",)


def test_ftp_spec_defaults_match_runtime():
    rt_obj = FtpOptionsSpec().to_runtime()
    assert rt_obj.port == 21
    assert rt_obj.passive_commands == ("epsv", "pasv")


def test_nc_spec_defaults_match_runtime():
    rt_obj = NcOptionsSpec().to_runtime()
    assert isinstance(rt_obj, NcOptions)
    assert rt_obj.exec_name == "nc"
    assert rt_obj.port == 9000
    assert rt_obj.port_strategy == "auto"


def test_nc_spec_carries_the_transfer_bound_and_rejects_a_useless_one():
    """The knob must reach the runtime, and a zero must die at the boundary.

    ``max_concurrent_transfers`` becomes an ``asyncio.Semaphore``, so a zero
    from lab data would hand every bulk transfer on that host a permit pool it
    never gets a permit out of. The runtime dataclass refuses it too, but this
    is the layer a ``lab.json`` typo actually arrives at, and it is the one that
    can name the offending key.
    """
    assert NcOptionsSpec().to_runtime().max_concurrent_transfers is None, (
        "the default must stay 'derive it', not a number frozen into the spec"
    )
    assert NcOptionsSpec(max_concurrent_transfers=6).to_runtime().max_concurrent_transfers == 6

    with pytest.raises(ValidationError, match="greater than or equal to 1"):
        NcOptionsSpec(max_concurrent_transfers=0)


def test_nc_spec_rejects_unknown_key():
    # ``extra`` itself is the rejected key (otto-owned spec, no passthrough
    # table) — not a complaint about something nested inside it.
    with pytest.raises(ValidationError, match=r"(?m)^extra\n\s+Extra inputs are not permitted"):
        NcOptionsSpec(extra={"x": 1})  # otto-owned: no passthrough


def test_reboot_spec_defaults_match_runtime():
    rt_obj = RebootOptionsSpec().to_runtime()
    assert rt_obj == RebootOptions()
    assert (rt_obj.timeout, rt_obj.down_timeout, rt_obj.poll_interval) == (600.0, 120.0, 2.0)


def test_reboot_spec_rejects_unknown_key():
    with pytest.raises(ValidationError, match="down_timout"):
        RebootOptionsSpec.model_validate({"down_timout": 30})


def test_reboot_spec_applies_the_runtime_policy():
    """The spec carries no bounds; the runtime ``__post_init__`` is the one policy."""
    for bad in ({"timeout": 0}, {"down_timeout": -1}, {"poll_interval": float("inf")}):
        (field,) = bad
        with pytest.raises(ValidationError, match=field):
            RebootOptionsSpec(**bad)
    assert RebootOptionsSpec(down_timeout=0).to_runtime().down_timeout == 0
    assert RebootOptionsSpec(poll_interval=0).to_runtime().poll_interval == 0


@pytest.mark.parametrize("spec_cls", [ScpOptionsSpec, SftpOptionsSpec])
def test_ssh_transfer_specs_carry_the_bound_and_reject_a_useless_one(spec_cls):
    """Same boundary rule as nc's: the default stays 'derive it', a zero dies here by key."""
    assert spec_cls().to_runtime().max_concurrent_transfers is None
    assert spec_cls(max_concurrent_transfers=6).to_runtime().max_concurrent_transfers == 6
    with pytest.raises(ValidationError, match="greater than or equal to 1"):
        spec_cls(max_concurrent_transfers=0)


def test_snmp_spec_coerces_oids_to_tuple():
    rt_obj = SnmpOptionsSpec(oids=["1.3.6.1.2.1.1.3.0"]).to_runtime()
    assert isinstance(rt_obj, SnmpOptions)
    assert rt_obj.oids == ("1.3.6.1.2.1.1.3.0",)


def test_snmp_spec_defaults_and_address():
    rt_obj = SnmpOptionsSpec(address="10.0.0.9").to_runtime()
    assert rt_obj.community == "public"
    assert rt_obj.port == 161
    assert rt_obj.version == "2c"
    assert rt_obj.address == "10.0.0.9"


def test_snmp_spec_rejects_bad_version():
    with pytest.raises(ValidationError, match=r"(?m)^version\n\s+Input should be '1' or '2c'"):
        SnmpOptionsSpec(version="3")


def test_tftp_spec_defaults_match_runtime():
    rt_obj = TftpOptionsSpec(server_ip="10.0.0.2").to_runtime()
    assert isinstance(rt_obj, TftpOptions)
    assert rt_obj.port == 69
    assert rt_obj.block_size == 512
    assert rt_obj.server_ip == "10.0.0.2"


def test_userland_spec_defaults_to_probing_everything():
    """`None` means 'ask the device'. A frozen default would be a lie.

    BusyBox behaviour depends on build config as much as version, so the spec
    must not ship an answer it cannot know — every field defaults to probe.

    The field list is derived from the model/dataclass, not hand-listed: a
    hand-written subset would silently stop covering a field added later,
    which is exactly the gap this test exists to close.
    """
    spec_fields = set(UserlandOptionsSpec.model_fields)
    assert spec_fields, "UserlandOptionsSpec.model_fields introspection returned nothing"

    spec = UserlandOptionsSpec()
    for name in spec_fields:
        assert getattr(spec, name) is None, f"{name} must default to probe (None)"

    rt_obj = spec.to_runtime()
    assert isinstance(rt_obj, UserlandOptions)

    runtime_fields = {f.name for f in dataclasses.fields(UserlandOptions)}
    assert runtime_fields, "dataclasses.fields(UserlandOptions) introspection returned nothing"
    for name in runtime_fields:
        assert getattr(rt_obj, name) is None, f"{name} must reach the runtime as None"


def test_userland_spec_rejects_an_unknown_elevation():
    """A typo in lab data must fail at the boundary, naming the key."""
    with pytest.raises(ValidationError, match="elevation"):
        UserlandOptionsSpec(elevation="pkexec")


@pytest.mark.parametrize(("spec_cls", "runtime_cls"), OPTION_SPEC_RUNTIME_PAIRS)
def test_spec_fields_subset_of_runtime(spec_cls, runtime_cls):
    spec_fields = set(spec_cls.model_fields)
    runtime_fields = {f.name for f in dataclasses.fields(runtime_cls)}
    missing = spec_fields - runtime_fields
    assert not missing, (
        f"{spec_cls.__name__} has fields absent from {runtime_cls.__name__}: {sorted(missing)}"
    )


# The forward value objects collapsed into frozen pydantic dataclasses
# (no separate *Spec), so OPTION_SPEC_RUNTIME_PAIRS now contains only the
# fully-defaulted option-table specs — all of which build a runtime with no args.
_DEFAULT_CONSTRUCTIBLE_PAIRS = OPTION_SPEC_RUNTIME_PAIRS


@pytest.mark.parametrize(("spec_cls", "runtime_cls"), _DEFAULT_CONSTRUCTIBLE_PAIRS)
def test_default_spec_builds_runtime(spec_cls, runtime_cls):
    assert isinstance(spec_cls().to_runtime(), runtime_cls)
