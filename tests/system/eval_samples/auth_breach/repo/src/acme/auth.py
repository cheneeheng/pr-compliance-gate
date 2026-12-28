"""Who is calling, and what they may do."""

from collections.abc import Callable
from typing import Annotated

from fastapi import Depends, HTTPException, Request


def current_user(request: Request) -> dict:
    user = request.scope.get("user")
    if user is None:
        raise HTTPException(status_code=401)
    return user


def require_role(role: str) -> Callable[..., dict]:
    def check(user: Annotated[dict, Depends(current_user)]) -> dict:
        if role not in user["roles"]:
            raise HTTPException(status_code=403)
        return user

    return check
