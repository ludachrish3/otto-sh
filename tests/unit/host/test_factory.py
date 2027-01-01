from pathlib import Path

import pytest
from pydantic import ValidationError

from otto.host.capability import menu_capabilities
from otto.host.command_frame import ZephyrFrame
from otto.host.element import Element
from otto.host.embedded_filesystem import FatRamFileSystem
from otto.host.embedded_host import EmbeddedHost, ZephyrHost
from otto.host.factory import (
    _merge_host_dict,
    create_host_from_dict,
    validate_host_dict,
)
from otto.host.login_proxy import Cred
from otto.host.options import SnmpOptions
from otto.host.os_profile import OsProfile, ProfileContext, ProfileFields, register_os_profile
from otto.host.provenance import HOST_RANK, PROFILE_RANK
from otto.host.specs import UnixHostSpec
from otto.host.toolchain import Toolchain
from otto.host.unix_host import UnixHost
from otto.registry import FrozenMap
from tests._fixtures.host_build import build_host


class TestCreateHostFromDict:
    """Tests for create_host_from_dict function."""

    def test_create_remotehost_with_complete_data(self):
        """Test creating UnixHost with all fields."""
        host_data = {
            "ip": "10.10.200.11",
            "board": "qemu",
            "creds": [{"login": "vagrant", "password": "vagrant"}],
        }
        host = create_host_from_dict(host_data, element=Element(name="alt1"))

        assert isinstance(host, UnixHost)
        assert host.ip == "10.10.200.11"
        assert host.element.name == "alt1"
        assert host.board == "qemu"
        assert host.creds == [Cred(login="vagrant", password="vagrant")]

    def test_missing_ip_raises_validationerror(self):
        """Missing required ``ip`` field is caught by the spec validator."""
        host_data = {
            "creds": [{"login": "vagrant", "password": "vagrant"}],
        }
        with pytest.raises(ValidationError, match=r"(?m)^ip\n\s+Field required") as exc_info:
            create_host_from_dict(host_data, element=Element(name="alt1"))

        assert "ip" in str(exc_info.value)
        assert "Field required" in str(exc_info.value)

    def test_an_entry_without_creds_loads_a_credless_unix_host(self):
        """``creds`` is optional: the host is built with none and connects loginless."""
        host = create_host_from_dict({"ip": "10.10.200.11"}, element=Element(name="alt1"))

        assert isinstance(host, UnixHost)
        assert host.creds == []
        assert host.default_cred is None

    def test_optional_fields(self):
        """Test that optional fields are handled correctly."""
        host_data = {
            "ip": "10.10.200.11",
            "creds": [{"login": "vagrant", "password": "vagrant"}],
            "board": "qemu",
            "slot": 0,
            "name": "CustomName",
        }
        host = create_host_from_dict(host_data, element=Element(name="alt1", id=1))

        assert host.board == "qemu"
        assert host.slot == 0
        assert host.element.id == 1
        # Note: name will be overridden by __post_init__ if None, but we provide custom name


class TestValidateHostDict:
    """Tests for validate_host_dict function."""

    def test_validate_complete_host_dict(self):
        """Test validation of complete host dictionary."""
        host_data = {
            "ip": "10.10.200.11",
            "creds": [{"login": "vagrant", "password": "vagrant"}],
        }
        # Should not raise any exception
        validate_host_dict(host_data=host_data, element=Element(name="lab"))

    def test_validate_missing_required_field(self):
        """Test validation fails for missing required field."""
        with pytest.raises(ValueError, match="ip") as exc_info:
            validate_host_dict(
                host_data={"creds": [{"login": "vagrant", "password": "vagrant"}]},
                element=Element(name="lab"),
            )

        assert "ip" in str(exc_info.value)

    def test_validate_accepts_a_unix_entry_without_creds(self):
        """``creds`` is optional on a Unix host (a console, or creds from elsewhere)."""
        validate_host_dict(host_data={"ip": "10.10.200.11"}, element=Element(name="lab"))

    def test_validate_ip_not_string(self):
        """Test validation fails when ip is not a string."""
        host_data = {
            "ip": 123,
            "creds": [{"login": "vagrant", "password": "vagrant"}],
        }
        with pytest.raises(ValueError, match="ip") as exc_info:
            validate_host_dict(host_data=host_data, element=Element(name="lab"))

        assert "ip" in str(exc_info.value)
        assert "str" in str(exc_info.value)

    def test_validate_creds_not_list(self):
        """Test validation fails when creds is not a list."""
        host_data = {
            "ip": "10.10.200.11",
            "creds": "not_a_list",
        }
        with pytest.raises(ValueError, match="creds") as exc_info:
            validate_host_dict(host_data=host_data, element=Element(name="lab"))

        assert "creds" in str(exc_info.value)
        assert "list" in str(exc_info.value)


