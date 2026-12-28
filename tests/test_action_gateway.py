"""Governed action gateway: roles, assignment, AI, versions, rollback."""

from __future__ import annotations

from datetime import date, timedelta

import pytest

import config
from governance.action_gateway import ActionDenied, ActionError, execute_action
from governance.context import ai_actor, human_actor
from review.case_management import get_case
from storage import audit_service, database, document_registry
from storage.audit_service import list_audit_logs
from storage.database import get_connection, init_db, save_analysis
from storage.document_registry import list_documents


@pytest.fixture
def db(tmp_path, monkeypatch):
    db_path = tmp_path / "gateway.db"
    monkeypatch.setattr(config, "DB_PATH", db_path)
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(database, "DB_PATH", db_path)
    monkeypatch.setattr(database, "DATA_DIR", tmp_path)
    monkeypatch.setattr(document_registry, "DATA_DIR", tmp_path)
    init_db()
    return db_path


def _payload(**overrides):
    base = {
        "company_name": "테스트SME",
        "company_id": "00126380",
        "stock_code": "005930",
        "application_amount": 1_000_000_000,
        "fund_purpose": "운전자금",
        "loan_product": "일반자금대출",
        "application_date": date.today().isoformat(),
        "due_date": (date.today() + timedelta(days=14)).isoformat(),
        "priority": "NORMAL",
        "maker_id": "maker01",
        "checker_id": "checker01",
    }
    base.update(overrides)
    return base


def _create_case(**overrides):
    outcome = execute_action(human_actor("maker01"), "CreateReviewCase", None, _payload(**overrides))
    return outcome["result"]["case"]


def _prepare_checker_review(case_id: str) -> None:
    execute_action(
        human_actor("maker01"),
        "RegisterDocument",
        case_id,
        {"filename": "plan.txt", "content": b"plan"},
    )
    save_analysis(
        {
            "company_id": "00126380",
            "company_name": "테스트SME",
            "case_id": case_id,
            "analysis_version": 1,
            "review_memo": {"summary": "초안"},
        }
    )
    execute_action(
        human_actor("maker01"),
        "SubmitForCheckerReview",
        case_id,
        {"comment": "검토 의견", "analysis_id": None},
    )


def test_maker_can_create_case_through_gateway(db):
    case = _create_case()
    assert case["status"] == "RECEIVED"
    logs = list_audit_logs(case_id=case["case_id"])
    assert any(lg["action"] == "CASE_CREATED" for lg in logs)


def test_admin_cannot_complete_or_create(db):
    case = _create_case()
    _prepare_checker_review(case["case_id"])
    with pytest.raises(ActionDenied, match="조회만"):
        execute_action(human_actor("admin01"), "CompleteReview", case["case_id"], {"reason": "완료"})
    assert get_case(case["case_id"])["status"] == "CHECKER_REVIEW"
    with pytest.raises(ActionDenied, match="검토 담당자만"):
        execute_action(human_actor("admin01"), "CreateReviewCase", None, _payload(company_name="Admin"))
    denied = [lg for lg in list_audit_logs(case_id=case["case_id"]) if lg["action"] == "ACTION_DENIED"]
    assert denied


def test_unassigned_maker_cannot_register_document(db):
    case = _create_case()
    with pytest.raises(ActionDenied, match="배정"):
        execute_action(
            human_actor("maker02"),
            "RegisterDocument",
            case["case_id"],
            {"filename": "a.txt", "content": b"x"},
        )
    assert list_documents(case["case_id"]) == []


def test_inactive_user_is_denied(db):
    case = _create_case()
    with get_connection() as conn:
        conn.execute("UPDATE users SET active = 0 WHERE user_id = 'maker01'")
    with pytest.raises(ActionDenied, match="비활성"):
        execute_action(
            human_actor("maker01"),
            "RegisterDocument",
            case["case_id"],
            {"filename": "a.txt", "content": b"x"},
        )


def test_ai_actor_cannot_mutate(db):
    case = _create_case()
    with pytest.raises(ActionDenied, match="AI는 업무 상태를 변경할 수 없습니다"):
        execute_action(ai_actor(), "CompleteReview", case["case_id"], {"reason": "완료"})
    with pytest.raises(ActionDenied, match="AI는 업무 상태를 변경할 수 없습니다"):
        execute_action(
            ai_actor(),
            "RegisterDocument",
            case["case_id"],
            {"filename": "a.txt", "content": b"x"},
        )
    assert get_case(case["case_id"])["status"] == "RECEIVED"
    assert list_documents(case["case_id"]) == []


def test_maker_cannot_complete_review(db):
    case = _create_case()
    _prepare_checker_review(case["case_id"])
    with pytest.raises(ActionDenied, match="승인 담당자만"):
        execute_action(human_actor("maker01"), "CompleteReview", case["case_id"], {"reason": "완료"})
    assert get_case(case["case_id"])["status"] == "CHECKER_REVIEW"


def test_invalid_transition_denied(db):
    case = _create_case()
    with pytest.raises(ActionDenied, match="상태 전환 불가"):
        execute_action(human_actor("checker01"), "CompleteReview", case["case_id"], {"reason": "완료"})
    assert get_case(case["case_id"])["status"] == "RECEIVED"


def test_stale_version_denied(db):
    case = _create_case()
    with pytest.raises(ActionDenied, match="새로고침"):
        execute_action(
            human_actor("maker01"),
            "RequestAdditionalDocuments",
            case["case_id"],
            {"reason": "보완"},
            expected_version=0,
        )
    assert get_case(case["case_id"])["status"] == "RECEIVED"


def test_payload_cannot_override_actor_identity(db):
    case = _create_case()
    execute_action(
        human_actor("maker01"),
        "AddComment",
        case["case_id"],
        {
            "comment_type": "MAKER_OPINION",
            "comment": "의견",
            "author_id": "checker01",
            "author_role": "CHECKER",
            "role": "ADMIN",
        },
    )
    from review.case_management import list_comments

    comments = list_comments(case["case_id"])
    assert comments[0]["author_id"] == "maker01"
    assert comments[0]["author_role"] == "MAKER"


def test_audit_failure_rolls_back_status_change(db, monkeypatch):
    case = _create_case()

    def boom(**kwargs):
        raise RuntimeError("simulated audit failure")

    monkeypatch.setattr("review.case_management.write_audit", boom)
    with pytest.raises(ActionError, match="simulated audit failure"):
        execute_action(
            human_actor("maker01"),
            "RequestAdditionalDocuments",
            case["case_id"],
            {"reason": "보완"},
        )
    assert get_case(case["case_id"])["status"] == "RECEIVED"
    logs = list_audit_logs(case_id=case["case_id"])
    assert not any(lg["action"] == "STATUS_CHANGED" for lg in logs)


def test_complete_review_records_checker_outcome(db):
    case = _create_case()
    _prepare_checker_review(case["case_id"])
    outcome = execute_action(
        human_actor("checker01"),
        "CompleteReview",
        case["case_id"],
        {"reason": "자료 확인"},
    )
    assert outcome["result"]["case"]["status"] == "APPROVED"
    assert outcome["result"]["display_status"] == "검토 완료"
    logs = list_audit_logs(case_id=case["case_id"])
    assert any(lg["action"] == "CHECKER_APPROVED" for lg in logs)
