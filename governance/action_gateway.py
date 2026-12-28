"""Central governed action interface.

Actor identity and type must come from trusted application context.
LLM-generated arguments cannot supply role or actor identity.
"""

from __future__ import annotations

from typing import Any

from review.case_management import CaseError, get_case
from storage.audit_service import write_denied_audit
from governance.action_registry import ACTION_REGISTRY, resolve_actor_record
from governance.context import ACTOR_AI, ACTOR_HUMAN, ActorContext


class ActionError(Exception):
    """Raised when a governed action cannot be completed."""


class ActionDenied(ActionError):
    """Raised when authorization or policy rejects an action."""


def execute_action(
    actor: ActorContext,
    action_type: str,
    object_id: str | None,
    payload: dict[str, Any] | None = None,
    expected_version: int | None = None,
) -> dict[str, Any]:
    payload = dict(payload or {})
    # Never trust role or actor identity supplied inside the payload.
    payload.pop("actor_id", None)
    payload.pop("actor_role", None)
    payload.pop("role", None)
    payload.pop("created_by", None)
    payload.pop("author_id", None)
    payload.pop("author_role", None)

    if not isinstance(actor, ActorContext):
        raise ActionDenied("신뢰할 수 있는 실행 컨텍스트가 필요합니다.")

    if action_type not in ACTION_REGISTRY:
        _deny(actor, action_type, object_id, payload, f"알 수 없는 행동입니다: {action_type}")

    if actor.actor_type == ACTOR_AI:
        _deny(actor, action_type, object_id, payload, "AI는 업무 상태를 변경할 수 없습니다.")

    if actor.actor_type != ACTOR_HUMAN:
        _deny(actor, action_type, object_id, payload, "허용되지 않은 실행 주체입니다.")

    record = resolve_actor_record(actor.actor_id)
    if not record:
        _deny(actor, action_type, object_id, payload, "존재하지 않는 사용자입니다.")
    if not record.get("active"):
        _deny(actor, action_type, object_id, payload, "비활성 사용자는 업무를 수행할 수 없습니다.")

    trusted_actor = {
        "user_id": record["user_id"],
        "role": record.get("role"),
        "active": record.get("active"),
        "display_name": record.get("display_name"),
    }

    if expected_version is not None and action_type != "CreateReviewCase" and object_id:
        case = get_case(object_id)
        if case and int(case.get("version") or 0) != int(expected_version):
            _deny(
                actor,
                action_type,
                object_id,
                payload,
                "다른 변경이 먼저 반영되었습니다. 화면을 새로고침해 주세요.",
                role=trusted_actor.get("role"),
            )

    handler = ACTION_REGISTRY[action_type]
    try:
        result = handler(trusted_actor, object_id, payload, expected_version)
    except (CaseError, PermissionError) as exc:
        _deny(actor, action_type, object_id, payload, str(exc), role=trusted_actor.get("role"))
    except ActionDenied:
        raise
    except Exception as exc:  # noqa: BLE001
        raise ActionError(str(exc)) from exc

    return {"ok": True, "action": action_type, "result": result}


def _deny(
    actor: ActorContext,
    action_type: str,
    object_id: str | None,
    payload: dict[str, Any],
    reason: str,
    role: str | None = None,
) -> None:
    write_denied_audit(
        action=action_type,
        actor_id=actor.actor_id,
        actor_role=role or actor.role,
        case_id=object_id if action_type != "CreateReviewCase" else None,
        reason=reason,
        payload=payload,
    )
    raise ActionDenied(reason)