class TestToolchainDeserialization:
    """Tests for toolchain deserialization from host dict."""

    def _base_host(self, **extra):
        data = {
            "ip": "10.10.200.11",
            "creds": [{"login": "vagrant", "password": "vagrant"}],
        }
        data.update(extra)
        return data

    def test_no_toolchain_uses_default(self):
        """Host without toolchain config gets default Toolchain."""
        host = create_host_from_dict(self._base_host(), element=Element(name="alt1"))
        assert isinstance(host.toolchain, Toolchain)
        assert host.toolchain.sysroot == Path("/")
        assert host.toolchain.gcov_bin == "/usr/bin/gcov"

    def test_toolchain_with_sysroot_only(self):
        """Partial toolchain config: only sysroot provided."""
        host = create_host_from_dict(
            self._base_host(toolchain={"sysroot": "/opt/arm"}), element=Element(name="alt1")
        )
        assert host.toolchain.sysroot == Path("/opt/arm")
        assert host.toolchain.gcov_bin == "/opt/arm/usr/bin/gcov"

    def test_toolchain_with_all_fields(self):
        """Full toolchain config: sysroot and gcov."""
        host = create_host_from_dict(
            self._base_host(
                toolchain={
                    "sysroot": "/opt/arm",
                    "gcov": "bin/arm-gcov",
                }
            ),
            element=Element(name="alt1"),
        )
        assert host.toolchain.gcov_bin == "/opt/arm/bin/arm-gcov"

    def test_toolchain_with_gcov_only(self):
        """Partial config: only gcov path, sysroot uses its default."""
        host = create_host_from_dict(
            self._base_host(toolchain={"gcov": "bin/custom-gcov"}), element=Element(name="alt1")
        )
        assert host.toolchain.sysroot == Path("/")
        assert host.toolchain.gcov_bin == "/bin/custom-gcov"


class TestProjectLevelOptionDefaults:
    """Tests for option-value defaults via unified ``preferences=`` on
    ``create_host_from_dict``.  (Formerly tested the removed ``defaults=``
    parameter; updated to the unified [host_preferences] path in Task 2.)
    """

    def _base_host(self, **extra):
        data = {
            "ip": "10.10.200.11",
            "creds": [{"login": "vagrant", "password": "vagrant"}],
        }
        data.update(extra)
        return data

    def test_defaults_none_reproduces_today_behavior(self):
        """``preferences=None`` is bit-for-bit identical to omitting the arg."""
        before = create_host_from_dict(self._base_host(), element=Element(name="alt1"))
        after = create_host_from_dict(
            self._base_host(), preferences=None, element=Element(name="alt1")
        )
        assert before.ssh_options == after.ssh_options
        assert before.telnet_options == after.telnet_options

    def test_defaults_only_applied_when_host_has_no_options(self):
        """A preferences option table fills in fields the host did not specify."""
        host = create_host_from_dict(
            self._base_host(),
            preferences={".*": {"ssh_options": {"connect_timeout": 99.0, "port": 2222}}},
            element=Element(name="alt1"),
        )
        assert host.ssh_options.connect_timeout == 99.0
        assert host.ssh_options.port == 2222

    def test_host_overrides_default_per_key(self):
        """Per-key merge: preferences win for keys they set (product-wins flip)."""
        host = create_host_from_dict(
            self._base_host(ssh_options={"port": 9000}),
            preferences={".*": {"ssh_options": {"connect_timeout": 99.0, "port": 2222}}},
            element=Element(name="alt1"),
        )
        assert host.ssh_options.port == 2222  # product (preferences) wins
        assert host.ssh_options.connect_timeout == 99.0  # preferences fill the rest

    def test_defaults_for_one_protocol_dont_affect_another(self):
        """An ``ssh_options`` preference doesn't leak into ``telnet_options``."""
        host = create_host_from_dict(
            self._base_host(),
            preferences={".*": {"ssh_options": {"connect_timeout": 99.0}}},
            element=Element(name="alt1"),
        )
        # telnet_options is untouched — its dataclass defaults apply.
        from otto.host.options import TelnetOptions

        assert host.telnet_options == TelnetOptions()

    def test_defaults_apply_across_multiple_protocols(self):
        """Multiple option tables under a selector are honored simultaneously."""
        host = create_host_from_dict(
            self._base_host(),
            preferences={
                ".*": {
                    "ssh_options": {"connect_timeout": 99.0},
                    "telnet_options": {"cols": 200},
                }
            },
            element=Element(name="alt1"),
        )
        assert host.ssh_options.connect_timeout == 99.0
        assert host.telnet_options.cols == 200

    def test_unknown_field_in_defaults_table_raises(self):
        """Typos inside an options sub-table fail loudly via the spec validator."""
        with pytest.raises(
            ValidationError,
            match=r"(?m)^ssh_options\.totally_unknown_field\n\s+Extra inputs are not permitted",
        ) as exc_info:
            create_host_from_dict(
                self._base_host(),
                preferences={".*": {"ssh_options": {"totally_unknown_field": 1}}},
                element=Element(name="alt1"),
            )
        assert "totally_unknown_field" in str(exc_info.value)
        assert "Extra inputs are not permitted" in str(exc_info.value)

    def test_empty_defaults_dict_is_a_noop(self):
        """An empty preferences dict matches today's behavior."""
        before = create_host_from_dict(self._base_host(), element=Element(name="alt1"))
        after = create_host_from_dict(
            self._base_host(), preferences={}, element=Element(name="alt1")
        )
        assert before.ssh_options == after.ssh_options
        assert before.telnet_options == after.telnet_options


