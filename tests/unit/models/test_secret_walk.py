"""The one walk of a parsed document's secrets: what wraps them, and what redacts them."""

import json

from pydantic import SecretStr

from otto.models.base import REDACTED, RedactedCopy, redacted_copy, wrap_secret_values

SENTINEL = "SENTINEL-p1-7f3a"


def _doc() -> dict:
    return {
        "elements": [
            {
                "name": "dut",
                "hosts": [
                    {"creds": [{"login": "a"}, {"login": "b", "password": SENTINEL}]},
                    {"ssh_options": {"passphrase": "p2"}, "password": None},
                ],
            }
        ],
        "password": {"password": "p3"},
        "passphrase": 7,
        "tail": ["password", [{"passphrase": ["p4"]}]],
    }


def test_wrap_wraps_exactly_the_string_values():
    doc = _doc()
    wrap_secret_values(doc)
    host0, host1 = doc["elements"][0]["hosts"]
    assert host0["creds"][1]["password"] == SecretStr(SENTINEL)
    assert host1["ssh_options"]["passphrase"] == SecretStr("p2")
    assert host1["password"] is None
    assert doc["password"]["password"] == SecretStr("p3")
    assert doc["passphrase"] == 7  # not a string: left for the models to refuse
    assert doc["tail"][0] == "password"
    assert doc["tail"][1][0]["passphrase"] == ["p4"]
    assert host0["creds"][0] == {"login": "a"}
    again = _doc()
    wrap_secret_values(again)
    wrap_secret_values(again)  # a wrapped value is left as it is
    assert again == doc


def test_a_document_deeper_than_the_recursion_limit_is_wrapped():
    depth = 5000
    leaf = {"password": "deep"}
    doc: object = leaf
    for _ in range(depth):
        doc = [doc]
    wrap_secret_values(doc)
    assert isinstance(leaf["password"], SecretStr)


def test_a_redacted_copy_reaches_the_depth_a_json_decode_reaches():
    depth = 500
    doc = json.loads("[" * depth + '{"password": "deep"}' + "]" * depth)
    copy = redacted_copy(doc)
    printed, count = copy.document, copy.count
    assert count == 1
    assert json.dumps(printed) == "[" * depth + '{"password": "<redacted>"}' + "]" * depth


def test_a_scalar_or_empty_document_has_no_secret():
    for doc in ("password", 3, None, [], {}, {"password": None}):
        before = json.dumps(doc)
        wrap_secret_values(doc)
        assert json.dumps(doc) == before


def test_a_redacted_copy_replaces_every_secret_once_and_leaves_the_document():
    doc = _doc()
    copy = redacted_copy(doc)
    printed, count = copy.document, copy.count
    assert doc == _doc()  # the original is not touched
    assert printed["elements"][0]["hosts"] == [
        {"creds": [{"login": "a"}, {"login": "b", "password": REDACTED}]},
        {"ssh_options": {"passphrase": REDACTED}, "password": None},
    ]
    # a table under a secret key goes whole, its own secret with it, counted once
    assert printed["password"] == REDACTED
    assert printed["passphrase"] == REDACTED
    assert printed["tail"] == ["password", [{"passphrase": REDACTED}]]
    assert count == 5
    assert SENTINEL not in repr(printed)


def test_a_redacted_copy_of_a_document_without_secrets_is_equal_and_counts_none():
    for doc in ("password", 3, None, [], {}, {"password": None, "tags": ["password"]}):
        assert redacted_copy(doc) == RedactedCopy(document=doc, count=0)
