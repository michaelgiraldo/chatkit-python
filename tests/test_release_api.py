"""The release contract tracks Python declarations independently of the package name."""

import pytest

from scripts.release_api import Changes, compare, declarations

BEFORE = b"""
from .server import Server as Server

class Store:
    message: str
    def __init__(self, *, user: str):
        self.user = user
    async def load(self, limit: int = 20) -> str:
        return self.message

type Result = str | None
def _helper(): pass
"""


def diff(before: bytes, after: bytes) -> Changes:
    return compare(
        declarations(before, "turnspan.store"), declarations(after, "turnspan.store")
    )


def test_format_bodies_and_internals_do_not_change_the_api():
    result = diff(
        BEFORE,
        BEFORE
        .replace(b"20)", b"20  )")
        .replace(b"self.message", b"'example'")
        .replace(b"_helper()", b"_internal(a)"),
    )
    assert result == Changes(set(), set(), set())


@pytest.mark.parametrize(
    ("old", "new", "name"),
    [
        (b"user: str", b"user: bytes", "Store.__init__"),
        (b"*, user", b"user", "Store.__init__"),
        (b"async def load", b"def load", "Store.load"),
        (b"20", b"10", "Store.load"),
        (b"-> str", b"-> bytes", "Store.load"),
        (b"message: str", b"message: bytes", "Store.message"),
        (b"message: str", b"message: str\n    required: int", "Store"),
        (b"str | None", b"bytes | None", "Result"),
        (b".server", b".other", "Server"),
    ],
)
def test_changes_require_a_major_version_and_explanation(old, new, name):
    result = diff(BEFORE, BEFORE.replace(old, new))
    assert "turnspan.store." + name in result.changed
    with pytest.raises(ValueError, match="major"):
        result.check(bump="minor", migration=name, notes=name)
    with pytest.raises(ValueError, match="migration guide"):
        result.check(bump="major", migration="", notes=name)
    result.check(
        bump="major", migration="Store Store.message Store.required " + name, notes=""
    )


def test_new_and_removed_calls_are_reported_separately():
    result = diff(BEFORE, BEFORE.replace(b"load(", b"get("))
    assert result.removed == {"turnspan.store.Store.load"}
    assert result.added == {"turnspan.store.Store.get"}
    with pytest.raises(ValueError, match="release notes"):
        result.check(bump="major", migration="Store.load", notes="")
    result.check(bump="major", migration="Store.load", notes="Store.get")


def test_new_functions_are_not_patch_changes():
    result = diff(BEFORE, BEFORE + b"def new_call(): pass")
    with pytest.raises(ValueError, match="minor"):
        result.check(bump="patch", migration="", notes="new_call")
    result.check(bump="minor", migration="", notes="new_call")