class TestOsTypeDispatch:
    """Tests for ``os_type``-based dispatch in ``create_host_from_dict``."""

    def test_absent_ostype_defaults_to_unix(self):
        """A host dict without ``os_type`` builds a UnixHost (backward compatible)."""
        host = create_host_from_dict(
            {
                "ip": "10.10.200.11",
                "creds": [{"login": "v", "password": "v"}],
            },
            element=Element(name="alt1"),
        )
        assert isinstance(host, UnixHost)
        assert host.os_type == "unix"

    def test_explicit_unix_ostype(self):
        host = create_host_from_dict(
            {
                "ip": "10.10.200.11",
                "creds": [{"login": "v", "password": "v"}],
                "os_type": "unix",
            },
            element=Element(name="alt1"),
        )
        assert isinstance(host, UnixHost)

    def test_embedded_ostype_builds_embedded_host(self):
        host = create_host_from_dict(
            {
                "ip": "192.0.2.1",
                "os_type": "embedded",
                "command_frame": "zephyr",
            },
            element=Element(name="zephyr37_fat"),
        )
        assert isinstance(host, EmbeddedHost)
        assert not isinstance(host, ZephyrHost)  # the generic base, not Zephyr
        assert host.ip == "192.0.2.1"
        assert host.element.name == "zephyr37_fat"
        assert host.os_type == "embedded"
        assert host.os_name is None  # generic: no implicit OS name

    def test_embedded_ostype_without_frame_fails_loud(self):
        with pytest.raises(ValueError, match="command_frame"):
            create_host_from_dict(
                {
                    "ip": "192.0.2.1",
                    "os_type": "embedded",
                },
                element=Element(name="zephyr37_fat"),
            )

    def test_embedded_creds_are_optional(self):
        """An embedded host needs no ``creds`` — the RTOS shell has no login."""
        host = create_host_from_dict(
            {
                "ip": "192.0.2.1",
                "os_type": "embedded",
                "command_frame": "zephyr",
            },
            element=Element(name="zephyr37_fat"),
        )
        assert host.creds == []

    def test_embedded_osname_and_version(self):
        host = create_host_from_dict(
            {
                "ip": "192.0.2.1",
                "os_type": "zephyr",
                "os_name": "Zephyr",
                "os_version": "3.7.0",
            },
            element=Element(name="zephyr37_fat"),
        )
        assert host.os_name == "Zephyr"
        assert host.os_version == "3.7.0"

    def test_embedded_hop_is_honored(self):
        host = create_host_from_dict(
            {
                "ip": "192.0.2.1",
                "os_type": "embedded",
                "command_frame": "zephyr",
                "hop": "test4",
            },
            element=Element(name="zephyr37_fat"),
        )
        assert host.hop == "test4"

    def test_embedded_telnet_options_deserialized(self):
        host = create_host_from_dict(
            {
                "ip": "192.0.2.1",
                "os_type": "embedded",
                "command_frame": "zephyr",
                "telnet_options": {"port": 2323},
            },
            element=Element(name="zephyr37_fat"),
        )
        assert isinstance(host, EmbeddedHost)
        assert host.telnet_options.port == 2323

    def test_zephyr_ostype_builds_zephyr_host(self):
        host = create_host_from_dict(
            {
                "ip": "192.0.2.1",
                "os_type": "zephyr",
            },
            element=Element(name="zephyr37_fat"),
        )
        assert isinstance(host, ZephyrHost)
        assert isinstance(host, EmbeddedHost)  # family still embedded
        assert host.os_type == "zephyr"  # selector recorded
        assert host.os_name == "Zephyr"  # from the class default
        assert isinstance(host.command_frame, ZephyrFrame)

    def test_unknown_ostype_raises(self):
        with pytest.raises(ValueError, match="os_type") as exc_info:
            create_host_from_dict(
                {
                    "ip": "192.0.2.1",
                    "os_type": "windows",
                },
                element=Element(name="zephyr37_fat"),
            )
        assert "os_type" in str(exc_info.value)
        assert "windows" in str(exc_info.value)

    def test_embedded_docker_capable_rejected(self):
        """A bare-metal target cannot run Docker — reject the flag outright."""
        with pytest.raises(ValueError, match="docker_capable") as exc_info:
            create_host_from_dict(
                {
                    "ip": "192.0.2.1",
                    "os_type": "embedded",
                    "docker_capable": True,
                },
                element=Element(name="zephyr37_fat"),
            )
        assert "docker_capable" in str(exc_info.value)

    def test_embedded_transfer_backend_honored(self):
        """An embedded host's ``transfer`` pin flows through the factory when
        the backend is listed in the host's ``valid_transfers`` menu."""
        host = create_host_from_dict(
            {
                "ip": "192.0.2.1",
                "os_type": "embedded",
                "command_frame": "zephyr",
                "valid_transfers": ["console", "tftp"],
                "transfer": "tftp",
            },
            element=Element(name="zephyr37_fat"),
        )
        assert isinstance(host, EmbeddedHost)
        assert host.transfer == "tftp"

    def test_embedded_transfer_defaults_to_console(self):
        host = create_host_from_dict(
            {
                "ip": "192.0.2.1",
                "os_type": "embedded",
                "command_frame": "zephyr",
            },
            element=Element(name="zephyr37_fat"),
        )
        assert isinstance(host, EmbeddedHost)
        assert host.transfer == "console"


