from typing import Any, Literal, TypeAliasType, get_args, get_origin

from pydantic import BaseModel, Field

Handler = Literal["client", "server"]
LoadingBehavior = Literal["auto", "none", "self", "container"]

DEFAULT_HANDLER: Handler = "server"
DEFAULT_LOADING_BEHAVIOR: LoadingBehavior = "auto"


class ActionConfig(BaseModel):
    """Configure a widget action and how the browser dispatches it."""

    type: str = Field(min_length=1)
    payload: Any = None
    handler: Handler = DEFAULT_HANDLER
    loadingBehavior: LoadingBehavior = DEFAULT_LOADING_BEHAVIOR
    streaming: bool = True


class Action[TType: str, TPayload](BaseModel):
    """Describe an action with a required name and an explicitly typed payload."""

    type: TType = Field(frozen=True, min_length=1)
    payload: TPayload

    @classmethod
    def create(
        cls,
        payload: TPayload,
        handler: Handler = DEFAULT_HANDLER,
        loading_behavior: LoadingBehavior = DEFAULT_LOADING_BEHAVIOR,
        streaming: bool = True,
    ) -> ActionConfig:
        """Build an outbound config after validating the declared action payload."""
        annotation = cls.model_fields["type"].annotation
        seen_aliases: set[TypeAliasType] = set()
        while isinstance(annotation, TypeAliasType) and annotation not in seen_aliases:
            seen_aliases.add(annotation)
            annotation = annotation.__value__

        names = get_args(annotation) if get_origin(annotation) is Literal else ()
        if len(names) != 1 or not isinstance(names[0], str):
            raise TypeError(
                "Action.create requires a single literal string action type."
            )

        action = cls.model_validate(
            {"type": names[0], "payload": payload}, by_name=True
        )
        return ActionConfig(
            type=action.type,
            payload=action.payload,
            handler=handler,
            loadingBehavior=loading_behavior,
            streaming=streaming,
        )


class IncomingAction(Action[str, Any]):
    """An action from the browser, where an absent payload means no arguments."""

    payload: Any = None
