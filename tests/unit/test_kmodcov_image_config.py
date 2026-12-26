"""What a guest's kernel checks and offers, as its configuration says."""

import pytest

from tests._fixtures.kmodcov_image_config import ImageChecks, checks_of, config_values

# It tests the kernel-coverage lanes' helpers, which run on one Python only.
pytestmark = pytest.mark.interpreter_agnostic

NOTHING = ImageChecks(
    lock_prover=False,
    leak_detector=False,
    address_checker=False,
    slab_debug=False,
    fault_injection=False,
    fail_nth=False,
    sysrq=False,
    drop_caches=False,
)


def test_a_configuration_that_sets_nothing_promises_nothing():
    config = "# CONFIG_PROVE_LOCKING is not set\nCONFIG_LOG_BUF_SHIFT=17\nCONFIG_KASAN=m\n"
    assert checks_of(config, "6.17.13") == NOTHING


@pytest.mark.parametrize(
    ("option", "field"),
    [
        ("PROVE_LOCKING", "lock_prover"),
        ("DEBUG_KMEMLEAK", "leak_detector"),
        ("KASAN", "address_checker"),
        ("DEBUG_SLAB", "slab_debug"),
        ("SLUB_DEBUG_ON", "slab_debug"),
        ("MAGIC_SYSRQ", "sysrq"),
        ("PROC_SYSCTL", "drop_caches"),
        # Before 4.14 the injector is there and the per-task counter is not.
        ("FAULT_INJECTION_DEBUG_FS", "fault_injection"),
    ],
)
def test_each_option_promises_its_own_check(option, field):
    checks = checks_of(f"CONFIG_{option}=y\n", "4.4.302")
    assert {f for f in vars(checks) if getattr(checks, f)} == {field}


@pytest.mark.parametrize(
    ("version", "has"),
    [
        ("2.6.25.20", False),
        ("4.4.302", False),
        ("4.13.1", False),
        ("4.14", True),
        ("5.4.302", True),
    ],
)
def test_the_per_task_counter_came_with_4_14(version, has):
    assert checks_of("CONFIG_FAULT_INJECTION_DEBUG_FS=y\n", version).fail_nth is has


def test_slab_debugging_that_is_built_in_but_off_promises_nothing():
    assert checks_of("CONFIG_SLUB_DEBUG=y\n", "4.4.302") == NOTHING


def test_a_leak_detector_that_starts_off_promises_nothing():
    config = "CONFIG_DEBUG_KMEMLEAK=y\nCONFIG_DEBUG_KMEMLEAK_DEFAULT_OFF=y\n"
    assert checks_of(config, "5.4.302") == NOTHING


def test_the_values_are_the_options_that_are_set():
    config = '# CONFIG_A is not set\nCONFIG_B=y\nCONFIG_C="x"\n#CONFIG_D=y\n'
    assert config_values(config) == {"B": "y", "C": '"x"'}