class TestOsProfileDispatch:
    """Tests for custom ``os_type`` profiles in ``create_host_from_dict``."""

    def test_unix_profile_applies_defaults(self):
        register_os_profile(
            "custom-nix", base="unix", defaults={"os_name": "CustomNix", "term": "telnet"}
        )
        host = create_host_from_dict(
            {
                "ip": "10.10.200.11",
                "creds": [{"login": "v", "password": "v"}],
                "os_type": "custom-nix",
            },
            element=Element(name="alt1"),
        )
        assert isinstance(host, UnixHost)
        assert host.os_name == "CustomNix"
        assert host.term == "telnet"

    def test_host_field_overrides_profile_default(self):
        register_os_profile("custom-nix", base="unix", defaults={"os_name": "CustomNix"})
        host = create_host_from_dict(
            {
                "ip": "10.10.200.11",
                "creds": [{"login": "v", "password": "v"}],
                "os_type": "custom-nix",
                "os_name": "HostWins",
            },
            element=Element(name="alt1"),
        )
        assert host.os_name == "HostWins"

    def test_stored_ostype_is_selector_not_base_family(self):
        register_os_profile("custom-nix", base="unix")
        host = create_host_from_dict(
            {
                "ip": "10.10.200.11",
                "creds": [{"login": "v", "password": "v"}],
                "os_type": "custom-nix",
            },
            element=Element(name="alt1"),
        )
        # The selector (lab-data os_type value) is recorded verbatim, so round-
        # trips are lossless and a future reader knows which profile was used.
        assert host.os_type == "custom-nix"

    def test_options_three_layer_precedence(self):
        """Per-key precedence: product (preferences) > host > profile for
        ``*_options`` tables. This is the Task-2 value-flip: product wins over
        host, host wins over profile.
        """
        register_os_profile(
            "nix-ssh",
            base="unix",
            defaults={
                "ssh_options": {"connect_timeout": 50.0, "port": 3333},
            },
        )
        host = create_host_from_dict(
            {
                "ip": "10.10.200.11",
                "creds": [{"login": "v", "password": "v"}],
                "os_type": "nix-ssh",
                "ssh_options": {"port": 9000},
            },
            preferences={
                ".*": {"ssh_options": {"connect_timeout": 99.0, "keepalive_interval": 42.0}}
            },
            element=Element(name="alt1"),
        )
        assert host.ssh_options.port == 9000  # host beats profile (no pref for port)
        assert host.ssh_options.connect_timeout == 99.0  # product (preferences) wins
        assert host.ssh_options.keepalive_interval == 42.0  # preferences fills the gap

    def test_embedded_profile_coerces_frame_and_filesystem_strings(self):
        register_os_profile(
            "zephyr-fat",
            base="embedded",
            defaults={
                "os_name": "Zephyr",
                "os_version": "3.7",
                "command_frame": "zephyr",
                "filesystem": "fat-ram",
                "transfer": "console",
                "max_filename_len": 32,
            },
        )
        host = create_host_from_dict(
            {
                "ip": "192.0.2.1",
                "os_type": "zephyr-fat",
            },
            element=Element(name="zephyr37_fat"),
        )
        assert isinstance(host, EmbeddedHost)
        assert host.os_type == "zephyr-fat"
        assert host.os_version == "3.7"
        assert host.max_filename_len == 32
        assert isinstance(host.command_frame, ZephyrFrame)
        assert isinstance(host.filesystem, FatRamFileSystem)

    def test_embedded_profile_with_docker_capable_host_rejected(self):
        register_os_profile("zephyr-fat", base="embedded", defaults={"os_name": "Zephyr"})
        with pytest.raises(ValueError, match="docker_capable") as exc_info:
            create_host_from_dict(
                {
                    "ip": "192.0.2.1",
                    "os_type": "zephyr-fat",
                    "docker_capable": True,
                },
                element=Element(name="zephyr37_fat"),
            )
        assert "docker_capable" in str(exc_info.value)


class TestValidateOsType:
    """Tests for ``os_type`` handling in ``validate_host_dict``."""

    def test_validate_embedded_minimal(self):
        """Embedded host needs only ip + ne (no creds)."""
        validate_host_dict(
            host_data={
                "ip": "192.0.2.1",
                "os_type": "embedded",
                "command_frame": "zephyr",
            },
            element=Element(name="lab"),
        )

    def test_validate_unix_minimal(self):
        """A Unix host, like an embedded one, needs only ip (creds are optional)."""
        validate_host_dict(
            host_data={
                "ip": "10.10.200.11",
                "os_type": "unix",
            },
            element=Element(name="lab"),
        )

    def test_validate_invalid_ostype_raises(self):
        with pytest.raises(ValueError, match="os_type") as exc_info:
            validate_host_dict(
                host_data={
                    "ip": "192.0.2.1",
                    "os_type": "windows",
                },
                element=Element(name="lab"),
            )
        assert "os_type" in str(exc_info.value)

    def test_validate_embedded_docker_capable_raises(self):
        with pytest.raises(ValueError, match="docker_capable") as exc_info:
            validate_host_dict(
                host_data={
                    "ip": "192.0.2.1",
                    "os_type": "embedded",
                    "docker_capable": True,
                },
                element=Element(name="lab"),
            )
        assert "docker_capable" in str(exc_info.value)

    def test_validate_embedded_transfer_accepts_known_backends(self):
        for backend in ("console", "tftp"):
            validate_host_dict(
                host_data={
                    "ip": "192.0.2.1",
                    "os_type": "embedded",
                    "command_frame": "zephyr",
                    "valid_transfers": ["console", "tftp"],
                    "transfer": backend,
                },
                element=Element(name="lab"),
            )

    def test_validate_embedded_invalid_transfer_raises(self):
        """An embedded host with a unix-only backend in its ``valid_transfers``
        menu is rejected at validation time (menu is validated on model_validate,
        not at to_host time)."""
        with pytest.raises(ValueError, match="transfer") as exc_info:
            validate_host_dict(
                host_data={
                    "ip": "192.0.2.1",
                    "os_type": "embedded",
                    "valid_transfers": ["scp"],
                },
                element=Element(name="lab"),
            )
        assert "transfer" in str(exc_info.value)


