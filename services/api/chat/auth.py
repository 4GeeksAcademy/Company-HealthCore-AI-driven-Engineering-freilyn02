"""JWT check for the chat WebSocket: same token, same rules as get_current_user."""
from __future__ import annotations

from jose import JWTError

from app.core.security import decode_access_token
from users_repository import get_user


def authenticate_token(token: str) -> dict | None:
    """The user for a valid, unexpired token whose user still exists; otherwise None."""
    try:
        user_id = decode_access_token(token).get("sub")
        return get_user(int(user_id)) if user_id is not None else None
    except (JWTError, ValueError, TypeError):
        return None
