"""Trusted actor context. Role and identity are loaded from the database."""

from __future__ import annotations

from dataclasses import dataclass

from storage.database import get_user

ACTOR_HUMAN = "HUMAN"
ACTOR_AI = "AI"


@dataclass(frozen=True)
class ActorContext:
    actor_id: str
    actor_type: str
    role: str | None = None
    active: bool = False


def human_actor(user_id: str) -> ActorContext:
    """Build a human actor from the current application session user id."""
    user = get_user(user_id) if user_id else None
    return ActorContext(
        actor_id=user_id,
        actor_type=ACTOR_HUMAN,
        role=(user or {}).get("role"),
        active=bool(user and user.get("active")),
    )


def ai_actor(actor_id: str = "ai-assistant") -> ActorContext:
    """AI actors may read and recommend later, but cannot mutate business state."""
    return ActorContext(
        actor_id=actor_id,
        actor_type=ACTOR_AI,
        role="AI",
        active=True,
    )