class TestEmbeddedFilesystem:
    """Lab data's ``filesystem`` field resolves to a typed
    :class:`~otto.host.embedded_filesystem.EmbeddedFileSystem` instance on
    the built host; validation rejects unknown variants up-front so a typo
    is caught before the host is constructed.
    """

    def test_filesystem_defaults_to_no_filesystem(self):
        """No ``filesystem`` key in lab data means the host has no FS — the
        runtime transfer short-circuits with a clear error.
        """
        from otto.host.embedded_filesystem import NoFileSystem

        host = create_host_from_dict(
            {
                "ip": "192.0.2.1",
                "os_type": "embedded",
                "command_frame": "zephyr",
            },
            element=Element(name="zephyr37_fat"),
        )
        assert isinstance(host.filesystem, NoFileSystem)

    def test_filesystem_fat_ram_string_resolves_to_class(self):
        from otto.host.embedded_filesystem import FatRamFileSystem

        host = create_host_from_dict(
            {
                "ip": "192.0.2.1",
                "os_type": "embedded",
                "command_frame": "zephyr",
                "filesystem": "fat-ram",
            },
            element=Element(name="zephyr37_fat"),
        )
        assert isinstance(host.filesystem, FatRamFileSystem)
        # `default_dest_dir` falls back to the FS mount when not explicitly set.
        assert str(host.default_dest_dir) == "/RAM:"

    def test_filesystem_littlefs_string_resolves_to_class(self):
        from otto.host.embedded_filesystem import LittleFsFileSystem

        host = create_host_from_dict(
            {
                "ip": "192.0.2.5",
                "os_type": "embedded",
                "command_frame": "zephyr",
                "filesystem": "littlefs",
            },
            element=Element(name="zephyr37_lfs"),
        )
        assert isinstance(host.filesystem, LittleFsFileSystem)
        assert str(host.default_dest_dir) == "/lfs"

    def test_validate_unknown_filesystem_raises(self):
        with pytest.raises(ValueError, match="filesystem") as exc_info:
            validate_host_dict(
                host_data={
                    "ip": "192.0.2.1",
                    "os_type": "embedded",
                    "filesystem": "btrfs",  # not a registered embedded FS
                },
                element=Element(name="lab"),
            )
        assert "filesystem" in str(exc_info.value)
        assert "btrfs" in str(exc_info.value)
        # The error names the registered types so the typo is diagnosable.
        assert "fat-ram" in str(exc_info.value)

    def test_explicit_default_dest_dir_overrides_filesystem_mount(self):
        """A host with a real FS but a non-default ``default_dest_dir`` (e.g.
        a sub-directory under the mount) should keep its lab-data value.
        """
        host = create_host_from_dict(
            {
                "ip": "192.0.2.1",
                "os_type": "embedded",
                "command_frame": "zephyr",
                "filesystem": "fat-ram",
                "default_dest_dir": "/RAM:/uploads",
            },
            element=Element(name="zephyr37_fat"),
        )
        assert str(host.default_dest_dir) == "/RAM:/uploads"


class TestEmbeddedToolchainDeserialization:
    """Embedded hosts carry a per-host Toolchain, like Unix hosts."""

    def _embedded_host(self, **extra):
        data = {
            "ip": "192.0.2.99",
            "os_type": "embedded",
            "os_name": "Zephyr",
            "os_version": "3.7",
            "transfer": "console",
            "filesystem": "none",
            "command_frame": "zephyr",
        }
        data.update(extra)
        return data

    def test_no_toolchain_uses_default(self):
        host = create_host_from_dict(self._embedded_host(), element=Element(name="zephyr_probe"))
        assert isinstance(host.toolchain, Toolchain)
        assert host.toolchain.sysroot == Path("/")
        assert host.toolchain.gcov_bin == "/usr/bin/gcov"

    def test_sysroot_only_uses_default_relative_tools(self):
        """Partial config: sysroot only; gcov stays sysroot-relative."""
        host = create_host_from_dict(
            self._embedded_host(toolchain={"sysroot": "/opt/arm"}),
            element=Element(name="zephyr_probe"),
        )
        assert host.toolchain.sysroot == Path("/opt/arm")
        assert host.toolchain.gcov_bin == "/opt/arm/usr/bin/gcov"

    def test_cross_toolchain_resolves_gcov_under_sysroot(self):
        host = create_host_from_dict(
            self._embedded_host(
                toolchain={
                    "sysroot": "/home/vagrant/zephyr-sdk-0.16.8/arm-zephyr-eabi",
                    "gcov": "bin/arm-zephyr-eabi-gcov",
                }
            ),
            element=Element(name="zephyr_probe"),
        )
        assert host.toolchain.gcov_bin == (
            "/home/vagrant/zephyr-sdk-0.16.8/arm-zephyr-eabi/bin/arm-zephyr-eabi-gcov"
        )


