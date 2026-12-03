"""Who is calling: the owner of the chats.

For now an anonymous id per browser, kept in a cookie. This is not authentication: it keeps
browsers' chat lists apart, nothing more. With sign-in, replace `OwnerCookie` with middleware
that sets `request.state.owner` from the validated token (e.g. "user:<object id>"); the
store and the routes don't change.
"""

import uuid

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request

from common.errors import InvalidInput
from common.validation import parse_uuid

COOKIE = "weather_owner"
COOKIE_MAX_AGE = 365 * 24 * 3600
PREFIX = "anon:"  # owners from sign-in will use another prefix, so ids never collide


def owner_from_cookie(value: str | None) -> str | None:
    """The owner for a cookie value, or None when it is missing or not a UUID."""
    if not value:
        return None
    try:
        return PREFIX + parse_uuid(value, field="Owner")
    except InvalidInput:
        return None


class OwnerCookie(BaseHTTPMiddleware):
    """Reads the owner from the cookie, or creates one and sets the cookie on the response."""

    def __init__(self, app, secure: bool):
        super().__init__(app)
        self.secure = secure

    async def dispatch(self, request: Request, call_next):
        owner = owner_from_cookie(request.cookies.get(COOKIE))
        new_id = None if owner else str(uuid.uuid4())
        request.state.owner = owner or PREFIX + str(new_id)
        response = await call_next(request)
        if new_id:
            response.set_cookie(COOKIE, new_id, max_age=COOKIE_MAX_AGE, httponly=True, samesite="lax",
                                secure=self.secure)  # fmt: skip
        return response


def owner_of(request: Request) -> str:
    return request.state.owner
