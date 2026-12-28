"""Ontology mapping, missing data, and case-scoped access tests."""

from __future__ import annotations

from datetime import date, timedelta

import pytest

import config
from ontology.mappings import project_financial_reports, project_risk_findings
from ontology.repository import AccessDenied, OntologyRepository
from review.case_management import CaseError, create_case, get_case, transition_status
from storage import database, document_registry
from storage.database import init_db, save_analysis
from storage.document_registry import register_document


@pytest.fixture
def db(tmp_path, monkeypatch):
    db_path = tmp_path / "ontology.db"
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


def _save_analysis(case_id: str, **overrides):
    record = {
        "company_id": "00126380",
        "company_name": "테스트SME",
        "case_id": case_id,
        "analysis_version": 1,
        "review_memo": {"summary": "초안"},
        "input_snapshot": {
            "company": {"corp_code": "00126380"},
            "financial_years": [2024],
            "financials": [
                {
                    "year": 2024,
                    "revenue": 1200,
                    "operating_income": 80,
                    "current_assets": 450,
                    "current_liabilities": 400,
                }
            ],
        },
        "risk_signals": [
            {
                "rule_id": "CURRENT_RATIO_DECLINE",
                "severity": "medium",
                "title": "유동비율 하락",
                "description": "유동비율이 하락했습니다.",
                "review_question": "단기 유동성을 확인해 주세요.",
                "evidence": [
                    {
                        "source": "재무비율",
                        "period": "2024",
                        "value": 92,
                    }
                ],
            }
        ],
        "ratios": {"latest": {"current_ratio": {"value": 92}}},
    }
    record.update(overrides)
    return save_analysis(record)


def test_maps_case_objects_and_relationships(db):
    case = create_case(_payload(), created_by="maker01")
    register_document(
        case_id=case["case_id"],
        filename="plan.txt",
        content=b"plan",
        uploaded_by="maker01",
    )
    aid = _save_analysis(case["case_id"])
    repo = OntologyRepository("maker01")
    context = repo.get_review_context(case["case_id"])

    assert context["case"]["object_type"] == "ReviewCase"
    assert context["company"]["company_name"] == "테스트SME"
    assert context["documents"][0]["filename"] == "plan.txt"
    assert "storage_path" not in context["documents"][0]
    assert context["analyses"][0]["analysis_id"] == aid
    assert context["risk_findings"][0]["rule_id"] == "CURRENT_RATIO_DECLINE"
    assert context["risk_findings"][0]["analysis_version"] == 1
    link_types = {rel["link_type"] for rel in context["relationships"]}
    assert {"has_case", "has_document", "has_analysis", "assigned_to", "identifies", "supported_by"} <= link_types


def test_financial_report_uses_persisted_values_only(db):
    case = create_case(_payload(), created_by="maker01")
    _save_analysis(case["case_id"])
    reports = OntologyRepository("maker01").get_financial_reports(case["case_id"])
    assert len(reports) == 1
    assert reports[0].available is True
    assert reports[0].values["revenue"] == 1200
    assert reports[0].values["current_assets"] == 450
    assert "total_equity" in reports[0].missing_fields
    assert "total_equity" not in reports[0].values


def test_missing_financial_snapshot_does_not_fabricate_values(db):
    analysis = {
        "analysis_id": "legacy-analysis",
        "case_id": "case-x",
        "analysis_version": 1,
        "input_snapshot": {"financial_years": [2025], "company": {"corp_code": "001"}},
        "ratios": {"latest": {"current_ratio": {"value": 92}}},
        "risk_signals": [],
    }
    reports = project_financial_reports(analysis)
    assert len(reports) == 1
    assert reports[0].available is False
    assert reports[0].values == {}
    assert reports[0].year == 2025
    findings = project_risk_findings({**analysis, "risk_signals": []})
    assert findings == []


def test_maker_cannot_read_other_case(db):
    case_a = create_case(_payload(company_name="A", maker_id="maker01"), created_by="maker01")
    case_b = create_case(_payload(company_name="B", maker_id="maker02"), created_by="maker02")
    _save_analysis(case_b["case_id"], company_name="B")
    repo = OntologyRepository("maker01")
    repo.get_review_case(case_a["case_id"])
    with pytest.raises(AccessDenied):
        repo.get_review_case(case_b["case_id"])
    with pytest.raises(AccessDenied):
        repo.get_risk_findings(case_b["case_id"])
    with pytest.raises(AccessDenied):
        repo.get_case_documents(case_b["case_id"])


def test_admin_can_view_but_cannot_complete_review(db):
    case = create_case(_payload(), created_by="maker01")
    cid = case["case_id"]
    transition_status(cid, "IN_REVIEW", actor_id="maker01")
    transition_status(cid, "CHECKER_REVIEW", actor_id="maker01")

    admin_repo = OntologyRepository("admin01")
    loaded = admin_repo.get_review_case(cid)
    assert loaded.case_id == cid
    assert any(c.case_id == cid for c in admin_repo.list_accessible_cases())

    with pytest.raises(CaseError, match="조회만"):
        transition_status(cid, "APPROVED", actor_id="admin01", reason="admin complete")
    assert get_case(cid)["status"] == "CHECKER_REVIEW"

    with pytest.raises(CaseError, match="조회만"):
        create_case(_payload(company_name="AdminCreate"), created_by="admin01")


def test_public_company_excludes_case_private_fields(db):
    create_case(_payload(), created_by="maker01")
    company = OntologyRepository("maker02").get_public_company(company_id="00126380")
    payload = company.to_dict()
    assert payload["company_name"] == "테스트SME"
    assert payload["data_scope"] == "public"
    assert "application_amount" not in payload
    assert "fund_purpose" not in payload
    assert "notes" not in payload


def test_inactive_actor_cannot_open_repository(db):
    with database.get_connection() as conn:
        conn.execute("UPDATE users SET active = 0 WHERE user_id = 'maker01'")
    with pytest.raises(AccessDenied, match="비활성"):
        OntologyRepository("maker01")
