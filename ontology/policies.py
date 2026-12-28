"""Actor-aware access rules for ontology retrieval."""

from __future__ import annotations

from typing import Any

from review.versioning import ROLE_ADMIN, ROLE_CHECKER, ROLE_MAKER
from storage.database import get_user


class AccessDenied(Exception):
    """Raised when an actor cannot read a case-scoped object."""


class OntologyError(Exception):
    """Raised when an ontology object cannot be resolved."""


def load_actor(actor_id: str | None) -> dict[str, Any]:
    if not actor_id:
        raise AccessDenied("사용자 정보가 없습니다.")
    actor = get_user(actor_id)
    if not actor:
        raise AccessDenied("존재하지 않는 사용자입니다.")
    if not actor.get("active"):
        raise AccessDenied("비활성 사용자는 검토 정보를 조회할 수 없습니다.")
    return actor


def is_admin(actor: dict[str, Any]) -> bool:
    return actor.get("role") == ROLE_ADMIN


def can_mutate(actor: dict[str, Any]) -> bool:
    """Administrators may view records but cannot change business state."""
    return actor.get("role") in {ROLE_MAKER, ROLE_CHECKER}


def can_read_case(actor: dict[str, Any], case: dict[str, Any] | None) -> bool:
    if not case:
        return False
    if is_admin(actor):
        return True
    actor_id = actor.get("user_id")
    if actor.get("role") == ROLE_MAKER and case.get("maker_id") == actor_id:
        return True
    if actor.get("role") == ROLE_CHECKER and case.get("checker_id") == actor_id:
        return True
    return False


def assert_case_access(actor: dict[str, Any], case: dict[str, Any] | None) -> dict[str, Any]:
    if not case:
        raise OntologyError("검토 건을 찾을 수 없습니다.")
    if not can_read_case(actor, case):
        raise AccessDenied("이 검토 건을 조회할 권한이 없습니다.")
    return case


def can_read_legacy_analysis(actor: dict[str, Any], analysis: dict[str, Any]) -> bool:
    if is_admin(actor):
        return True
    return analysis.get("created_by") == actor.get("user_id")
