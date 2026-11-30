"""The bed's before/after listener comparison around a probe survey (#1510).

The survey's netcat listener is TCP, so only TCP listeners are compared: a
guest daemon's UDP churn between the two reads (the DHCP client's ``udp :68``)
is not the survey's, and a TCP listener the survey left behind still fails.
"""

import pytest

from otto.host.survey.inventory import Listener
from tests.integration._probe_listener import assert_the_survey_left_the_listeners

_SSH = Listener(transport="tcp", address="0.0.0.0", port=22, owner=None)
_RESOLVER = Listener(transport="udp", address="127.0.0.53%lo", port=53, owner=None)


def test_a_daemons_udp_socket_between_the_reads_is_not_the_surveys():
    before = [_SSH, _RESOLVER, Listener("udp", "0.0.0.0", 44969, None)]
    after = [_SSH, _RESOLVER, Listener("udp", "10.0.2.15%eth0", 68, None)]

    assert_the_survey_left_the_listeners(before, after, "ubu2404:nc.openbsd")


def test_a_tcp_listener_the_survey_left_behind_fails():
    before = [_SSH, _RESOLVER]
    after = [_SSH, _RESOLVER, Listener("tcp", "0.0.0.0", 40123, None)]

    with pytest.raises(AssertionError):
        assert_the_survey_left_the_listeners(before, after, "ubu2404:nc.openbsd")


def test_a_tcp_listener_the_survey_closed_fails():
    with pytest.raises(AssertionError):
        assert_the_survey_left_the_listeners([_SSH, _RESOLVER], [_RESOLVER], "bb1350")


def test_an_empty_before_read_fails():
    with pytest.raises(AssertionError):
        assert_the_survey_left_the_listeners([], [], "bb1350")
