"""Actor-aware ontology repository over the existing SQLite database."""

from __future__ import annotations

from typing import Any

from review.case_management import get_case, list_cases, list_comments
from storage.audit_service import list_audit_logs
from storage.database import get_analysis, get_user, list_analyses
from storage.document_registry import list_documents
from ontology.mappings import (
    build_case_relationships,
    map_analysis,
    map_audit_event,
    map_company,
    map_document,
    map_review_case,
    map_review_outcome,
    map_reviewer,
    project_financial_reports,
    project_finding_evidence,
    project_risk_findings,
)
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
from ontology.policies import (
    AccessDenied,
    OntologyError,
    assert_case_access,
    can_read_case,
    can_read_legacy_analysis,
    load_actor,
)


class OntologyRepository:
    """Read-only business object access with case-level authorization."""

    def __init__(self, actor_id: str) -> None:
        self.actor = load_actor(actor_id)

    def _case_row(self, case_id: str) -> dict[str, Any]:
        return assert_case_access(self.actor, get_case(case_id))

    def get_public_company(
        self,
        *,
        company_id: str | None = None,
        company_name: str | None = None,
        stock_code: str | None = None,
    ) -> Company:
        """Return public company identity only. Case amounts and documents are excluded."""
        if not company_id and not company_name and not stock_code:
            raise OntologyError("기업 식별 정보가 없습니다.")
        for case in list_cases(limit=500):
            if company_id and case.get("company_id") == company_id:
                return map_company(
                    company_id=case.get("company_id"),
                    company_name=case.get("company_name") or "",
                    stock_code=case.get("stock_code"),
                    data_scope="public",
                )
            if stock_code and case.get("stock_code") == stock_code:
                return map_company(
                    company_id=case.get("company_id"),
                    company_name=case.get("company_name") or "",
                    stock_code=case.get("stock_code"),
                    data_scope="public",
                )
            if company_name and case.get("company_name") == company_name:
                return map_company(
                    company_id=case.get("company_id"),
                    company_name=case.get("company_name") or "",
                    stock_code=case.get("stock_code"),
                    data_scope="public",
                )
        return map_company(
            company_id=company_id,
            company_name=company_name or company_id or stock_code or "",
            stock_code=stock_code,
            data_scope="public",
        )

    def list_accessible_cases(self) -> list[ReviewCase]:
        rows = [row for row in list_cases(limit=500) if can_read_case(self.actor, row)]
        return [map_review_case(row) for row in rows]

    def get_review_case(self, case_id: str) -> ReviewCase:
        return map_review_case(self._case_row(case_id))

    def get_case_company(self, case_id: str) -> Company:
        case = self._case_row(case_id)
        return map_company(
            company_id=case.get("company_id"),
            company_name=case.get("company_name") or "",
            stock_code=case.get("stock_code"),
            case_id=case_id,
            data_scope="case",
        )

    def get_case_documents(self, case_id: str) -> list[Document]:
        self._case_row(case_id)
        return [map_document(row) for row in list_documents(case_id)]

    def get_document(self, document_id: str) -> Document:
        from storage.document_registry import get_document

        row = get_document(document_id)
        if not row:
            raise OntologyError("문서를 찾을 수 없습니다.")
        case_id = row.get("case_id")
        if not case_id:
            raise AccessDenied("건에 연결되지 않은 문서는 조회할 수 없습니다.")
        self._case_row(case_id)
        return map_document(row)

    def get_case_analyses(self, case_id: str) -> list[Analysis]:
        self._case_row(case_id)
        return [map_analysis(row) for row in list_analyses(case_id=case_id, limit=100)]

    def get_analysis(self, analysis_id: str) -> Analysis:
        row = get_analysis(analysis_id)
        if not row:
            raise OntologyError("분석을 찾을 수 없습니다.")
        case_id = row.get("case_id")
        if case_id:
            self._case_row(case_id)
        elif not can_read_legacy_analysis(self.actor, row):
            raise AccessDenied("이 분석을 조회할 권한이 없습니다.")
        return map_analysis(row)

    def _analysis_row_for_case(self, case_id: str, analysis_id: str | None = None) -> dict[str, Any] | None:
        self._case_row(case_id)
        if analysis_id:
            row = get_analysis(analysis_id)
            if not row:
                raise OntologyError("분석을 찾을 수 없습니다.")
            if row.get("case_id") != case_id:
                raise AccessDenied("다른 검토 건의 분석은 조회할 수 없습니다.")
            return row
        rows = list_analyses(case_id=case_id, limit=1)
        return rows[0] if rows else None

    def get_financial_reports(self, case_id: str, analysis_id: str | None = None) -> list[FinancialReport]:
        row = self._analysis_row_for_case(case_id, analysis_id)
        if not row:
            return []
        return project_financial_reports(row)

    def get_risk_findings(self, case_id: str, analysis_id: str | None = None) -> list[RiskFinding]:
        row = self._analysis_row_for_case(case_id, analysis_id)
        if not row:
            return []
        return project_risk_findings(row)

    def get_finding_evidence(self, case_id: str, finding_id: str) -> list[Evidence]:
        self._case_row(case_id)
        analyses = list_analyses(case_id=case_id, limit=100)
        documents = self.get_case_documents(case_id)
        for analysis in analyses:
            findings = project_risk_findings(analysis)
            reports = project_financial_reports(analysis)
            for finding in findings:
                if finding.object_id == finding_id:
                    return project_finding_evidence(analysis, finding, documents, reports)
        raise OntologyError("위험 항목을 찾을 수 없습니다.")

    def get_case_reviewers(self, case_id: str) -> list[Reviewer]:
        case = self._case_row(case_id)
        reviewers: list[Reviewer] = []
        for user_id in (case.get("maker_id"), case.get("checker_id")):
            if not user_id:
                continue
            user = get_user(user_id)
            if user:
                reviewers.append(map_reviewer(user))
        return reviewers

    def get_review_outcome(self, case_id: str) -> ReviewOutcome:
        case = self._case_row(case_id)
        comments = list_comments(case_id)
        audits = list_audit_logs(case_id=case_id, limit=200)
        return map_review_outcome(case, comments, audits)

    def get_audit_events(self, case_id: str) -> list[AuditEvent]:
        self._case_row(case_id)
        return [map_audit_event(row) for row in list_audit_logs(case_id=case_id, limit=200)]

    def get_case_relationships(self, case_id: str) -> list[Relationship]:
        case = self.get_review_case(case_id)
        company = self.get_case_company(case_id)
        documents = self.get_case_documents(case_id)
        analyses = self.get_case_analyses(case_id)
        reports: list[FinancialReport] = []
        findings: list[RiskFinding] = []
        evidence: list[Evidence] = []
        for analysis in analyses:
            reports.extend(self.get_financial_reports(case_id, analysis.analysis_id))
            case_findings = self.get_risk_findings(case_id, analysis.analysis_id)
            findings.extend(case_findings)
            for finding in case_findings:
                evidence.extend(self.get_finding_evidence(case_id, finding.object_id))
        reviewers = self.get_case_reviewers(case_id)
        outcome = self.get_review_outcome(case_id)
        return build_case_relationships(
            case, company, documents, analyses, reports, findings, evidence, reviewers, outcome
        )

    def get_review_context(self, case_id: str) -> dict[str, Any]:
        """Assemble the case graph used by the review detail view."""
        case = self.get_review_case(case_id)
        analyses = self.get_case_analyses(case_id)
        latest_id = analyses[0].analysis_id if analyses else None
        findings = self.get_risk_findings(case_id, latest_id) if latest_id else []
        evidence: list[Evidence] = []
        for finding in findings:
            evidence.extend(self.get_finding_evidence(case_id, finding.object_id))
        return {
            "company": self.get_case_company(case_id).to_dict(),
            "case": case.to_dict(),
            "documents": [d.to_dict() for d in self.get_case_documents(case_id)],
            "analyses": [a.to_dict() for a in analyses],
            "financial_reports": [r.to_dict() for r in self.get_financial_reports(case_id, latest_id)]
            if latest_id
            else [],
            "risk_findings": [f.to_dict() for f in findings],
            "evidence": [e.to_dict() for e in evidence],
            "reviewers": [r.to_dict() for r in self.get_case_reviewers(case_id)],
            "outcome": self.get_review_outcome(case_id).to_dict(),
            "relationships": [rel.to_dict() for rel in self.get_case_relationships(case_id)],
        }
