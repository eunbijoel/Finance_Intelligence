"""Explicit governed action registry mapped to existing workflow services."""

from __future__ import annotations

from typing import Any, Callable

from analysis.agent_workflow import run_workflow, step_save_approved
from review.case_management import (
    CaseError,
    add_comment,
    can_request_checker,
    create_case,
    get_case,
    transition_status,
)
from review.versioning import ROLE_ADMIN, ROLE_CHECKER, ROLE_MAKER
from storage.audit_service import write_audit
from storage.database import get_user, list_analyses, transaction
from storage.document_registry import build_manifest, register_document

ActionHandler = Callable[[dict[str, Any], str | None, dict[str, Any], int | None], dict[str, Any]]


def _case_or_error(case_id: str | None) -> dict[str, Any]:
    if not case_id:
        raise CaseError("검토 건이 필요합니다.")
    case = get_case(case_id)
    if not case:
        raise CaseError("심사 건을 찾을 수 없습니다.")
    return case


def _assert_assignment(actor: dict[str, Any], case: dict[str, Any], *, maker: bool = False, checker: bool = False) -> None:
    actor_id = actor["user_id"]
    if maker and case.get("maker_id") != actor_id:
        raise CaseError("본인에게 배정된 검토 건만 처리할 수 있습니다.")
    if checker and case.get("checker_id") != actor_id:
        raise CaseError("본인에게 배정된 승인 건만 처리할 수 있습니다.")


def handle_create_review_case(actor: dict[str, Any], object_id: str | None, payload: dict[str, Any], expected_version: int | None) -> dict[str, Any]:
    if actor.get("role") != ROLE_MAKER:
        raise CaseError("검토 건 생성은 검토 담당자만 할 수 있습니다.")
    case = create_case(payload, created_by=actor["user_id"])
    return {"case": case}


def handle_register_document(actor: dict[str, Any], object_id: str | None, payload: dict[str, Any], expected_version: int | None) -> dict[str, Any]:
    case = _case_or_error(object_id)
    if actor.get("role") != ROLE_MAKER:
        raise CaseError("문서 등록은 검토 담당자만 할 수 있습니다.")
    _assert_assignment(actor, case, maker=True)
    if case.get("status") in {"APPROVED", "CLOSED"}:
        raise CaseError("완료된 검토에는 문서를 등록할 수 없습니다.")
    filename = payload.get("filename")
    content = payload.get("content")
    if not filename or content is None:
        raise CaseError("파일명과 내용이 필요합니다.")
    with transaction():
        doc, duplicate = register_document(
            case_id=case["case_id"],
            filename=filename,
            content=content,
            uploaded_by=actor["user_id"],
        )
        write_audit(
            action="DOCUMENT_DUPLICATE" if duplicate else "DOCUMENT_UPLOADED",
            actor_id=actor["user_id"],
            actor_role=actor.get("role"),
            case_id=case["case_id"],
            entity_type="document",
            entity_id=doc.get("document_id"),
            after={"filename": filename, "sha256": (doc.get("sha256") or "")[:16]},
        )
    return {"document": doc, "duplicate": duplicate}


def handle_run_analysis(actor: dict[str, Any], object_id: str | None, payload: dict[str, Any], expected_version: int | None) -> dict[str, Any]:
    case = _case_or_error(object_id)
    if actor.get("role") != ROLE_MAKER:
        raise CaseError("분석 실행은 검토 담당자만 할 수 있습니다.")
    _assert_assignment(actor, case, maker=True)
    if case.get("status") in {"APPROVED", "CLOSED", "CHECKER_REVIEW"}:
        raise CaseError("현재 상태에서는 분석을 실행할 수 없습니다.")
    if case.get("status") in {"RECEIVED", "DOCUMENT_REQUESTED"}:
        transition_status(
            case["case_id"],
            "IN_REVIEW",
            actor_id=actor["user_id"],
            reason=payload.get("reason") or "AI 검토 시작",
            expected_version=expected_version,
        )
    elif expected_version is not None and int(case.get("version") or 0) != int(expected_version):
        raise CaseError("다른 변경이 먼저 반영되었습니다. 화면을 새로고침해 주세요.")
    query = payload.get("company_query") or case.get("stock_code") or case.get("company_name") or ""
    uploads = payload.get("uploads") or []
    state = run_workflow(query, uploads)
    return {"state": state, "case": get_case(case["case_id"])}