class TestSnmpBlock:
    """The lab ``snmp`` block deserializes to SnmpOptions on both bases."""

    def test_absent_snmp_is_none(self):
        host = create_host_from_dict(
            {
                "ip": "10.10.200.11",
                "creds": [{"login": "v", "password": "v"}],
            },
            element=Element(name="alt1"),
        )
        assert host.snmp is None

    def test_embedded_snmp_block_parsed(self):
        host = create_host_from_dict(
            {
                "ip": "192.0.2.1",
                "os_type": "embedded",
                "command_frame": "zephyr",
                "snmp": {
                    "address": "10.10.200.14",
                    "port": 16101,
                    "community": "public",
                    "oids": ["1.3.6.1.2.1.1.3.0", "1.3.6.1.4.1.63245.1.1.0"],
                },
            },
            element=Element(name="zephyr37_fat"),
        )
        assert isinstance(host, EmbeddedHost)
        assert isinstance(host.snmp, SnmpOptions)
        assert host.snmp.address == "10.10.200.14"
        assert host.snmp.port == 16101
        # JSON list coerced to tuple (frozen-friendly field type)
        assert host.snmp.oids == ("1.3.6.1.2.1.1.3.0", "1.3.6.1.4.1.63245.1.1.0")

    def test_unix_snmp_block_parsed(self):
        """SNMP is not embedded-only — a Unix host may declare one."""
        host = create_host_from_dict(
            {
                "ip": "10.10.200.11",
                "creds": [{"login": "v", "password": "v"}],
                "snmp": {"oids": ["1.3.6.1.2.1.1.3.0"]},
            },
            element=Element(name="alt1"),
        )
        assert isinstance(host, UnixHost)
        assert isinstance(host.snmp, SnmpOptions)
        # address omitted -> None (the monitor factory defaults it to host.ip)
        assert host.snmp.address is None
        assert host.snmp.community == "public"  # field default
        assert host.snmp.version == "2c"  # field default


class TestMergeAndValidation:
    """The collapsed factory: precedence merge + pydantic ``extra='forbid'``."""

    def test_create_merges_options_per_key_across_layers(self):
        # preferences (highest) > host > profile (lowest), per-key.
        # With the Task-2 flip: product preferences win over the host.
        host = create_host_from_dict(
            {
                "ip": "10.0.0.1",
                "creds": [{"login": "u", "password": "p"}],
                "ssh_options": {"port": 2222, "connect_timeout": 1.0},
            },
            preferences={".*": {"ssh_options": {"connect_timeout": 9.0}}},
            element=Element(name="test1"),
        )
        assert host.ssh_options.port == 2222  # host wins (no pref for port)
        assert host.ssh_options.connect_timeout == 9.0  # preferences win over host

    def test_create_stamps_os_type_selector(self):
        host = create_host_from_dict(
            {"ip": "10.0.0.1", "creds": [{"login": "u", "password": "p"}]},
            element=Element(name="c"),
        )
        assert host.os_type == "unix"  # absent os_type -> default selector stamped

    def test_validate_rejects_typo_with_pydantic_error(self):
        # ``lab`` is the unknown key that must be NAMED, not merely reported;
        # the pattern anchors the whole location line so the input echo cannot
        # supply the match.
        with pytest.raises(ValidationError, match=r"(?m)^lab\n\s+Extra inputs are not permitted"):
            validate_host_dict(
                host_data={
                    "ip": "10.0.0.1",
                    "creds": [{"login": "u", "password": "p"}],
                    "lab": ["x"],
                },
                element=Element(name="lab"),
            )

    def test_validate_rejects_misplaced_ssh_options_on_embedded(self):
        # os_type must have dispatched to the *embedded* spec, and that spec must
        # be the one refusing ``ssh_options``.
        with pytest.raises(
            ValidationError,
            match=r"(?ms)for EmbeddedHostSpec.*^ssh_options\n\s+Extra inputs are not permitted",
        ):
            validate_host_dict(
                host_data={
                    "ip": "192.0.2.1",
                    "os_type": "embedded",
                    "command_frame": "zephyr",
                    "ssh_options": {"port": 22},
                },
                element=Element(name="lab"),
            )


def test_create_host_from_dict_applies_selector_scoped_preference():
    from otto.host.factory import create_host_from_dict

    host = create_host_from_dict(
        {
            "ip": "1.1.1.1",
            "creds": [{"login": "root", "password": "x"}],
            "valid_transfers": ["scp", "sftp"],
        },
        preferences={".*": {"transfer": ["sftp"]}},
        element=Element(name="e"),
    )
    assert host.transfer == "sftp"


