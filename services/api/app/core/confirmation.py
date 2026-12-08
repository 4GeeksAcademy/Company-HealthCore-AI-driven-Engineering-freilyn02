"""Explicit confirmation for irreversible actions (DELETE routes).

A DELETE must carry `X-Confirm-Action: delete`; without it the route answers 428 and nothing is
deleted. The backoffice sends the header only after the user accepts a confirmation dialog.

What this is NOT: a security boundary or a second person's approval. The header is a plain
request header, so any API client that can authenticate can set it itself. It protects against
accidental deletes (a mistyped URL, a script, a mis-click) and makes the intent explicit in the
request. Authorization is still the JWT and the per-route ownership rules.
"""

from fastapi import Depends, Header, HTTPException, status

from app.core.deps import get_current_user

CONFIRM_HEADER = "X-Confirm-Action"
CONFIRM_VALUE = "delete"


def require_delete_confirmation(
    current_user: dict = Depends(get_current_user),  # authenticate first: anonymous callers get 401
    x_confirm_action: str | None = Header(default=None, alias=CONFIRM_HEADER),
) -> None:
    if (x_confirm_action or "").strip().lower() != CONFIRM_VALUE:
        raise HTTPException(
            status_code=status.HTTP_428_PRECONDITION_REQUIRED,
            detail=f"This action is irreversible. Send the header '{CONFIRM_HEADER}: {CONFIRM_VALUE}' to confirm it.",
        )
