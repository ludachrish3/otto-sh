from otto import link
from otto.link import hostio, manage


def test_manage_and_the_facade_hand_out_the_same_objects() -> None:
    for name in ("LinkHostUnreachableError", "LinkCommandFailedError", "LinkNotMeasuredError"):
        assert getattr(manage, name) is getattr(hostio, name) is getattr(link, name)
        assert getattr(hostio, name).__module__ == "otto.link.hostio"
    assert manage._exec is hostio.exec_read
    assert manage._root_run is hostio.root_run
    assert manage._IMPAIR_HOST_TIMEOUT == hostio.IMPAIR_HOST_TIMEOUT == 30.0
    assert manage.VERIFY_FAILED is hostio.VERIFY_FAILED
