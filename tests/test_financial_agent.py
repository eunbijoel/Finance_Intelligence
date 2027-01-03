"""Core checks for the public ontology and read-only financial tools."""

import pytest

from analysis.financial_tools import FinancialTools
from ontology.models import Document
from ontology.policies import AccessDenied
from ontology.public import PublicOntologyRepository


def repository():
    companies = [
        {"corp_code": "00000001", "corp_name": "가상기업", "corp_eng_name": "", "stock_code": "000001"},
        {"corp_code": "00000002", "corp_name": "대상기업", "corp_eng_name": "", "stock_code": "000002"},
    ]
    repo = PublicOntologyRepository(companies)
    return repo, repo.search("가상기업")[0]


def test_public_ontology_keeps_unverified_investments_separate():
    repo, company = repository()
    row = {
        "inv_prm": "대상기업",
        "trmend_blce_qota_rt": "30",
        "stlm_dt": "2025-12-31",
        "rcept_no": "20260310000001",
    }
    repo.map_investments(company, [row, row])
    repo.map_investments(company, [row])
    assert [r.link_type for r in repo.relationships.values()] == ["HAS_EQUITY_INVESTMENT"]
    investment = repo.targets(company.object_id, "HAS_EQUITY_INVESTMENT")[0]
    assert investment.candidates[0]["corp_code"] == "00000002"

    repo.map_investments(company, [{**row, "inv_corp_code": "00000002"}])
    assert {r.link_type for r in repo.relationships.values()} == {
        "HAS_EQUITY_INVESTMENT", "INVESTMENT_TARGET", "INVESTS_IN"
    }

    with pytest.raises(AccessDenied):
        repo.add(Document(object_type="Document", object_id="document:1", case_id="1"))
    assert FinancialTools(repo).execute("CreateReviewCase", {})["status"] == "denied"


def test_comparison_uses_ontology_reports_and_separates_statement_types():
    repo, company = repository()
    ids = []
    for year, amount, division in [(2023, 100, "CFS"), (2024, 80, "CFS"), (2025, 60, "CFS")]:
        report = repo.map_financial(company, {
            "period": f"{year}.12",
            "year": year,
            "code": "11011",
            "division": division,
            "accounts": [{
                "name": "영업이익", "statement": "손익계산서",
                "amount": amount, "currency": "KRW",
            }],
        })
        ids.append(report.object_id)
    tools = FinancialTools(repo)
    tools.financial_sets[company.object_id] = {
        "ids": ids, "years": [2023, 2024, 2025], "errors": [], "warnings": [],
    }
    result = tools.execute("compare_financials", {
        "object_ids": [company.object_id], "metrics": ["operating_income"],
    })
    metric = result["data"]["companies"][0]["metrics"]["operating_income"]
    assert metric["trend"] == "연속 감소"
    assert metric["overall_change_pct"] == -40

    repo.objects[ids[-1]].statement_type = "OFS"
    result = tools.execute("compare_financials", {
        "object_ids": [company.object_id], "metrics": ["operating_income"],
    })
    metric = result["data"]["companies"][0]["metrics"]["operating_income"]
    assert metric["trend"] == "판단 불가"