def handle_save_analysis(actor: dict[str, Any], object_id: str | None, payload: dict[str, Any], expected_version: int | None) -> dict[str, Any]:
    case = _case_or_error(object_id)
    if actor.get("role") != ROLE_MAKER:
        raise CaseError("분석 저장은 검토 담당자만 할 수 있습니다.")
    _assert_assignment(actor, case, maker=True)
    state = payload.get("state")
    if state is None:
        raise CaseError("저장할 분석 결과가 없습니다.")
    if expected_version is not None and int(case.get("version") or 0) != int(expected_version):
        raise CaseError("다른 변경이 먼저 반영되었습니다. 화면을 새로고침해 주세요.")
    analysis_id = step_save_approved(
        state,
        user_edits=payload.get("user_edits") or "",
        approved=False,
        case_id=case["case_id"],
        created_by=actor["user_id"],
        document_manifest=payload.get("document_manifest") or build_manifest(case["case_id"]),
    )
    return {"analysis_id": analysis_id}


def handle_add_comment(actor: dict[str, Any], object_id: str | None, payload: dict[str, Any], expected_version: int | None) -> dict[str, Any]:
    case = _case_or_error(object_id)
    if actor.get("role") not in {ROLE_MAKER, ROLE_CHECKER}:
        raise CaseError("의견 등록 권한이 없습니다.")
    if actor.get("role") == ROLE_MAKER:
        _assert_assignment(actor, case, maker=True)
    if actor.get("role") == ROLE_CHECKER:
        _assert_assignment(actor, case, checker=True)
    comment_id = add_comment(
        case_id=case["case_id"],
        author_id=actor["user_id"],
        author_role=actor.get("role") or "",
        comment_type=payload.get("comment_type") or "MAKER_OPINION",
        comment=payload.get("comment") or "",
        analysis_id=payload.get("analysis_id"),
        original_text=payload.get("original_text"),
        revised_text=payload.get("revised_text"),
    )
    return {"comment_id": comment_id}


def handle_request_additional_documents(actor: dict[str, Any], object_id: str | None, payload: dict[str, Any], expected_version: int | None) -> dict[str, Any]:
    case = _case_or_error(object_id)
    updated = transition_status(
        case["case_id"],
        "DOCUMENT_REQUESTED",
        actor_id=actor["user_id"],
        reason=payload.get("reason") or "자료 보완 요청",
        expected_version=expected_version,
    )
    return {"case": updated}


def handle_submit_for_checker_review(actor: dict[str, Any], object_id: str | None, payload: dict[str, Any], expected_version: int | None) -> dict[str, Any]:
    case = _case_or_error(object_id)
    if actor.get("role") != ROLE_MAKER:
        raise CaseError("승인 담당자 전달은 검토 담당자만 할 수 있습니다.")
    _assert_assignment(actor, case, maker=True)
    comment = (payload.get("comment") or "").strip()
    if not comment:
        raise CaseError("담당자 의견이 필요합니다.")
    with transaction():
        add_comment(
            case_id=case["case_id"],
            author_id=actor["user_id"],
            author_role=actor.get("role") or ROLE_MAKER,
            comment_type="MAKER_OPINION",
            comment=comment,
            analysis_id=payload.get("analysis_id"),
            original_text=payload.get("original_text"),
            revised_text=payload.get("revised_text"),
        )
        fresh = get_case(case["case_id"]) or case
        if fresh.get("status") in {"RECEIVED", "DOCUMENT_REQUESTED", "CHANGES_REQUESTED"}:
            transition_status(
                case["case_id"],
                "IN_REVIEW",
                actor_id=actor["user_id"],
                reason="담당자 검토 재개",
            )
        ok, issues = can_request_checker(case["case_id"])
        if not ok:
            raise CaseError(" / ".join(issues))
        updated = transition_status(
            case["case_id"],
            "CHECKER_REVIEW",
            actor_id=actor["user_id"],
            reason=payload.get("reason") or "승인 담당자에게 전달",
        )
    return {"case": updated}


