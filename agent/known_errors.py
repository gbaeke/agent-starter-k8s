"""Known failures of the agent's dependencies, mapped to messages for the user."""

import openai
import psycopg
import sqlalchemy.exc

from common.errors import AppError, Unavailable, UpstreamError

_DB = "The conversation store is not available right now. Please try again shortly."

# First match wins: subclasses before their base classes.
_KNOWN: list[tuple[type[BaseException] | tuple[type[BaseException], ...], AppError]] = [
    (
        openai.APIConnectionError,
        Unavailable("The language model is not reachable right now. Please try again shortly."),
    ),
    (openai.RateLimitError, Unavailable("The language model is busy. Please try again in a minute.")),
    (openai.APIStatusError, UpstreamError("The language model returned an error. Please try again.")),
    ((psycopg.OperationalError, sqlalchemy.exc.OperationalError, sqlalchemy.exc.InterfaceError), Unavailable(_DB)),
]


def classify(exc: BaseException) -> AppError | None:
    for types, template in _KNOWN:
        if isinstance(exc, types):
            return type(template)(template.user_message, detail=repr(exc))
    return None
