"""Project existing SQLite rows and analysis JSON into ontology objects."""

from __future__ import annotations

from typing import Any

from ontology.models import (
    Analysis,
    AuditEvent,
    Company,
    Document,
    Evidence,
    FinancialReport,
    Relationship,
    ReviewCase,
    Reviewer,
    ReviewOutcome,
    RiskFinding,
)
from review.review_ux import status_label

FINANCIAL_FIELDS = (
    "revenue",
    "operating_income",
    "net_income",
    "total_assets",
    "total_liabilities",
    "total_equity",
    "operating_cash_flow",
    "current_assets",
    "current_liabilities",
    "short_term_borrowings",
    "accounts_receivable",
)


def company_object_id(company_id: str | None, company_name: str | None) -> str:
    if company_id:
        return f"company:{company_id}"
    name = (company_name or "unknown").strip() or "unknown"
    return f"company-name:{name}"


def map_company(
    *,
    company_id: str | None,
    company_name: str,
    stock_code: str | None = None,
    industry: str | None = None,
    case_id: str | None = None,
    data_scope: str = "public",
) -> Company:
    return Company(
        object_type="Company",
        object_id=company_object_id(company_id, company_name),
        case_id=case_id,
        company_id=company_id,
        company_name=company_name,
        stock_code=stock_code,
        industry=industry,
        data_scope=data_scope,
    )


def map_review_case(row: dict[str, Any]) -> ReviewCase:
    return ReviewCase(
        object_type="ReviewCase",
        object_id=f"case:{row['case_id']}",
        case_id=row["case_id"],
        analysis_id=row.get("current_analysis_id"),
        case_number=row.get("case_number") or "",
        company_id=row.get("company_id"),
        company_name=row.get("company_name") or "",
        stock_code=row.get("stock_code"),
        status=row.get("status") or "",
        maker_id=row.get("maker_id"),
        checker_id=row.get("checker_id"),
        application_amount=row.get("application_amount"),
        fund_purpose=row.get("fund_purpose"),
        loan_product=row.get("loan_product"),
        due_date=row.get("due_date"),
        current_analysis_id=row.get("current_analysis_id"),
        version=row.get("version"),
    )


def map_document(row: dict[str, Any]) -> Document:
    """Map a document without exposing filesystem storage paths."""
    return Document(
        object_type="Document",
        object_id=f"document:{row['document_id']}",
        case_id=row.get("case_id"),
        analysis_id=row.get("analysis_id"),
        filename=row.get("filename") or "",
        file_type=row.get("file_type"),
        file_size=row.get("file_size"),
        sha256=row.get("sha256") or "",
        uploaded_by=row.get("uploaded_by"),
        uploaded_at=row.get("uploaded_at"),
        source_version=row.get("source_version"),
    )


def map_analysis(row: dict[str, Any]) -> Analysis:
    return Analysis(
        object_type="Analysis",
        object_id=f"analysis:{row['analysis_id']}",
        case_id=row.get("case_id"),
        analysis_id=row["analysis_id"],
        analysis_version=row.get("analysis_version"),
        company_id=row.get("company_id"),
        company_name=row.get("company_name") or "",
        created_by=row.get("created_by"),
        created_at=row.get("created_at"),
        rule_version=row.get("rule_version"),
        prompt_version=row.get("prompt_version"),
        model_provider=row.get("model_provider"),
        model_name=row.get("model_name"),
    )


def _snapshot_financial_rows(analysis: dict[str, Any]) -> list[dict[str, Any]]:
    snapshot = analysis.get("input_snapshot") or {}
    rows = snapshot.get("financials")
    if isinstance(rows, list):
        return [r for r in rows if isinstance(r, dict)]
    return []


