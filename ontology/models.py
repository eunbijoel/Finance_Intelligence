"""Typed business objects projected from existing Finance Intelligence records."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any


def _clean(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: _clean(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_clean(v) for v in value]
    return value


_PUBLIC_EXTENSIONS = {
    "profile", "provenance", "reporting_period", "report_code", "statement_type",
    "currency", "accounts", "comparative",
}


@dataclass
class OntologyObject:
    object_type: str
    object_id: str
    case_id: str | None = None
    analysis_id: str | None = None
    analysis_version: int | None = None

    def to_dict(self) -> dict[str, Any]:
        data = _clean(asdict(self))
        # Preserve the serialized shape of existing review objects.
        for key in _PUBLIC_EXTENSIONS:
            if key in data and data[key] in (None, "", [], {}, False):
                data.pop(key)
        return data


@dataclass
class Company(OntologyObject):
    company_id: str | None = None
    company_name: str = ""
    stock_code: str | None = None
    industry: str | None = None
    data_scope: str = "public"
    profile: dict[str, Any] = field(default_factory=dict)
    provenance: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.object_type = "Company"


@dataclass
class ReviewCase(OntologyObject):
    case_number: str = ""
    company_id: str | None = None
    company_name: str = ""
    stock_code: str | None = None
    status: str = ""
    maker_id: str | None = None
    checker_id: str | None = None
    application_amount: float | None = None
    fund_purpose: str | None = None
    loan_product: str | None = None
    due_date: str | None = None
    current_analysis_id: str | None = None
    version: int | None = None
    data_scope: str = "case"

    def __post_init__(self) -> None:
        self.object_type = "ReviewCase"


@dataclass
class Document(OntologyObject):
    filename: str = ""
    file_type: str | None = None
    file_size: int | None = None
    sha256: str = ""
    uploaded_by: str | None = None
    uploaded_at: str | None = None
    source_version: int | None = None
    data_scope: str = "case"

    def __post_init__(self) -> None:
        self.object_type = "Document"


@dataclass
class FinancialReport(OntologyObject):
    year: int | None = None
    values: dict[str, Any] = field(default_factory=dict)
    missing_fields: list[str] = field(default_factory=list)
    available: bool = False
    source: str = "persisted_snapshot"
    data_scope: str = "case"
    reporting_period: str | None = None
    report_code: str | None = None
    statement_type: str | None = None
    currency: str | None = None
    accounts: list[dict[str, Any]] = field(default_factory=list)
    comparative: bool = False
    provenance: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.object_type = "FinancialReport"


@dataclass
class Analysis(OntologyObject):
    company_id: str | None = None
    company_name: str = ""
    created_by: str | None = None
    created_at: str | None = None
    rule_version: str | None = None
    prompt_version: str | None = None
    model_provider: str | None = None
    model_name: str | None = None
    data_scope: str = "case"

    def __post_init__(self) -> None:
        self.object_type = "Analysis"


@dataclass
class RiskFinding(OntologyObject):
    rule_id: str | None = None
    severity: str | None = None
    title: str = ""
    description: str = ""
    review_question: str | None = None
    finding_index: int = 0
    data_scope: str = "case"

    def __post_init__(self) -> None:
        self.object_type = "RiskFinding"


@dataclass
class Evidence(OntologyObject):
    source: str | None = None
    source_file: str | None = None
    period: str | None = None
    metric: str | None = None
    value: Any = None
    excerpt: str | None = None
    location: str | None = None
    sourced_from_type: str | None = None
    sourced_from_id: str | None = None
    finding_id: str | None = None
    data_scope: str = "case"

    def __post_init__(self) -> None:
        self.object_type = "Evidence"


@dataclass
class Reviewer(OntologyObject):
    user_id: str = ""
    display_name: str = ""
    role: str = ""
    active: bool = True
    data_scope: str = "public"

    def __post_init__(self) -> None:
        self.object_type = "Reviewer"


@dataclass
class ReviewOutcome(OntologyObject):
    outcome_code: str | None = None
    outcome_label: str = "판단 이력 정보 없음"
    reason: str | None = None
    actor_id: str | None = None
    recorded_at: str | None = None
    linked_analysis_id: str | None = None
    available: bool = False
    data_scope: str = "case"

    def __post_init__(self) -> None:
        self.object_type = "ReviewOutcome"


@dataclass
class AuditEvent(OntologyObject):
    action: str = ""
    actor_id: str | None = None
    actor_role: str | None = None
    entity_type: str | None = None
    entity_id: str | None = None
    reason: str | None = None
    created_at: str | None = None
    data_scope: str = "case"

    def __post_init__(self) -> None:
        self.object_type = "AuditEvent"


@dataclass
class PublicObject(OntologyObject):
    """Base for additional objects derived only from public disclosures."""

    name: str = ""
    reporting_period: str | None = None
    provenance: dict[str, Any] = field(default_factory=dict)
    data_scope: str = "public"

    def __post_init__(self) -> None:
        self.object_type = type(self).__name__


@dataclass
class Shareholder(PublicObject):
    relation: str | None = None
    stock_kind: str | None = None
    ownership_ratio: float | None = None
    shares: float | None = None
    candidates: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class Disclosure(PublicObject):
    receipt: str | None = None
    filed_at: str | None = None
    filer: str | None = None


@dataclass
class EquityInvestment(PublicObject):
    """A disclosed investment fact. The investee itself is a separate Company."""

    investee_name: str = ""
    purpose: str | None = None
    ownership_ratio: float | None = None
    book_value: float | None = None
    first_acquired: str | None = None
    candidates: list[dict[str, Any]] = field(default_factory=list)
    target_corp_code: str | None = None


@dataclass
class Classification(PublicObject):
    category: str = ""
    code: str = ""


@dataclass
class FinancialAccount(PublicObject):
    account: dict[str, Any] = field(default_factory=dict)


@dataclass
class Relationship:
    link_type: str
    source_type: str
    source_id: str
    target_type: str
    target_id: str
    source: str | None = None
    reporting_period: str | None = None
    ownership_ratio: float | None = None
    disclosure_reference: str | None = None
    retrieved_at: str | None = None

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        for key in ("source", "reporting_period", "ownership_ratio", "disclosure_reference", "retrieved_at"):
            if data[key] is None:
                data.pop(key)
        return data
