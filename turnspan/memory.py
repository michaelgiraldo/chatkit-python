"""Private model exchanges persisted by the conversation store."""

import json
from hashlib import sha256

from pydantic import BaseModel, ConfigDict, Field, JsonValue


class ModelHistory(BaseModel):
    """Ordered native SDK items and an optional stored Responses parent."""

    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    items: list[dict[str, JsonValue]] = Field(default_factory=list, repr=False)
    response_id: str | None = None
    resets_history: bool = False


class HistoryBoundary(BaseModel):
    """Reconstruct a single exchange after an interrupted native run.

    A locally replayed prefix already belongs to previous exchanges. A provider
    continuation can omit earlier calls from this exchange in its request body.
    """

    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    skip: int = Field(default=0, ge=0)
    prepend: list[dict[str, JsonValue]] = Field(default_factory=list, repr=False)

    prefix_digest: str | None = None
    resets_history: bool = False

    @classmethod
    def for_input(
        cls,
        prefix: list,
        *,
        prepend: list[dict[str, JsonValue]] | None = None,
        resets_history: bool = False,
    ) -> HistoryBoundary:
        return cls(
            skip=len(prefix),
            prefix_digest=cls._digest(prefix) if prefix else None,
            prepend=prepend or [],
            resets_history=resets_history,
        )

    @staticmethod
    def _digest(items: list) -> str:
        return sha256(
            json.dumps(
                items, sort_keys=True, separators=(",", ":"), allow_nan=False
            ).encode()
        ).hexdigest()

    def exchange(
        self, items: list[dict[str, JsonValue]], response_id: str | None
    ) -> ModelHistory:
        if self.prefix_digest and (
            len(items) < self.skip
            or self._digest(items[: self.skip]) != self.prefix_digest
        ):
            # A handoff filter replaced the prior context. The normalized SDK
            # snapshot is the authoritative replay boundary for subsequent runs.
            return ModelHistory(
                items=items, response_id=response_id, resets_history=True
            )
        return ModelHistory(
            items=self.prepend + items[self.skip :],
            response_id=response_id,
            resets_history=self.resets_history,
        )