def project_financial_reports(analysis: dict[str, Any]) -> list[FinancialReport]:
    """Project FinancialReport objects only from persisted values.

    Missing statement values are left empty. Ratios are not treated as source
    financial statements, and historical gaps are not filled in.
    """
    analysis_id = analysis["analysis_id"]
    version = analysis.get("analysis_version")
    case_id = analysis.get("case_id")
    persisted_rows = _snapshot_financial_rows(analysis)
    reports: list[FinancialReport] = []

    if persisted_rows:
        for row in persisted_rows:
            year = row.get("year")
            try:
                year_i = int(year) if year is not None else None
            except (TypeError, ValueError):
                year_i = None
            values = {}
            missing = []
            for field in FINANCIAL_FIELDS:
                if field in row and row.get(field) is not None:
                    values[field] = row.get(field)
                else:
                    missing.append(field)
            reports.append(
                FinancialReport(
                    object_type="FinancialReport",
                    object_id=f"report:{analysis_id}:v{version}:{year_i or 'unknown'}",
                    case_id=case_id,
                    analysis_id=analysis_id,
                    analysis_version=version,
                    year=year_i,
                    values=values,
                    missing_fields=missing,
                    available=bool(values),
                    source="persisted_snapshot",
                )
            )
        return reports

    years = (analysis.get("input_snapshot") or {}).get("financial_years") or []
    if not years:
        return []

    for year in years:
        try:
            year_i = int(year)
        except (TypeError, ValueError):
            continue
        reports.append(
            FinancialReport(
                object_type="FinancialReport",
                object_id=f"report:{analysis_id}:v{version}:{year_i}",
                case_id=case_id,
                analysis_id=analysis_id,
                analysis_version=version,
                year=year_i,
                values={},
                missing_fields=list(FINANCIAL_FIELDS),
                available=False,
                source="year_only_snapshot",
            )
        )
    return reports


def finding_object_id(analysis_id: str, version: int | None, rule_id: str | None, index: int) -> str:
    rid = rule_id or "UNNAMED"
    return f"finding:{analysis_id}:v{version}:{rid}:{index}"


def project_risk_findings(analysis: dict[str, Any]) -> list[RiskFinding]:
    findings: list[RiskFinding] = []
    analysis_id = analysis["analysis_id"]
    version = analysis.get("analysis_version")
    for index, signal in enumerate(analysis.get("risk_signals") or []):
        if not isinstance(signal, dict):
            continue
        findings.append(
            RiskFinding(
                object_type="RiskFinding",
                object_id=finding_object_id(analysis_id, version, signal.get("rule_id"), index),
                case_id=analysis.get("case_id"),
                analysis_id=analysis_id,
                analysis_version=version,
                rule_id=signal.get("rule_id"),
                severity=signal.get("severity"),
                title=signal.get("title") or signal.get("description") or "",
                description=signal.get("description") or "",
                review_question=signal.get("review_question"),
                finding_index=index,
            )
        )
    return findings


def _evidence_source_link(
    item: dict[str, Any],
    documents: list[Document],
    reports: list[FinancialReport],
) -> tuple[str | None, str | None]:
    filename = item.get("source_file")
    if filename:
        for doc in documents:
            if doc.filename == filename:
                return "Document", doc.object_id
    source = str(item.get("source") or "")
    if any(token in source for token in ("재무", "DART", "공시", "계산")):
        period = str(item.get("period") or "")
        for report in reports:
            if report.year is not None and str(report.year) == period:
                return "FinancialReport", report.object_id
        if reports:
            return "FinancialReport", reports[-1].object_id
        return "FinancialSnapshot", None
    if filename:
        return "Document", None
    return None, None


def project_finding_evidence(
    analysis: dict[str, Any],
    finding: RiskFinding,
    documents: list[Document],
    reports: list[FinancialReport],
) -> list[Evidence]:
    signals = analysis.get("risk_signals") or []
    if finding.finding_index >= len(signals):
        return []
    signal = signals[finding.finding_index] or {}
    evidence_items = signal.get("evidence") or []
    out: list[Evidence] = []
    for index, item in enumerate(evidence_items):
        if not isinstance(item, dict):
            continue
        sourced_type, sourced_id = _evidence_source_link(item, documents, reports)
        out.append(
            Evidence(
                object_type="Evidence",
                object_id=f"evidence:{finding.object_id}:{index}",
                case_id=analysis.get("case_id"),
                analysis_id=analysis.get("analysis_id"),
                analysis_version=analysis.get("analysis_version"),
                source=item.get("source"),
                source_file=item.get("source_file"),
                period=str(item["period"]) if item.get("period") is not None else None,
                metric=item.get("metric"),
                value=item.get("value"),
                excerpt=item.get("excerpt"),
                location=item.get("location") or item.get("page") or item.get("sheet"),
                sourced_from_type=sourced_type,
                sourced_from_id=sourced_id,
                finding_id=finding.object_id,
            )
        )
    return out


def map_reviewer(row: dict[str, Any]) -> Reviewer:
    return Reviewer(
        object_type="Reviewer",
        object_id=f"reviewer:{row['user_id']}",
        user_id=row["user_id"],
        display_name=row.get("display_name") or row["user_id"],
        role=row.get("role") or "",
        active=bool(row.get("active", 1)),
    )