def test_create_host_from_dict_preference_out_of_menu_skipped():
    from otto.host.factory import create_host_from_dict

    host = create_host_from_dict(
        {
            "ip": "1.1.1.1",
            "creds": [{"login": "root", "password": "x"}],
            "valid_transfers": ["scp"],
        },
        preferences={".*": {"transfer": ["sftp"]}},
        element=Element(name="e"),
    )
    assert host.transfer == "scp"  # sftp not in menu -> menu[0]


def test_create_host_from_dict_selector_not_matching_is_inert():
    from otto.host.factory import create_host_from_dict

    host = create_host_from_dict(
        {
            "ip": "1.1.1.1",
            "creds": [{"login": "root", "password": "x"}],
            "valid_transfers": ["scp", "sftp"],
        },
        preferences={"zephyr.*": {"transfer": ["sftp"]}},  # id "e" not matched
        element=Element(name="e"),
    )
    assert host.transfer == "scp"  # no selector match -> menu[0]


def test_create_host_from_dict_applies_preference_to_embedded_host():
    from otto.host.factory import create_host_from_dict

    # Embedded path: EmbeddedHostSpec's contextual selection + the factory's
    # flatten-for-embedded path (the unix tests above cover the unix branch).
    # Default transfer menu[0] is console; tftp is in the menu and preferred.
    host = create_host_from_dict(
        {
            "ip": "192.0.2.1",
            "os_type": "embedded",
            "command_frame": "zephyr",
            "valid_transfers": ["console", "tftp"],
        },
        preferences={".*": {"transfer": ["tftp"]}},
        element=Element(name="zephyr37_fat"),
    )
    assert isinstance(host, EmbeddedHost)
    assert host.transfer == "tftp"  # preference (in menu) beats menu[0] console


class TestProductProviders:
    def test_provider_products_attached_at_ingest(self):
        from types import SimpleNamespace

        from otto.host.product import register_product_provider

        register_product_provider(
            lambda host: (
                [SimpleNamespace(name="myapp", owner=None, cov_dir=None, uses_cov_dir=True)]
                if host.os_type == "unix"
                else None
            )
        )
        host = create_host_from_dict(
            {
                "ip": "10.10.200.11",
                "creds": [{"login": "vagrant", "password": "vagrant"}],
            },
            element=Element(name="alt1"),
        )
        assert [p.name for p in host.products] == ["myapp"]

    def test_no_provider_means_empty_products(self):
        host = create_host_from_dict(
            {
                "ip": "10.10.200.12",
                "creds": [{"login": "vagrant", "password": "vagrant"}],
            },
            element=Element(name="lemon"),
        )
        assert host.products == []


class TestDevToolProviders:
    def test_provider_dev_tools_attached_at_ingest(self):
        # Kills: omitting apply_dev_tool_providers from the ingest chokepoint.
        # The unit tests call apply directly, so they stay green while every
        # real lab-ingested host silently carries no dev tools.
        from types import SimpleNamespace

        from otto.host.dev_tool import register_dev_tool_provider

        register_dev_tool_provider(
            lambda host: (
                [SimpleNamespace(name="gdbserver", owner=None)] if host.os_type == "unix" else None
            )
        )
        host = create_host_from_dict(
            {
                "ip": "10.10.200.13",
                "creds": [{"login": "vagrant", "password": "vagrant"}],
            },
            element=Element(name="plum"),
        )
        assert [t.name for t in host.dev_tools] == ["gdbserver"]

    def test_no_provider_means_empty_dev_tools(self):
        host = create_host_from_dict(
            {
                "ip": "10.10.200.14",
                "creds": [{"login": "vagrant", "password": "vagrant"}],
            },
            element=Element(name="fig"),
        )
        assert host.dev_tools == []


# ---------------------------------------------------------------------------
# Task 2: unified [host_preferences] value defaults + the two flips
# ---------------------------------------------------------------------------


def test_value_default_applied_from_preferences():
    h = create_host_from_dict(
        {
            "os_type": "unix",
            "ip": "1.1.1.1",
            "creds": [{"login": "u", "password": "p"}],
            "valid_terms": ["ssh"],
            "valid_transfers": ["scp"],
        },
        preferences={".*": {"ssh_options": {"connect_timeout": 9.0}}},
        element=Element(name="test1"),
    )
    assert h.ssh_options.connect_timeout == 9.0


def test_product_value_overrides_host_value_per_key():
    # The flip: product [host_preferences] value wins over the host's own option.
    h = create_host_from_dict(
        {
            "os_type": "unix",
            "ip": "1.1.1.1",
            "creds": [{"login": "u", "password": "p"}],
            "valid_terms": ["ssh"],
            "valid_transfers": ["scp"],
            "ssh_options": {"connect_timeout": 1.0, "port": 2222},
        },
        preferences={".*": {"ssh_options": {"connect_timeout": 9.0}}},
        element=Element(name="test1"),
    )
    assert h.ssh_options.connect_timeout == 9.0  # product wins
    assert h.ssh_options.port == 2222  # host-only key preserved