def handle_request_changes(actor: dict[str, Any], object_id: str | None, payload: dict[str, Any], expected_version: int | None) -> dict[str, Any]:
    if actor.get("role") == ROLE_ADMIN:
        raise CaseError("관리자는 검토 내용을 조회만 할 수 있습니다.")
    case = _case_or_error(object_id)
    reason = (payload.get("reason") or payload.get("comment") or "").strip()
    if not reason:
        raise CaseError("보완 요청 시 의견은 필수입니다.")
    analyses = list_analyses(case_id=case["case_id"], limit=1)
    analysis_id = payload.get("analysis_id") or (analyses[0]["analysis_id"] if analyses else None)
    with transaction():
        add_comment(
            case_id=case["case_id"],
            author_id=actor["user_id"],
            author_role=actor.get("role") or ROLE_CHECKER,
            comment_type="CHECKER_CHANGES_REQUESTED",
            comment=reason,
            analysis_id=analysis_id,
            original_text=payload.get("original_text"),
            revised_text=payload.get("revised_text"),
        )
        updated = transition_status(
            case["case_id"],
            "CHANGES_REQUESTED",
            actor_id=actor["user_id"],
            reason=reason,
        )
        write_audit(
            action="CHECKER_CHANGES_REQUESTED",
            actor_id=actor["user_id"],
            actor_role=actor.get("role"),
            case_id=case["case_id"],
            analysis_id=analysis_id,
            reason=reason,
        )
    return {"case": updated}


def handle_complete_review(actor: dict[str, Any], object_id: str | None, payload: dict[str, Any], expected_version: int | None) -> dict[str, Any]:
    if actor.get("role") == ROLE_ADMIN:
        raise CaseError("관리자는 검토 내용을 조회만 할 수 있습니다.")
    case = _case_or_error(object_id)
    analyses = list_analyses(case_id=case["case_id"], limit=1)
    analysis_id = payload.get("analysis_id") or (analyses[0]["analysis_id"] if analyses else None)
    reason = payload.get("reason") or "검토 완료"
    with transaction():
        add_comment(
            case_id=case["case_id"],
            author_id=actor["user_id"],
            author_role=actor.get("role") or ROLE_CHECKER,
            comment_type="CHECKER_APPROVAL",
            comment=reason,
            analysis_id=analysis_id,
        )
        updated = transition_status(
            case["case_id"],
            "APPROVED",
            actor_id=actor["user_id"],
            reason=reason,
        )
        write_audit(
            action="CHECKER_APPROVED",
            actor_id=actor["user_id"],
            actor_role=actor.get("role"),
            case_id=case["case_id"],
            analysis_id=analysis_id,
            reason=reason,
        )
    return {"case": updated, "display_status": "검토 완료"}


def handle_close_case(actor: dict[str, Any], object_id: str | None, payload: dict[str, Any], expected_version: int | None) -> dict[str, Any]:
    case = _case_or_error(object_id)
    updated = transition_status(
        case["case_id"],
        "CLOSED",
        actor_id=actor["user_id"],
        reason=payload.get("reason") or "종결",
        expected_version=expected_version,
    )
    return {"case": updated}


ACTION_REGISTRY: dict[str, ActionHandler] = {
    "CreateReviewCase": handle_create_review_case,
    "RegisterDocument": handle_register_document,
    "RunAnalysis": handle_run_analysis,
    "SaveAnalysis": handle_save_analysis,
    "AddComment": handle_add_comment,
    "RequestAdditionalDocuments": handle_request_additional_documents,
    "SubmitForCheckerReview": handle_submit_for_checker_review,
    "RequestChanges": handle_request_changes,
    "CompleteReview": handle_complete_review,
    "CloseCase": handle_close_case,
}


def resolve_actor_record(actor_id: str) -> dict[str, Any] | None:
    return get_user(actor_id)