def map_review_outcome(
    case: dict[str, Any],
    comments: list[dict[str, Any]],
    audit_events: list[dict[str, Any]],
) -> ReviewOutcome:
    status = case.get("status")
    outcome = ReviewOutcome(
        object_type="ReviewOutcome",
        object_id=f"outcome:{case['case_id']}",
        case_id=case["case_id"],
    )
    if status not in {"APPROVED", "CHANGES_REQUESTED", "CLOSED"}:
        return outcome

    checker_types = {"CHECKER_APPROVAL", "CHECKER_CHANGES_REQUESTED"}
    linked_comment = next((c for c in comments if c.get("comment_type") in checker_types), None)
    linked_audit = next(
        (
            ev
            for ev in audit_events
            if ev.get("action") in {"CHECKER_APPROVED", "CHECKER_CHANGES_REQUESTED", "STATUS_CHANGED"}
            and (ev.get("after") or {}).get("status") in {"APPROVED", "CHANGES_REQUESTED", "CLOSED"}
        ),
        None,
    )
    linked_analysis_id = None
    if linked_comment and linked_comment.get("analysis_id"):
        linked_analysis_id = linked_comment.get("analysis_id")
    elif linked_audit and linked_audit.get("analysis_id"):
        linked_analysis_id = linked_audit.get("analysis_id")

    label = {
        "APPROVED": "검토 완료",
        "CHANGES_REQUESTED": "보완 요청",
        "CLOSED": "종결",
    }.get(status, status_label(status))
    outcome.outcome_code = status
    outcome.outcome_label = label
    outcome.reason = (linked_comment or {}).get("comment") or (linked_audit or {}).get("reason")
    outcome.actor_id = (linked_comment or {}).get("author_id") or (linked_audit or {}).get("actor_id")
    outcome.recorded_at = (linked_comment or {}).get("created_at") or (linked_audit or {}).get("created_at")
    outcome.linked_analysis_id = linked_analysis_id
    outcome.analysis_id = linked_analysis_id
    outcome.available = True
    return outcome


def map_audit_event(row: dict[str, Any]) -> AuditEvent:
    return AuditEvent(
        object_type="AuditEvent",
        object_id=f"audit:{row['audit_id']}",
        case_id=row.get("case_id"),
        analysis_id=row.get("analysis_id"),
        action=row.get("action") or "",
        actor_id=row.get("actor_id"),
        actor_role=row.get("actor_role"),
        entity_type=row.get("entity_type"),
        entity_id=row.get("entity_id"),
        reason=row.get("reason"),
        created_at=row.get("created_at"),
    )


def build_case_relationships(
    case: ReviewCase,
    company: Company,
    documents: list[Document],
    analyses: list[Analysis],
    reports: list[FinancialReport],
    findings: list[RiskFinding],
    evidence: list[Evidence],
    reviewers: list[Reviewer],
    outcome: ReviewOutcome,
) -> list[Relationship]:
    links = [
        Relationship("has_case", "Company", company.object_id, "ReviewCase", case.object_id),
    ]
    for doc in documents:
        links.append(Relationship("has_document", "ReviewCase", case.object_id, "Document", doc.object_id))
    for analysis in analyses:
        links.append(Relationship("has_analysis", "ReviewCase", case.object_id, "Analysis", analysis.object_id))
    for reviewer in reviewers:
        links.append(Relationship("assigned_to", "ReviewCase", case.object_id, "Reviewer", reviewer.object_id))
    for report in reports:
        if report.analysis_id:
            links.append(
                Relationship(
                    "references",
                    "Analysis",
                    f"analysis:{report.analysis_id}",
                    "FinancialReport",
                    report.object_id,
                )
            )
    for finding in findings:
        if finding.analysis_id:
            links.append(
                Relationship(
                    "identifies",
                    "Analysis",
                    f"analysis:{finding.analysis_id}",
                    "RiskFinding",
                    finding.object_id,
                )
            )
    for item in evidence:
        if item.finding_id:
            links.append(
                Relationship("supported_by", "RiskFinding", item.finding_id, "Evidence", item.object_id)
            )
        if item.sourced_from_type and item.sourced_from_id:
            links.append(
                Relationship(
                    "sourced_from",
                    "Evidence",
                    item.object_id,
                    item.sourced_from_type,
                    item.sourced_from_id,
                )
            )
    if outcome.available:
        links.append(Relationship("results_in", "ReviewCase", case.object_id, "ReviewOutcome", outcome.object_id))
    return links
