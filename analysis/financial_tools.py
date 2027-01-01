"""Read-only agent tools over the public financial ontology."""

from __future__ import annotations

import inspect
import json
from typing import Any

from analysis.financial_analysis import _pct_change, _safe_div
from ontology import explorer as dart
from ontology.models import Company, Disclosure, EquityInvestment, FinancialReport, Shareholder
from ontology.policies import AccessDenied, OntologyError
from ontology.public import PUBLIC_ACCOUNTS, PublicOntologyRepository, object_label

METRICS = {
    "revenue": "매출액",
    "operating_income": "영업이익",
    "net_income": "당기순이익",
    "total_assets": "자산총계",
    "total_liabilities": "부채총계",
    "total_equity": "자본총계",
}
DEFAULT_METRICS = ["revenue", "operating_income", "net_income"]
CANDIDATE_NOTE = (
    "DART 주주·출자 정보에는 상대방의 DART 고유번호가 없습니다. "
    "동일 명칭 후보는 동일 기업으로 확인된 관계가 아니며, 해당 후보의 재무정보는 참고 자료입니다."
)
CONTROL_NOTE = "출자 관계만으로 경영 지배, 종속 관계 또는 재무적 위험의 전이를 단정할 수 없습니다."


def _int(value: Any, name: str, low: int, high: int) -> int:
    if isinstance(value, bool):
        raise ValueError(f"{name}은(는) 정수여야 합니다.")
    try:
        result = int(value)
    except (TypeError, ValueError):
        raise ValueError(f"{name}은(는) 정수여야 합니다.") from None
    if isinstance(value, float) and result != value:
        raise ValueError(f"{name}은(는) 정수여야 합니다.")
    if not low <= result <= high:
        raise ValueError(f"{name}은(는) {low}~{high} 범위여야 합니다.")
    return result


def _list(value: Any, name: str, maximum: int = 10) -> list[Any]:
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list) or not value:
        raise ValueError(f"{name}에 하나 이상의 값이 필요합니다.")
    result = list(dict.fromkeys(value))
    if len(result) > maximum:
        raise ValueError(f"{name}은(는) 한 번에 최대 {maximum}개까지 지정할 수 있습니다.")
    return result


def compact(obj: Any) -> dict[str, Any]:
    """Serialize an ontology object without empty or internal fields."""
    data = obj.to_dict()
    for key in ("case_id", "analysis_id", "analysis_version", "data_scope", "accounts"):
        data.pop(key, None)
    if isinstance(obj, FinancialReport):
        data["values"] = {METRICS.get(k, k): v for k, v in obj.values.items()}
        data["display_values"] = {
            METRICS.get(k, k): dart.format_amount(v, obj.currency or "")
            for k, v in obj.values.items()
        }
        data["statement_name"] = "연결재무제표" if obj.statement_type == "CFS" else "별도재무제표"
        data["missing_fields"] = [METRICS.get(k, k) for k in obj.missing_fields]
    return {k: v for k, v in data.items() if v is not None and v != "" and v != []}


