"""The Python failure contract is separate from ChatKit's stream codes."""

import pytest
from agents import Agent

from turnspan import Server
from turnspan.errors import (
    ApprovalError,
    ConfigurationError,
    ConflictError,
    CustomStreamError,
    FailureCode,
    InvalidOperationError,
    NotFoundError,
    StorageError,
    TurnspanError,
    TurnSupersededError,
)
from turnspan.sqlite import SQLiteThreadStore


def test_public_errors_distinguish_operations_and_conflicts():
    missing = NotFoundError("absent")
    assert isinstance(missing, StorageError)
    assert missing.reason is FailureCode.NOT_FOUND
    assert issubclass(TurnSupersededError, ConflictError)
    assert TurnSupersededError.reason != ConflictError.reason
    assert issubclass(ApprovalError, TurnspanError)
    assert isinstance(CustomStreamError("Try later"), TurnspanError)
    assert InvalidOperationError("internal detail").public_message is None
    assert (
        InvalidOperationError.public("Choose a file.").public_message
        == "Choose a file."
    )


def test_startup_diagnosis_is_machine_readable(tmp_path):
    with pytest.raises(ConfigurationError, match="local memory") as exc:
        Server(
            Agent(name="test"),
            store=SQLiteThreadStore(tmp_path / "policy.db"),
            memory="responses",
            delivery="reviewed_text",
        )
    assert isinstance(exc.value, TurnspanError)
    assert exc.value.reason is FailureCode.CONFIGURATION
