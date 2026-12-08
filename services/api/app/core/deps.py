"""FastAPI dependencies for authentication and route protection."""
from fastapi import Depends, HTTPException, Request, status
from fastapi.security import OAuth2PasswordBearer
from jose import JWTError

from app.core.security import decode_access_token
from users_repository import get_user

oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/auth/login")


def get_optional_user(request: Request) -> dict | None:
    """The user behind a valid bearer token, or None. Never raises: for routes that are public
    but want to record who called when a token happens to be present."""
    scheme, _, token = (request.headers.get("Authorization") or "").partition(" ")
    if scheme.lower() != "bearer" or not token:
        return None
    try:
        user_id = decode_access_token(token).get("sub")
        return get_user(int(user_id)) if user_id is not None else None
    except (JWTError, ValueError, TypeError):
        return None


def get_current_user(token: str = Depends(oauth2_scheme)) -> dict:
    """Extract and validate the JWT, then load the matching user.

    Raises 401 if the token is missing, malformed, expired, or the
    user no longer exists.
    """
    credentials_exception = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Could not validate credentials",
        headers={"WWW-Authenticate": "Bearer"},
    )
    try:
        payload = decode_access_token(token)
        user_id = payload.get("sub")
        if user_id is None:
            raise credentials_exception
    except JWTError:
        raise credentials_exception

    user = get_user(int(user_id))
    if user is None:
        raise credentials_exception
    return user