class FinancialTools:
    def __init__(self, repository: PublicOntologyRepository) -> None:
        self.repo = repository
        self.used_objects: dict[str, None] = {}
        self.used_relationships: dict[tuple[Any, ...], dict[str, Any]] = {}
        self.financial_sets: dict[str, dict[str, Any]] = {}
        self.traversals: list[dict[str, Any]] = []
        self.candidate_origins: dict[str, list[str]] = {}
        self.direct_companies: set[str] = set()

    def _result(self, object_id: Any, objects: list[Any], *, data: Any = None,
                status: str = "ok", limitations: list[str] | None = None,
                extra_relationships: list[Any] | None = None) -> dict[str, Any]:
        unique = {o.object_id: o for o in objects}
        ids = set(unique)
        relationships = []
        for rel in self.repo.relationships.values():
            if rel.source_id in ids and rel.target_id in ids:
                relationships.append(rel)
        for rel in extra_relationships or []:
            if rel not in relationships:
                relationships.append(rel)

        sources = []
        periods = []
        for obj in unique.values():
            self.used_objects[obj.object_id] = None
            p = getattr(obj, "provenance", {}) or {}
            if p:
                source = {"object_id": obj.object_id, **{k: v for k, v in p.items() if v is not None}}
                sources.append(source)
            period = getattr(obj, "reporting_period", None)
            if period and period not in periods:
                periods.append(period)
        rel_data = []
        for rel in relationships:
            key = (rel.link_type, rel.source_id, rel.target_id, rel.reporting_period)
            item = rel.to_dict()
            self.used_relationships[key] = item
            rel_data.append(item)
        return {
            "status": status,
            "object_id": object_id,
            "data": data if data is not None else [compact(o) for o in unique.values()],
            "relationships": rel_data,
            "source": sources,
            "reporting_period": sorted(periods),
            "limitations": list(dict.fromkeys(limitations or [])),
        }

    def execute(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        if name not in TOOL_NAMES:
            return self.error(f"허용되지 않은 도구입니다: {name}. 공개 기업정보 조회 도구만 사용할 수 있습니다.", "denied")
        if not isinstance(arguments, dict):
            return self.error("도구 인자는 JSON 객체여야 합니다.", "invalid_arguments")
        function = getattr(self, name)
        try:
            inspect.signature(function).bind(**arguments)
        except TypeError as exc:
            return self.error(f"{name} 인자 오류: {exc}", "invalid_arguments")
        try:
            return function(**arguments)
        except dart.DartLimitError as exc:
            return self.error(str(exc), "limit_reached")
        except dart.DartError as exc:
            return self.error(str(exc), "api_error")
        except AccessDenied as exc:
            return self.error(str(exc), "denied")
        except (OntologyError, ValueError, TypeError) as exc:
            return self.error(str(exc), "invalid_arguments")

    @staticmethod
    def error(message: str, status: str = "error") -> dict[str, Any]:
        return {
            "status": status,
            "object_id": None,
            "data": [],
            "relationships": [],
            "source": [],
            "reporting_period": [],
            "limitations": [message],
        }

    def search_company(self, query: str, limit: int = 5) -> dict[str, Any]:
        if not isinstance(query, str) or not query.strip():
            raise ValueError("검색할 기업명 또는 종목코드가 필요합니다.")
        query = query.strip()
        if query.startswith("company:"):
            query = query.split(":", 1)[1]
        limit = _int(limit, "limit", 1, 10)
        companies = self.repo.search(query, limit=limit)
        q = dart.normalize(query)
        exact = []
        directory = self.repo._directory
        for company in companies:
            row = directory.get(company.company_id or "", {})
            if q in {
                company.company_id, company.stock_code,
                dart.normalize(company.company_name), dart.normalize(row.get("corp_eng_name")),
            }:
                exact.append(company.object_id)
        limitations = []
        if len(exact) > 1:
            limitations.append("같은 검색어와 일치하는 기업이 여러 개입니다. DART 고유번호로 구분해야 합니다.")
        elif companies and not exact:
            limitations.append("정확히 일치하는 기업이 없어 부분 일치 검색 결과를 반환했습니다.")
        data = {
            "companies": [
                {
                    "object_id": c.object_id,
                    "corp_code": c.company_id,
                    "company_name": c.company_name,
                    "stock_code": c.stock_code,
                    "listing": "종목코드 있음" if c.stock_code else "종목코드 없음",
                }
                for c in companies
            ],
            "exact_matches": exact,
        }
        return self._result(
            exact[0] if len(exact) == 1 else None,
            companies, data=data, status="ok" if companies else "no_data", limitations=limitations,
        )

    def get_company_profile(self, object_id: str) -> dict[str, Any]:
        company = self.repo.profile(object_id)
        limitations = []
        if company.industry:
            limitations.append("업종은 OpenDART가 제공하는 업종 코드입니다.")
        related = self.repo.targets(company.object_id, "HAS_INDUSTRY") + self.repo.targets(company.object_id, "LISTED_IN")
        return self._result(company.object_id, [company, *related], data=compact(company), limitations=limitations)

    def _sorted_investments(self, investments: list[EquityInvestment], sort: str = "book_value") -> list[EquityInvestment]:
        if sort == "ownership":
            return sorted(investments, key=lambda i: (
                i.ownership_ratio is not None, i.ownership_ratio or 0, i.book_value or 0
            ), reverse=True)
        return sorted(investments, key=lambda i: (
            i.book_value is not None, i.book_value or 0, i.ownership_ratio or 0
        ), reverse=True)

    def _investment_objects(self, company: Company, year: int | None = None) -> tuple[list[EquityInvestment], dict]:
        loaded = self.repo.ownership(company.object_id, "investments", year)
        allowed = set(loaded["ids"])
        investments = [
            obj for obj in self.repo.targets(company.object_id, "HAS_EQUITY_INVESTMENT")
            if obj.object_id in allowed
        ]
        return investments, loaded

    def get_company_relationships(self, object_id: str, relation: str = "investments",
                                  limit: int = 10, sort: str = "book_value",
                                  year: int | None = None, candidates_only: bool = False) -> dict[str, Any]:
        company = self.repo.company(object_id)
        if relation not in {"investments", "shareholders", "both"}:
            raise ValueError("relation은 investments, shareholders, both 중 하나여야 합니다.")
        if sort not in {"book_value", "ownership"}:
            raise ValueError("sort는 book_value 또는 ownership이어야 합니다.")
        limit = _int(limit, "limit", 1, 20)
        if year is not None:
            year = _int(year, "year", 2015, dart.now().year)
        objects: list[Any] = [company]
        data: dict[str, Any] = {"company": company.company_name}
        limitations = [CONTROL_NOTE]
        errors = 0
        found = 0

        kinds = ["investments", "shareholders"] if relation == "both" else [relation]
        for kind in kinds:
            try:
                if kind == "investments":
                    investments, loaded = self._investment_objects(company, year)
                    total = len(investments)
                    ordered = self._sorted_investments(investments, sort)
                    if candidates_only:
                        ordered = [
                            i for i in ordered
                            if self.repo.targets(i.object_id, "INVESTMENT_TARGET") or i.candidates
                        ]
                    shown = ordered[:limit]
                    objects.extend(shown)
                    entries = []
                    for investment in shown:
                        targets = self.repo.targets(investment.object_id, "INVESTMENT_TARGET")
                        objects.extend(targets)
                        entries.append({
                            "object_id": investment.object_id,
                            "investee_name": investment.investee_name,
                            "purpose": investment.purpose,
                            "ownership_ratio_pct": investment.ownership_ratio,
                            "book_value": investment.book_value,
                            "book_value_display": dart.format_amount(investment.book_value),
                            "reporting_period": investment.reporting_period,
                            "disclosure_reference": investment.provenance.get("disclosure_reference"),
                            "confirmed_targets": [t.object_id for t in targets],
                            "unverified_candidates": investment.candidates,
                        })
                    data["investments"] = {
                        "total": total,
                        "returned": len(shown),
                        "sort": sort,
                        "reporting_period": loaded["period"],
                        "with_confirmed_target": sum(
                            bool(self.repo.targets(i.object_id, "INVESTMENT_TARGET")) for i in investments
                        ),
                        "with_unverified_candidates": sum(bool(i.candidates) for i in investments),
                        "without_identified_or_candidate_company": sum(
                            not i.candidates and not self.repo.targets(i.object_id, "INVESTMENT_TARGET")
                            for i in investments
                        ),
                        "items": entries,
                    }
                    found += len(shown)
                    if total > len(shown):
                        limitations.append(f"{company.company_name}의 출자 내역 전체 {total}건 중 {len(shown)}건을 반환했습니다.")
                else:
                    loaded = self.repo.ownership(company.object_id, "shareholders", year)
                    allowed = set(loaded["ids"])
                    holders = [
                        h for h in self.repo.targets(company.object_id, "HAS_SHAREHOLDER")
                        if h.object_id in allowed
                    ]
                    holders.sort(key=lambda h: h.ownership_ratio if h.ownership_ratio is not None else -1, reverse=True)
                    shown_holders = holders[:limit]
                    objects.extend(shown_holders)
                    data["shareholders"] = {
                        "total": len(holders),
                        "returned": len(shown_holders),
                        "reporting_period": loaded["period"],
                        "items": [
                            {
                                "object_id": h.object_id,
                                "name": h.name,
                                "relation": h.relation,
                                "stock_kind": h.stock_kind,
                                "ownership_ratio_pct": h.ownership_ratio,
                                "reporting_period": h.reporting_period,
                                "disclosure_reference": h.provenance.get("disclosure_reference"),
                            }
                            for h in shown_holders
                        ],
                    }
                    found += len(shown_holders)
                    if len(holders) > len(shown_holders):
                        limitations.append(f"{company.company_name}의 주주 정보 전체 {len(holders)}건 중 {len(shown_holders)}건을 반환했습니다.")
                if not loaded["ids"]:
                    limitations.append(
                        f"{company.company_name}: OpenDART에서 "
                        f"{'출자' if kind == 'investments' else '주주'} 정보를 찾을 수 없습니다."
                    )
            except dart.DartError as exc:
                errors += 1
                data[kind] = {"status": "limit_reached" if isinstance(exc, dart.DartLimitError) else "api_error",
                              "error": str(exc)}
                limitations.append(str(exc))
        if found:
            limitations.append(CANDIDATE_NOTE)
        if errors and not found:
            status = "api_error"
        elif errors or not found:
            status = "partial" if found else "no_data"
        else:
            status = "ok"
        return self._result(company.object_id, objects, data=data, status=status, limitations=limitations)

    def _resolve_financial_targets(self, object_ids: list[str], follow_investments: bool,
                                   include_unverified_candidates: bool, max_related: int
                                   ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, Any]]:
        resolved: dict[str, dict[str, Any]] = {}
        excluded: list[dict[str, Any]] = []
        coverage: dict[str, Any] = {}

        def add_investment(investment: EquityInvestment, origin: str | None = None) -> None:
            owners = self.repo.related(investment.object_id, "HAS_EQUITY_INVESTMENT", incoming=True)
            owner = origin or (owners[0].source_id if owners else None)
            targets = self.repo.targets(investment.object_id, "INVESTMENT_TARGET")
            company = None
            identification = None
            if targets:
                company = targets[0]
                identification = "confirmed"
            elif include_unverified_candidates and len(investment.candidates) == 1:
                company = self.repo.register_candidate(investment, investment.candidates[0]["object_id"])
                identification = "unverified_same_name"
                self.candidate_origins.setdefault(company.object_id, [])
                if investment.object_id not in self.candidate_origins[company.object_id]:
                    self.candidate_origins[company.object_id].append(investment.object_id)
            if company is None:
                if len(investment.candidates) > 1:
                    reason = "동일 명칭의 후보 기업이 여러 개여서 대상을 특정할 수 없습니다."
                elif investment.candidates:
                    reason = "동일 명칭 후보만 있으며 미확인 후보 조회가 선택되지 않았습니다."
                else:
                    reason = "DART 기업 목록에서 대상 기업을 식별할 수 없습니다."
                excluded.append({
                    "object_id": investment.object_id,
                    "name": investment.investee_name,
                    "status": "unidentified",
                    "reason": reason,
                })
                return
            traversal = {
                "from": owner,
                "investment": investment.object_id,
                "to": company.object_id,
                "identification": identification,
            }
            self.traversals.append(traversal)
            resolved.setdefault(company.object_id, {
                "company": company,
                "identification": identification,
                "investment": investment,
                "owner": owner,
            })

        for identifier in object_ids:
            obj = self.repo.objects.get(identifier)
            if obj is None and re_code(identifier):
                obj = self.repo.objects.get(f"company:{identifier}")
            if isinstance(obj, Company):
                if follow_investments:
                    investments, loaded = self._investment_objects(obj)
                    ordered = self._sorted_investments(investments, "book_value")

                    def priority(i: EquityInvestment) -> tuple:
                        confirmed = bool(self.repo.targets(i.object_id, "INVESTMENT_TARGET"))
                        unique = include_unverified_candidates and len(i.candidates) == 1
                        listed = unique and bool(i.candidates[0].get("stock_code"))
                        return (0 if confirmed else 1 if listed else 2 if unique else 3,)

                    ordered = sorted(ordered, key=priority)
                    eligible = [
                        i for i in ordered
                        if self.repo.targets(i.object_id, "INVESTMENT_TARGET")
                        or (include_unverified_candidates and len(i.candidates) == 1)
                    ]
                    chosen = eligible[:max_related]
                    for investment in chosen:
                        add_investment(investment, obj.object_id)
                    unavailable = [i for i in ordered if i not in eligible]
                    coverage[obj.object_id] = {
                        "company": obj.company_name,
                        "total_investments": len(investments),
                        "selected_investments": len(chosen),
                        "not_selected": len(investments) - len(chosen),
                        "unidentified_or_ambiguous": len(unavailable),
                        "reporting_period": loaded["period"],
                        "selection_rule": "확인된 대상, 상장 동일명칭 후보, 기타 단일 동일명칭 후보 순이며 같은 그룹에서는 장부금액이 큰 순서",
                        "unidentified_examples": [
                            {"name": i.investee_name, "candidates": len(i.candidates)}
                            for i in unavailable[:8]
                        ],
                    }
                else:
                    identification = "direct"
                    investment = None
                    owner = None
                    if obj.object_id in self.candidate_origins and obj.object_id not in self.direct_companies:
                        identification = "unverified_same_name"
                        investment = self.repo.get(self.candidate_origins[obj.object_id][0])
                    resolved.setdefault(obj.object_id, {
                        "company": obj, "identification": identification,
                        "investment": investment, "owner": owner,
                    })
            elif isinstance(obj, EquityInvestment):
                add_investment(obj)
            else:
                raise OntologyError(f"조회된 공개 기업 또는 출자 객체가 아닙니다: {identifier}")
        if len(resolved) > 10:
            raise ValueError("재무정보는 한 번에 최대 10개 기업까지 조회할 수 있습니다.")
        return list(resolved.values()), excluded, coverage

    def get_financial_statements(self, object_ids: list[str], years: int = 3,
                                 end_year: int | None = None, statement_type: str = "auto",
                                 follow_investments: bool = False,
                                 include_unverified_candidates: bool = False,
                                 max_related: int = 8) -> dict[str, Any]:
        object_ids = _list(object_ids, "object_ids", 10)
        years = _int(years, "years", 1, 5)
        if end_year is not None:
            end_year = _int(end_year, "end_year", 2015, dart.now().year)
        if statement_type not in {"auto", "CFS", "OFS"}:
            raise ValueError("statement_type은 auto, CFS, OFS 중 하나여야 합니다.")
        max_related = _int(max_related, "max_related", 1, 10)
        targets, excluded, coverage = self._resolve_financial_targets(
            object_ids, bool(follow_investments), bool(include_unverified_candidates), max_related
        )
        objects: list[Any] = []
        entries = []
        limitations: list[str] = []
        success = 0
        problems = bool(excluded)

        for target in targets:
            company: Company = target["company"]
            investment = target["investment"]
            objects.append(company)
            if investment is not None:
                objects.append(investment)
                if target["owner"]:
                    objects.append(self.repo.get(target["owner"]))
            entry: dict[str, Any] = {
                "object_id": company.object_id,
                "company_name": company.company_name,
                "identification": target["identification"],
            }
            if investment is not None:
                entry["via_investment"] = investment.object_id
            try:
                loaded = self.repo.financials(company.object_id, years, end_year, statement_type)
                company = self.repo.company(company.object_id)
                objects.append(company)
                allowed = set(loaded["ids"])
                reports = [
                    r for r in self.repo.targets(company.object_id, "HAS_FINANCIAL_REPORT")
                    if r.object_id in allowed
                ]
                reports.sort(key=lambda r: r.reporting_period or "")
                objects.extend(reports)
                self.financial_sets[company.object_id] = {
                    **loaded,
                    "identification": target["identification"],
                    "via_investment": investment.object_id if investment is not None else None,
                }
                if reports:
                    success += 1
                    status = "partial" if loaded["missing_years"] or loaded["errors"] else "ok"
                elif loaded["errors"]:
                    status = "api_error"
                else:
                    status = "unavailable"
                entry.update({
                    "status": status,
                    "reports": [
                        {
                            "object_id": r.object_id,
                            "year": r.year,
                            "reporting_period": r.reporting_period,
                            "statement_type": r.statement_type,
                            "currency": r.currency,
                            "comparative": r.comparative,
                            "values": {METRICS[k]: v for k, v in r.values.items()},
                            "display_values": {
                                METRICS[k]: dart.format_amount(v, r.currency or "")
                                for k, v in r.values.items()
                            },
                            "disclosure_reference": r.provenance.get("disclosure_reference"),
                        }
                        for r in reports
                    ],
                    "missing_years": loaded["missing_years"],
                })
                limitations.extend(loaded["warnings"])
                limitations.extend(loaded["errors"])
                if status != "ok":
                    problems = True
                if not reports:
                    excluded.append({
                        "object_id": company.object_id,
                        "name": company.company_name,
                        "status": status,
                        "reason": "; ".join(loaded["errors"] or loaded["warnings"]) or "재무정보 없음",
                    })
            except (dart.DartError, OntologyError) as exc:
                problems = True
                status = (
                    "limit_reached" if isinstance(exc, dart.DartLimitError)
                    else "api_error" if isinstance(exc, dart.DartError)
                    else "unavailable"
                )
                entry.update({"status": status, "reports": [], "error": str(exc)})
                excluded.append({
                    "object_id": company.object_id, "name": company.company_name,
                    "status": status, "reason": str(exc),
                })
                limitations.append(f"{company.company_name}: {exc}")
            entries.append(entry)

        if any(t["identification"] == "unverified_same_name" for t in targets):
            limitations.append(CANDIDATE_NOTE)
        for item in coverage.values():
            if item["not_selected"]:
                limitations.append(
                    f"{item['company']}의 출자 내역 {item['total_investments']}건 중 "
                    f"{item['selected_investments']}건을 분석 대상으로 선택했고 "
                    f"{item['not_selected']}건은 제외했습니다."
                )
        if success:
            status = "partial" if problems else "ok"
        elif any(e["status"] in {"api_error", "limit_reached"} for e in excluded):
            status = "api_error"
        else:
            status = "unavailable"
        return self._result(
            targets[0]["company"].object_id if len(targets) == 1 else [t["company"].object_id for t in targets],
            objects,
            data={"companies": entries, "excluded": excluded, "coverage": coverage},
            status=status,
            limitations=limitations,
        )

    def get_disclosures(self, object_id: str, keyword: str | None = None,
                        days: int = 365, limit: int = 10) -> dict[str, Any]:
        company = self.repo.company(object_id)
        days = _int(days, "days", 1, 365 * 3)
        limit = _int(limit, "limit", 1, 20)
        loaded = self.repo.disclosures(company.object_id, days)
        allowed = {d.object_id for d in loaded}
        disclosures = [d for d in self.repo.targets(company.object_id, "PUBLISHED") if d.object_id in allowed]
        if keyword:
            disclosures = [d for d in disclosures if dart.normalize(keyword) in dart.normalize(d.name)]
        disclosures.sort(key=lambda d: (d.filed_at or "", d.receipt or ""), reverse=True)
        shown = disclosures[:limit]
        limitations = ["공시 목록의 제목과 접수 정보만 제공하며 공시 본문은 포함하지 않습니다."]
        if len(loaded) >= 100:
            limitations.append("해당 기간의 최근 공시 100건 범위에서 조회했습니다.")
        if len(disclosures) > limit:
            limitations.append(f"조건에 맞는 공시 {len(disclosures)}건 중 {limit}건을 반환했습니다.")
        return self._result(
            company.object_id, [company, *shown],
            data=[compact(d) for d in shown],
            status="ok" if shown else "no_data",
            limitations=limitations,
        )

    def compare_financials(self, object_ids: list[str], metrics: list[str] | None = None,
                           filter_trend: str = "all") -> dict[str, Any]:
        object_ids = _list(object_ids, "object_ids", 10)
        metrics = _list(metrics or DEFAULT_METRICS, "metrics", 6)
        reverse = {v: k for k, v in METRICS.items()}
        metrics = [reverse.get(m, m) for m in metrics]
        if any(m not in PUBLIC_ACCOUNTS for m in metrics):
            raise ValueError(f"지원하는 재무 지표: {', '.join(PUBLIC_ACCOUNTS)}")
        if filter_trend not in {"all", "decreased", "increased"}:
            raise ValueError("filter_trend는 all, decreased, increased 중 하나여야 합니다.")

        companies: list[Company] = []
        for identifier in object_ids:
            obj = self.repo.objects.get(identifier)
            if obj is None and re_code(identifier):
                obj = self.repo.objects.get(f"company:{identifier}")
            if isinstance(obj, Company):
                companies.append(obj)
            elif isinstance(obj, EquityInvestment):
                linked = [
                    self.repo.company(cid) for cid, info in self.financial_sets.items()
                    if info.get("via_investment") == obj.object_id
                ]
                if not linked:
                    raise OntologyError(f"먼저 get_financial_statements로 재무정보를 조회해 주세요: {identifier}")
                companies.extend(linked)
            else:
                raise OntologyError(f"조회된 공개 기업이 아닙니다: {identifier}")
        companies = list({c.object_id: c for c in companies}.values())

        objects: list[Any] = []
        results = []
        excluded = []
        limitations: list[str] = []
        for company in companies:
            info = self.financial_sets.get(company.object_id)
            objects.append(company)
            if info is None:
                excluded.append({
                    "object_id": company.object_id, "name": company.company_name,
                    "reason": "get_financial_statements로 조회한 재무정보가 없습니다.",
                })
                continue
            allowed = set(info["ids"])
            reports = {
                r.year: r for r in self.repo.targets(company.object_id, "HAS_FINANCIAL_REPORT")
                if r.object_id in allowed
            }
            objects.extend(reports.values())
            if not reports:
                excluded.append({
                    "object_id": company.object_id, "name": company.company_name,
                    "reason": "; ".join(info["errors"] or info["warnings"]) or "재무정보 없음",
                })
                continue
            years = info["years"]
            metric_results = {}
            for metric in metrics:
                series = []
                for year in years:
                    report = reports.get(year)
                    series.append({
                        "year": year,
                        "value": report.values.get(metric) if report else None,
                        "report_id": report.object_id if report else None,
                    })

                def compatible(a: FinancialReport | None, b: FinancialReport | None) -> bool:
                    return bool(
                        a and b and a.statement_type == b.statement_type
                        and a.currency and a.currency == b.currency
                        and a.report_code == b.report_code
                        and (a.reporting_period or "")[5:] == (b.reporting_period or "")[5:]
                    )

                changes = []
                for previous, current in zip(years, years[1:]):
                    a, b = reports.get(previous), reports.get(current)
                    av = a.values.get(metric) if a else None
                    bv = b.values.get(metric) if b else None
                    valid = compatible(a, b) and av is not None and bv is not None
                    pct = _pct_change(bv, av) if valid else None
                    changes.append({
                        "from": previous,
                        "to": current,
                        "change": bv - av if valid else None,
                        "change_pct": round(pct, 2) if pct is not None else None,
                    })

                first, last = (years[0], years[-1]) if years else (None, None)
                a, b = reports.get(first), reports.get(last)
                av = a.values.get(metric) if a else None
                bv = b.values.get(metric) if b else None
                complete = len(years) >= 2 and all(c["change"] is not None for c in changes)
                overall = None
                overall_pct = None
                trend = "판단 불가"
                if complete:
                    overall = bv - av
                    pct = _pct_change(bv, av)
                    overall_pct = round(pct, 2) if pct is not None else None
                    deltas = [c["change"] for c in changes]
                    if all(d < 0 for d in deltas):
                        trend = "연속 감소"
                    elif all(d > 0 for d in deltas):
                        trend = "연속 증가"
                    elif overall < 0:
                        trend = "전체 기간 감소"
                    elif overall > 0:
                        trend = "전체 기간 증가"
                    else:
                        trend = "전체 기간 동일"
                else:
                    limitations.append(
                        f"{company.company_name}의 {METRICS[metric]}: 전체 기간의 비교 가능한 데이터가 부족합니다."
                    )
                metric_results[metric] = {
                    "label": METRICS[metric],
                    "series": series,
                    "yearly_changes": changes,
                    "overall_change": overall,
                    "overall_change_pct": overall_pct,
                    "trend": trend,
                }

            ratios = []
            for year in sorted(reports):
                report = reports[year]
                margin = _safe_div(report.values.get("operating_income"), report.values.get("revenue"))
                debt = _safe_div(report.values.get("total_liabilities"), report.values.get("total_equity"))
                ratios.append({
                    "year": year,
                    "operating_margin_pct": round(margin * 100, 2) if margin is not None and report.currency else None,
                    "debt_ratio_pct": round(debt * 100, 2) if debt is not None and report.currency else None,
                })
            primary = metric_results[metrics[0]]
            matched = True
            if filter_trend == "decreased":
                matched = primary["overall_change"] is not None and primary["overall_change"] < 0
            elif filter_trend == "increased":
                matched = primary["overall_change"] is not None and primary["overall_change"] > 0
            results.append({
                "object_id": company.object_id,
                "company_name": company.company_name,
                "identification": info.get("identification", "direct"),
                "via_investment": info.get("via_investment"),
                "years": years,
                "statement_types": sorted({r.statement_type for r in reports.values() if r.statement_type}),
                "currencies": sorted({r.currency for r in reports.values() if r.currency}),
                "metrics": metric_results,
                "ratios": ratios,
                "matches_filter": matched,
            })

        divisions = {d for r in results for d in r["statement_types"]}
        currencies = {c for r in results for c in r["currencies"]}
        periods = {tuple(r["years"]) for r in results}
        if len(divisions) > 1:
            limitations.append("기업 간 연결재무제표와 별도재무제표가 섞여 있어 금액의 직접 비교에 주의가 필요합니다.")
        if len(currencies) > 1:
            limitations.append("통화가 다른 재무정보는 환산하지 않았으므로 금액을 직접 비교할 수 없습니다.")
        if len(periods) > 1:
            limitations.append("기업별 비교 대상 사업연도가 서로 다릅니다.")
        if any(r["identification"] == "unverified_same_name" for r in results):
            limitations.append(CANDIDATE_NOTE)
        limitations.append("변화율은 (현재 값 - 이전 값) / |이전 값|로 계산하며, 이전 값이 0이면 계산하지 않습니다.")

        cross = []
        if len(results) > 1 and len(divisions) == 1 and len(currencies) == 1:
            common_years = sorted(set.intersection(*(set(r["years"]) for r in results))) if results else []
            if common_years:
                latest = common_years[-1]
                for metric in metrics:
                    values = []
                    for r in results:
                        point = next((p for p in r["metrics"][metric]["series"] if p["year"] == latest), None)
                        if point and point["value"] is not None:
                            values.append((point["value"], r))
                    values.sort(key=lambda x: x[0], reverse=True)
                    if len(values) >= 2:
                        cross.append({
                            "year": latest,
                            "metric": METRICS[metric],
                            "currency": next(iter(currencies)),
                            "highest": values[0][1]["company_name"],
                            "lowest": values[-1][1]["company_name"],
                            "difference": values[0][0] - values[-1][0],
                        })

        status = "ok" if results and not excluded else "partial" if results else "unavailable"
        if results and any(
            m["trend"] == "판단 불가" for r in results for m in r["metrics"].values()
        ):
            status = "partial"
        return self._result(
            [c.object_id for c in companies],
            objects,
            data={
                "companies": results,
                "filter": {"trend": filter_trend, "metric": METRICS[metrics[0]]},
                "matched_companies": [r["company_name"] for r in results if r["matches_filter"]],
                "cross_company": cross,
                "excluded": excluded,
            },
            status=status,
            limitations=limitations,
        )