def test_userland_options_merge_per_key_like_every_other_option_table():
    """``userland_options`` is layered, not replaced wholesale.

    It reaches the host either way — a table absent from ``OPTIONS_KEYS``
    still rides through on the plain ``{**profile.defaults, **host_data}``
    merge — so only the LAYERING distinguishes the two implementations. Left
    out of the key set, the product value is dropped on the floor and the
    host's own table survives intact; that is the wrong implementation this
    test exists to catch, and asserting the merged value alone would not
    catch it.
    """
    h = create_host_from_dict(
        {
            "os_type": "unix",
            "ip": "1.1.1.1",
            "creds": [{"login": "u", "password": "p"}],
            "valid_terms": ["ssh"],
            "valid_transfers": ["scp"],
            "userland_options": {"elevation": "sudo", "stat_size": "wc"},
        },
        preferences={".*": {"userland_options": {"elevation": "su"}}},
        element=Element(name="test1"),
    )
    assert h.userland_options.elevation == "su"  # product wins
    assert h.userland_options.stat_size == "wc"  # host-only key preserved


def test_reboot_options_merge_per_key_like_every_other_option_table():
    from otto.host.options import RebootOptions

    h = create_host_from_dict(
        {
            "os_type": "unix",
            "ip": "1.1.1.1",
            "creds": [{"login": "u", "password": "p"}],
            "valid_terms": ["ssh"],
            "valid_transfers": ["scp"],
            "reboot_options": {"down_timeout": 30},
        },
        preferences={".*": {"reboot_options": {"timeout": 300}}},
        element=Element(name="test1"),
    )
    assert h.reboot_options == RebootOptions(timeout=300, down_timeout=30, poll_interval=2)


def test_selection_preference_overrides_lab_pin():
    # The flip: product selection wins over the lab term pin, still menu-gated.
    h = create_host_from_dict(
        {
            "os_type": "unix",
            "ip": "1.1.1.1",
            "creds": [{"login": "u", "password": "p"}],
            "term": "ssh",
            "valid_terms": ["ssh", "telnet"],
            "valid_transfers": ["scp"],
        },
        preferences={".*": {"term": ["telnet"]}},
        element=Element(name="test1"),
    )
    assert h.term == "telnet"


def test_embedded_preference_path():
    # Closes the known embedded preference-path gap.
    h = create_host_from_dict(
        {
            "os_type": "embedded",
            "ip": "192.0.2.1",
            "command_frame": "zephyr",
            "valid_transfers": ["console", "tftp"],
        },
        preferences={".*": {"transfer": ["tftp"]}},
        element=Element(name="d"),
    )
    assert h.transfer == "tftp"


def _profile(**defaults):
    return OsProfile("p", "unix", ProfileFields(defaults=FrozenMap.freeze_json(value=defaults)))


@pytest.mark.parametrize("cap", menu_capabilities("unix"), ids=lambda c: c.pin_field)
def test_a_profile_pin_is_not_carried_under_an_entry_list(cap):
    head, other = cap.default_menu[0], "x"
    profile = _profile(**{cap.pin_field: head, cap.menu_field: [head, other]})
    sources: dict[str, int] = {}
    merged = _merge_host_dict(
        {cap.menu_field: [other]}, None, profile, UnixHostSpec, sources=sources
    )
    assert cap.pin_field not in merged
    assert cap.pin_field not in sources
    assert sources[cap.menu_field] == HOST_RANK
    # the entry's own pin stays, and with no entry list the profile's pin stays
    both = _merge_host_dict(
        {cap.menu_field: [other], cap.pin_field: other}, None, profile, UnixHostSpec
    )
    assert both[cap.pin_field] == other
    sources = {}
    kept = _merge_host_dict({}, None, profile, UnixHostSpec, sources=sources)
    assert kept[cap.pin_field] == head
    assert sources[cap.pin_field] == PROFILE_RANK


def test_a_users_profile_pin_and_list_yield_to_an_entry_list():
    profiles = ProfileContext(
        profiles=FrozenMap(
            mapping={
                "mine": OsProfile(
                    "mine",
                    "unix",
                    ProfileFields(
                        defaults=FrozenMap.freeze_json(
                            value={"transfer": "sftp", "valid_transfers": ["sftp", "scp"]}
                        )
                    ),
                )
            }
        ),
        owners=FrozenMap(mapping={"mine": "proj"}),
    )
    host = build_host(
        {"os_type": "mine", "ip": "10.0.0.1", "valid_transfers": ["nc", "ftp"]},
        profiles=profiles,
    )
    assert host.transfer == "nc"


def test_a_console_table_in_the_entry_replaces_the_profiles_whole():
    """Unlike ``telnet_options``, which merge per key: a profile's value does not come through."""
    console = {"server": "ts1", "port": 4001}
    register_os_profile(
        "fast-line",
        base="unix",
        defaults={"console_options": console | {"accepts_iac_nop": True}},
    )
    entry = {
        "ip": "192.0.2.1",
        "creds": [{"login": "u", "password": "p"}],
        "os_type": "fast-line",
    }
    assert build_host(entry).console_options.accepts_iac_nop is True
    assert build_host(entry).telnet_options.accepts_iac_nop is False
    own = build_host(entry | {"console_options": console})
    assert own.console_options.accepts_iac_nop is False