def re_code(value: Any) -> bool:
    return isinstance(value, str) and len(value) == 8 and value.isdigit()


def _schema(name: str, description: str, properties: dict[str, Any], required: list[str]) -> dict[str, Any]:
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {
                "type": "object",
                "properties": properties,
                "required": required,
                "additionalProperties": False,
            },
        },
    }


_ID = {"type": "string", "description": "이전 도구 결과에서 받은 Ontology 객체 ID. 예: company:00126380"}
_IDS = {
    "type": "array",
    "items": {"type": "string"},
    "description": "이전 도구 결과의 Company 또는 EquityInvestment 객체 ID 목록",
    "maxItems": 10,
}

TOOL_SCHEMAS = [
    _schema(
        "search_company",
        "OpenDART 기업 목록에서 기업명, 종목코드 또는 DART 고유번호로 기업을 검색하고 Company 객체를 반환합니다.",
        {
            "query": {"type": "string", "description": "기업명, 종목코드 또는 DART 고유번호"},
            "limit": {"type": "integer", "minimum": 1, "maximum": 10, "description": "기본값 5"},
        },
        ["query"],
    ),
    _schema(
        "get_company_profile",
        "Company 객체의 공개 기본정보를 조회합니다.",
        {"object_id": _ID},
        ["object_id"],
    ),
    _schema(
        "get_company_relationships",
        "Company에서 HAS_EQUITY_INVESTMENT 및 HAS_SHAREHOLDER 관계를 탐색합니다. "
        "출자 사실, 확인된 대상 기업, 미확인 동일 명칭 후보를 구분하여 반환합니다.",
        {
            "object_id": _ID,
            "relation": {"type": "string", "enum": ["investments", "shareholders", "both"]},
            "limit": {"type": "integer", "minimum": 1, "maximum": 20, "description": "기본값 10"},
            "sort": {"type": "string", "enum": ["book_value", "ownership"], "description": "기본값 book_value(장부금액)"},
            "year": {"type": "integer", "description": "특정 사업연도의 사업보고서를 조회할 때만 지정"},
            "candidates_only": {"type": "boolean", "description": "true이면 대상 기업 또는 동일 명칭 후보가 있는 출자만 반환"},
        },
        ["object_id"],
    ),
    _schema(
        "get_financial_statements",
        "Company의 HAS_FINANCIAL_REPORT 관계를 통해 연간 재무정보를 조회합니다. "
        "follow_investments=true이면 Company의 출자 관계를 따라 관련 기업을 조회합니다. "
        "EquityInvestment ID를 직접 전달해도 됩니다.",
        {
            "object_ids": _IDS,
            "years": {"type": "integer", "minimum": 1, "maximum": 5, "description": "최근 공시 사업연도 수. 기본값 3"},
            "end_year": {"type": "integer", "description": "특정 종료 사업연도가 필요할 때만 지정"},
            "statement_type": {
                "type": "string", "enum": ["auto", "CFS", "OFS"],
                "description": "auto는 연결재무제표 우선, 없으면 별도재무제표",
            },
            "follow_investments": {"type": "boolean", "description": "입력한 Company의 출자 관계를 따라갈지 여부"},
            "include_unverified_candidates": {
                "type": "boolean",
                "description": "true이면 단일 동일 명칭 후보의 재무정보를 미확인 참고 자료로 조회",
            },
            "max_related": {"type": "integer", "minimum": 1, "maximum": 10, "description": "출자 관계에서 조회할 최대 기업 수. 기본값 8"},
        },
        ["object_ids"],
    ),
    _schema(
        "get_disclosures",
        "Company의 PUBLISHED 관계를 통해 공시 목록을 조회합니다.",
        {
            "object_id": _ID,
            "keyword": {"type": "string", "description": "공시 제목 검색어"},
            "days": {"type": "integer", "minimum": 1, "maximum": 1095, "description": "기본값 365"},
            "limit": {"type": "integer", "minimum": 1, "maximum": 20, "description": "기본값 10"},
        },
        ["object_id"],
    ),
    _schema(
        "compare_financials",
        "이미 조회된 FinancialReport 객체를 Python으로 비교합니다. "
        "먼저 get_financial_statements를 호출해야 합니다. 연도별 변화, 변화율, 영업이익률, 부채비율을 계산합니다.",
        {
            "object_ids": _IDS,
            "metrics": {
                "type": "array",
                "items": {"type": "string", "enum": list(PUBLIC_ACCOUNTS)},
                "description": "기본값 revenue, operating_income, net_income. 첫 번째 지표가 filter_trend 기준",
            },
            "filter_trend": {
                "type": "string", "enum": ["all", "decreased", "increased"],
                "description": "첫 번째 지표의 전체 기간 변화로 해당 기업을 표시",
            },
        },
        ["object_ids"],
    ),
]

TOOL_NAMES = {schema["function"]["name"] for schema in TOOL_SCHEMAS}
