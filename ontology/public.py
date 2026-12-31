"""Read-only public company ontology. This module does not access the review database."""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any

from ontology import explorer as dart
from ontology.mappings import company_object_id
from ontology.models import (
    Classification,
    Company,
    Disclosure,
    EquityInvestment,
    FinancialAccount,
    FinancialReport,
    Relationship,
    Shareholder,
)
from ontology.policies import AccessDenied, OntologyError

PUBLIC_ACCOUNTS = {
    "revenue": ("매출액", "수익(매출액)", "영업수익"),
    "operating_income": ("영업이익", "영업이익(손실)", "영업손실"),
    "net_income": ("당기순이익(손실)", "당기순이익", "분기순이익(손실)", "반기순이익(손실)"),
    "total_assets": ("자산총계",),
    "total_liabilities": ("부채총계",),
    "total_equity": ("자본총계",),
}

PUBLIC_LINKS = {
    "HAS_SHAREHOLDER": ("Company", "Shareholder"),
    "HAS_EQUITY_INVESTMENT": ("Company", "EquityInvestment"),
    "INVESTMENT_TARGET": ("EquityInvestment", "Company"),
    "INVESTS_IN": ("Company", "Company"),
    "HAS_FINANCIAL_REPORT": ("Company", "FinancialReport"),
    "PUBLISHED": ("Company", "Disclosure"),
    "HAS_INDUSTRY": ("Company", "Classification"),
    "LISTED_IN": ("Company", "Classification"),
    "HAS_ACCOUNT": ("FinancialReport", "FinancialAccount"),
}


def _digest(*parts: Any) -> str:
    return hashlib.sha256(json.dumps(parts, ensure_ascii=False).encode("utf-8")).hexdigest()[:10]


def provenance(endpoint: str, period: str | None = None, receipt: str | None = None,
               retrieved_at: str | None = None) -> dict[str, Any]:
    return {
        "source": f"OpenDART {endpoint}",
        "reporting_period": period or None,
        "disclosure_reference": receipt or None,
        "url": dart.dart_url(receipt),
        "retrieved_at": retrieved_at or dart.now().strftime("%Y-%m-%d %H:%M:%S"),
    }


def _period(value: Any) -> str:
    return str(value or "").replace("-", ".")[:7]


def _clean_rows(rows: list[dict[str, Any]], field: str) -> list[dict[str, Any]]:
    return [r for r in rows if (r.get(field) or "").strip() not in {"", "-", "계", "합계"}]


class PublicOntologyRepository:
    """Public objects and relationships held only for the current exploration or agent run."""

    def __init__(self, companies: list[dict[str, str]] | None = None) -> None:
        self.objects: dict[str, Any] = {}
        self.relationships: dict[tuple[Any, ...], Relationship] = {}
        self._companies = companies
        self._directory: dict[str, dict[str, str]] = {}
        self._names: dict[str, list[dict[str, str]]] = {}
        self._loaded: dict[tuple[Any, ...], Any] = {}
        if companies is not None:
            self._index()

    # Storage and traversal

    def add(self, obj: Any) -> Any:
        allowed = (Company, FinancialReport, Shareholder, Disclosure, EquityInvestment,
                   Classification, FinancialAccount)
        if not isinstance(obj, allowed) or getattr(obj, "data_scope", None) != "public" or obj.case_id:
            raise AccessDenied("공개 기업정보 영역에서는 공개 객체만 사용할 수 있습니다.")
        existing = self.objects.get(obj.object_id)
        if existing is not None:
            if existing.object_type != obj.object_type:
                raise OntologyError("서로 다른 객체가 같은 식별자를 사용합니다.")
            if isinstance(existing, Company) and existing.profile and not obj.profile:
                return existing
            if isinstance(existing, FinancialReport) and not existing.comparative and obj.comparative:
                return existing
        self.objects[obj.object_id] = obj
        return obj

    def get(self, object_id: str) -> Any:
        obj = self.objects.get(object_id)
        if obj is None:
            raise OntologyError(f"조회된 공개 객체가 없습니다: {object_id}")
        return obj

    def link(self, kind: str, source: Any, target: Any, p: dict[str, Any] | None = None,
             ownership_ratio: float | None = None) -> Relationship:
        if PUBLIC_LINKS.get(kind) != (source.object_type, target.object_type):
            raise OntologyError(f"허용되지 않은 공개 관계입니다: {kind}")
        if kind in {"INVESTMENT_TARGET", "INVESTS_IN"}:
            if kind == "INVESTMENT_TARGET":
                confirmed = source.target_corp_code == target.company_id
            else:
                confirmed = any(
                    self.objects[r.target_id].target_corp_code == target.company_id
                    for r in self.related(source.object_id, "HAS_EQUITY_INVESTMENT")
                )
            if not confirmed:
                raise OntologyError("출자 대상 기업의 식별이 확인되지 않았습니다.")
        if source.object_id not in self.objects:
            self.add(source)
        if target.object_id not in self.objects:
            self.add(target)
        p = p or {}
        rel = Relationship(
            kind, source.object_type, source.object_id, target.object_type, target.object_id,
            source=p.get("source"),
            reporting_period=p.get("reporting_period"),
            ownership_ratio=ownership_ratio,
            disclosure_reference=p.get("disclosure_reference"),
            retrieved_at=p.get("retrieved_at"),
        )
        self.relationships[(kind, source.object_id, target.object_id, rel.reporting_period)] = rel
        return rel

    def related(self, object_id: str, kind: str | None = None, incoming: bool = False) -> list[Relationship]:
        return [
            rel for rel in self.relationships.values()
            if (not kind or rel.link_type == kind)
            and (rel.target_id if incoming else rel.source_id) == object_id
        ]

    def targets(self, object_id: str, kind: str) -> list[Any]:
        ids = dict.fromkeys(rel.target_id for rel in self.related(object_id, kind))
        return [self.objects[i] for i in ids]

    # Directory and identity

    def _index(self) -> None:
        self._directory = {c["corp_code"]: c for c in self._companies or []}
        self._names = {}
        for c in self._companies or []:
            self._names.setdefault(dart.normalize(c.get("corp_name")), []).append(c)

    def directory(self) -> list[dict[str, str]]:
        if self._companies is None:
            self._companies = dart.load_companies()
            self._index()
        return self._companies

    def _directory_company(self, row: dict[str, Any], retrieved_at: str | None = None) -> Company:
        code = str(row.get("corp_code") or "")
        if not re.fullmatch(r"\d{8}", code):
            raise OntologyError("공개 기업은 8자리 DART 고유번호로 식별해야 합니다.")
        return Company(
            object_type="Company",
            object_id=company_object_id(code, row.get("corp_name")),
            company_id=code,
            company_name=row.get("corp_name") or "",
            stock_code=(row.get("stock_code") or "").strip() or None,
            data_scope="public",
            provenance=provenance("corpCode.xml", retrieved_at=retrieved_at),
        )

    def search(self, query: str, limit: int = 10) -> list[Company]:
        rows = dart.search_companies(self.directory(), query, limit=limit)
        result = []
        for row in rows:
            object_id = f"company:{row['corp_code']}"
            if object_id not in self.objects:
                self.add(self._directory_company(row))
            result.append(self.objects[object_id])
        return result

    def company(self, identifier: str) -> Company:
        """Resolve only companies already returned by a public search or ontology traversal."""
        object_id = identifier if str(identifier).startswith("company:") else f"company:{identifier}"
        obj = self.objects.get(object_id)
        if not isinstance(obj, Company):
            raise OntologyError(f"먼저 search_company로 기업을 식별해 주세요: {identifier}")
        return obj

    def _candidates(self, name: str, company: Company) -> list[dict[str, Any]]:
        return [
            {
                "object_id": f"company:{c['corp_code']}",
                "corp_code": c["corp_code"],
                "company_name": c.get("corp_name") or "",
                "stock_code": c.get("stock_code") or None,
                "identification": "unverified_same_name",
            }
            for c in self._names.get(dart.normalize(name), [])
            if c.get("corp_code") != company.company_id
        ]

    def register_candidate(self, investment: EquityInvestment, object_id: str) -> Company:
        """Make a same-name candidate queryable without creating a confirmed relationship."""
        candidate = next((c for c in investment.candidates if c["object_id"] == object_id), None)
        if candidate is None:
            raise OntologyError("해당 출자 내역의 미확인 후보가 아닙니다.")
        if object_id not in self.objects:
            self.add(self._directory_company(self._directory[candidate["corp_code"]]))
        return self.objects[object_id]

    # Mapping

    def map_company(self, raw: dict[str, Any], retrieved_at: str | None = None) -> Company:
        company = self._directory_company(raw, retrieved_at)
        company.industry = raw.get("induty_code") or None
        company.profile = {
            k: raw[k] for k in (
                "corp_name_eng", "stock_name", "ceo_nm", "corp_cls", "est_dt", "acc_mt", "adres", "hm_url"
            ) if raw.get(k) not in (None, "")
        }
        market = dart.MARKETS.get(raw.get("corp_cls") or "")
        company.profile["market"] = market
        company.provenance = provenance("company.json", retrieved_at=retrieved_at)
        self.add(company)
        if company.industry:
            industry = Classification(
                object_type="Classification", object_id=f"industry:{company.industry}",
                name=f"업종 코드 {company.industry}", category="industry", code=company.industry,
                provenance=dict(company.provenance),
            )
            self.link("HAS_INDUSTRY", company, industry, company.provenance)
        if market:
            classification = Classification(
                object_type="Classification", object_id=f"market:{raw['corp_cls']}",
                name=market, category="market", code=raw["corp_cls"],
                provenance=dict(company.provenance),
            )
            self.link("LISTED_IN", company, classification, company.provenance)
        return company

    def map_financial(self, company: Company, financial: dict[str, Any],
                      retrieved_at: str | None = None, include_accounts: bool = False) -> FinancialReport:
        period = financial["period"]
        division = financial["division"]
        p = provenance("fnlttSinglAcnt.json", period, financial.get("financial_receipt"), retrieved_at)
        p.update({
            "title": financial.get("title"),
            "filed_at": financial.get("filed"),
            "statement_type": division,
        })
        accounts = [dict(a) for a in financial.get("accounts") or []]
        values: dict[str, Any] = {}
        for metric, names in PUBLIC_ACCOUNTS.items():
            for name in names:
                account = next(
                    (a for a in accounts if a.get("name") == name and a.get("amount") is not None), None
                )
                if account is not None:
                    values[metric] = dart.number(account["amount"])
                    break
        currencies = {a.get("currency") for a in accounts if a.get("currency")}
        report = FinancialReport(
            object_type="FinancialReport",
            object_id=f"public-report:{company.company_id}:{period}:{financial['code']}:{division}",
            year=financial.get("year"),
            values=values,
            missing_fields=[m for m in PUBLIC_ACCOUNTS if m not in values],
            available=bool(accounts),
            source="OpenDART fnlttSinglAcnt.json",
            data_scope="public",
            reporting_period=period,
            report_code=financial["code"],
            statement_type=division,
            currency=next(iter(currencies)) if len(currencies) == 1 else None,
            accounts=accounts,
            comparative=bool(financial.get("comparative")),
            provenance=p,
        )
        report = self.add(report)
        self.link("HAS_FINANCIAL_REPORT", company, report, report.provenance)
        if include_accounts:
            for account in report.accounts:
                item = FinancialAccount(
                    object_type="FinancialAccount",
                    object_id=f"public-account:{report.object_id}:{_digest(account.get('statement'), account.get('name'))}",
                    name=account.get("name") or "",
                    reporting_period=period,
                    provenance=dict(report.provenance),
                    account=dict(account),
                )
                self.link("HAS_ACCOUNT", report, item, report.provenance)
        return report

    def map_disclosures(self, company: Company, rows: list[dict[str, Any]],
                        retrieved_at: str | None = None) -> list[Disclosure]:
        result = {}
        for row in rows:
            receipt = row.get("rcept_no")
            if not receipt or (row.get("corp_code") and row["corp_code"] != company.company_id):
                continue
            p = provenance("list.json", None, receipt, retrieved_at)
            disclosure = Disclosure(
                object_type="Disclosure",
                object_id=f"disclosure:{company.company_id}:{receipt}",
                name=(row.get("report_nm") or "").strip(),
                receipt=receipt,
                filed_at=row.get("rcept_dt"),
                filer=row.get("flr_nm"),
                provenance=p,
            )
            self.link("PUBLISHED", company, disclosure, p)
            result[disclosure.object_id] = disclosure
        return list(result.values())

    def map_shareholders(self, company: Company, rows: list[dict[str, Any]], period: str | None = None,
                         receipt: str | None = None, retrieved_at: str | None = None) -> list[Shareholder]:
        result = {}
        for row in _clean_rows(rows, "nm"):
            if row.get("corp_code") and row["corp_code"] != company.company_id:
                continue
            name = row["nm"].strip()
            as_of = row.get("stlm_dt") or period
            p = provenance("hyslrSttus.json", as_of, row.get("rcept_no") or receipt, retrieved_at)
            holder = Shareholder(
                object_type="Shareholder",
                object_id=f"shareholder:{company.company_id}:{as_of or 'unknown'}:{_digest(name, row.get('stock_knd'), row.get('relate'))}",
                name=name,
                reporting_period=as_of,
                provenance=p,
                relation=row.get("relate"),
                stock_kind=row.get("stock_knd"),
                ownership_ratio=dart.number(row.get("trmend_posesn_stock_qota_rt")),
                shares=dart.number(row.get("trmend_posesn_stock_co")),
                candidates=self._candidates(name, company),
            )
            self.link("HAS_SHAREHOLDER", company, holder, p, holder.ownership_ratio)
            result[holder.object_id] = holder
        return list(result.values())

    def map_investments(self, company: Company, rows: list[dict[str, Any]], period: str | None = None,
                        receipt: str | None = None, retrieved_at: str | None = None) -> list[EquityInvestment]:
        result = {}
        for row in _clean_rows(rows, "inv_prm"):
            if row.get("corp_code") and row["corp_code"] != company.company_id:
                continue
            name = row["inv_prm"].strip()
            as_of = row.get("stlm_dt") or period
            p = provenance("otrCprInvstmntSttus.json", as_of, row.get("rcept_no") or receipt, retrieved_at)
            investment = EquityInvestment(
                object_type="EquityInvestment",
                object_id=f"investment:{company.company_id}:{as_of or 'unknown'}:{_digest(name, row.get('frst_acqs_de'), row.get('invstmnt_purps'))}",
                name=name,
                investee_name=name,
                reporting_period=as_of,
                provenance=p,
                purpose=row.get("invstmnt_purps"),
                ownership_ratio=dart.number(row.get("trmend_blce_qota_rt")),
                book_value=dart.number(row.get("trmend_blce_acntbk_amount")),
                first_acquired=row.get("frst_acqs_de"),
                candidates=self._candidates(name, company),
            )
            # The standard DART investment response has no investee code.
            # Names alone never establish a company-to-company relationship.
            target_code = str(row.get("inv_corp_code") or "").strip()
            target = None
            if target_code in self._directory and target_code != company.company_id:
                investment.target_corp_code = target_code
                target = self.objects.get(f"company:{target_code}") or self._directory_company(
                    self._directory[target_code], retrieved_at
                )
            self.add(investment)
            self.link("HAS_EQUITY_INVESTMENT", company, investment, p, investment.ownership_ratio)
            if target is not None:
                self.link("INVESTMENT_TARGET", investment, target, p, investment.ownership_ratio)
                self.link("INVESTS_IN", company, target, p, investment.ownership_ratio)
            result[investment.object_id] = investment
        return list(result.values())

    def load_snapshot(self, data: dict[str, Any]) -> Company:
        """Map an already retrieved Company Explorer snapshot without additional API calls."""
        retrieved = data.get("fetched_at")
        company = self.map_company(data["company"], retrieved)
        financial = data.get("financial")
        if financial:
            self.map_financial(company, financial, retrieved, include_accounts=True)
        self.map_disclosures(company, data.get("disclosures") or [], retrieved)
        base = financial or next(iter(data.get("reports") or []), None) or {}
        self.map_shareholders(
            company, data.get("shareholders") or [], base.get("period"), base.get("receipt"), retrieved
        )
        annual = next(
            (r for r in data.get("reports") or [] if r.get("period") == data.get("investment_period")),
            base,
        )
        self.map_investments(
            company, data.get("investments") or [], data.get("investment_period"),
            annual.get("receipt"), retrieved,
        )
        return company

    # Lazy public retrieval

    def profile(self, identifier: str) -> Company:
        company = self.company(identifier)
        if company.profile:
            return company
        raw = dart._get("company.json", corp_code=company.company_id)
        if raw.get("status") == "013" or not raw.get("corp_code"):
            raise OntologyError("OpenDART에서 기업 기본정보를 찾을 수 없습니다.")
        if raw["corp_code"] != company.company_id:
            raise dart.DartError("OpenDART가 요청한 기업과 다른 기업 정보를 반환했습니다.")
        return self.map_company(raw)

    def periodic(self, company: Company) -> list[dict[str, Any]]:
        key = ("periodic", company.object_id)
        if key not in self._loaded:
            company = self.profile(company.object_id)
            try:
                month = int(company.profile.get("acc_mt") or 12)
            except (TypeError, ValueError):
                month = 12
            if not 1 <= month <= 12:
                month = 12
            rows = dart._disclosures(company.company_id, 365 * 4, pblntf_ty="A")
            rows = [r for r in rows if not r.get("corp_code") or r["corp_code"] == company.company_id]
            self.map_disclosures(company, rows)
            self._loaded[key] = dart.periodic_reports(rows, month)
        return self._loaded[key]

    def disclosures(self, identifier: str, days: int = 365) -> list[Disclosure]:
        company = self.company(identifier)
        key = ("disclosures", company.object_id, days)
        if key not in self._loaded:
            rows = dart._disclosures(company.company_id, days)
            self._loaded[key] = [d.object_id for d in self.map_disclosures(company, rows)]
        return [self.objects[i] for i in self._loaded[key]]

    def ownership(self, identifier: str, kind: str, year: int | None = None) -> dict[str, Any]:
        company = self.company(identifier)
        key = ("ownership", company.object_id, kind, year)
        if key in self._loaded:
            return self._loaded[key]
        self.directory()
        reports = self.periodic(company)
        if year is not None:
            reports = [r for r in reports if r["code"] == "11011" and year in r["years"][:1]]
            # Non-December fiscal years may use an adjacent business year.
            if not reports:
                reports = [
                    r for r in self.periodic(company)
                    if r["code"] == "11011" and r["period"].startswith(str(year))
                ]
        elif kind == "investments":
            annual = [r for r in reports if r["code"] == "11011"]
            reports = annual[:1] + [r for r in reports[:2] if r not in annual[:1]]
        else:
            annual = [r for r in reports if r["code"] == "11011"]
            reports = list({r["period"]: r for r in reports[:1] + annual[:1]}.values())

        endpoint = "otrCprInvstmntSttus.json" if kind == "investments" else "hyslrSttus.json"
        field = "inv_prm" if kind == "investments" else "nm"
        result: dict[str, Any] = {"ids": [], "period": None}
        for report in reports:
            for business_year in report["years"]:
                data = dart._get(
                    endpoint, corp_code=company.company_id,
                    bsns_year=str(business_year), reprt_code=report["code"],
                )
                rows = [
                    r for r in _clean_rows(data.get("list") or [], field)
                    if (not r.get("stlm_dt") or _period(r["stlm_dt"]) == report["period"])
                    and (not r.get("corp_code") or r["corp_code"] == company.company_id)
                ]
                if rows:
                    mapper = self.map_investments if kind == "investments" else self.map_shareholders
                    mapped = mapper(company, rows, report["period"], report.get("receipt"))
                    result = {"ids": [o.object_id for o in mapped], "period": report["period"]}
                    break
            if result["ids"]:
                break
        self._loaded[key] = result
        return result

    def financials(self, identifier: str, years: int = 3, end_year: int | None = None,
                   statement_type: str = "auto") -> dict[str, Any]:
        company = self.profile(identifier)
        key = ("financials", company.object_id, years, end_year, statement_type)
        if key in self._loaded:
            return self._loaded[key]

        reports = [r for r in self.periodic(company) if r["code"] == "11011"]
        if end_year is not None:
            reports = [r for r in reports if int(r["period"][:4]) <= end_year]

        warnings: list[str] = []
        errors: list[str] = []
        selected: dict[int, list[str]] = {}
        chosen_division = None if statement_type == "auto" else statement_type
        latest_year: int | None = end_year
        if latest_year is None and reports:
            latest_year = int(reports[0]["period"][:4])

        def fetch(report: dict[str, Any]) -> tuple[int | None, list[dict[str, Any]]]:
            for business_year in report["years"]:
                data = dart._get(
                    "fnlttSinglAcnt.json", corp_code=company.company_id,
                    bsns_year=str(business_year), reprt_code="11011",
                )
                rows = [
                    r for r in data.get("list") or []
                    if not r.get("corp_code") or r["corp_code"] == company.company_id
                ]
                if not rows:
                    continue
                dates = [str(r.get("thstrm_dt") or "") for r in rows]
                if any(report["period"] in d for d in dates) or any(
                    r.get("rcept_no") == report.get("receipt") for r in rows
                ):
                    return business_year, rows
                if len(report["years"]) == 1 and not any(re.search(r"\d{4}\.\d{2}", d) for d in dates):
                    return business_year, rows
            return None, []

        # Start with the latest disclosed annual report. Its comparative columns
        # provide the preceding two years from the same disclosure.
        for report in reports:
            report_year = int(report["period"][:4])
            if latest_year is not None and report_year <= latest_year - years:
                break
            if report_year in selected:
                continue
            try:
                business_year, rows = fetch(report)
            except dart.DartLimitError as exc:
                errors.append(str(exc))
                break
            except dart.DartError as exc:
                errors.append(str(exc))
                continue
            if not rows:
                continue
            if latest_year is None:
                latest_year = report_year
            elif latest_year != report_year and not selected:
                warnings.append(
                    f"{latest_year}년 재무정보가 없어 {report_year}년 사업보고서의 자료를 조회했습니다."
                )
            if chosen_division is None:
                available = {r.get("fs_div") for r in rows}
                chosen_division = "CFS" if "CFS" in available else ("OFS" if "OFS" in available else None)
            division_rows = [r for r in rows if r.get("fs_div") == chosen_division]
            if not division_rows:
                warnings.append(
                    f"{company.company_name} {report['period']}: 요청한 재무제표 구분({chosen_division})이 없습니다."
                )
                continue

            for offset, prefix in enumerate(("thstrm", "frmtrm", "bfefrmtrm")):
                year = report_year - offset
                if year in selected or year > latest_year or year <= latest_year - years:
                    continue
                month = int(report["period"][5:7])
                period = f"{year:04d}.{month:02d}"
                accounts = []
                seen = set()
                for row in division_rows:
                    account_key = (row.get("sj_div"), row.get("account_nm"))
                    if account_key in seen:
                        continue
                    seen.add(account_key)
                    amount = dart.number(row.get(f"{prefix}_amount"))
                    date_text = str(row.get(f"{prefix}_dt") or "")
                    if offset:
                        # Comparative values require an explicit, matching period.
                        if period not in date_text:
                            continue
                    if amount is None:
                        continue
                    accounts.append({
                        "name": row.get("account_nm") or "",
                        "statement": row.get("sj_nm") or "",
                        "amount": amount,
                        "quarter_amount": None,
                        "previous": None,
                        "period": date_text or period,
                        "previous_period": "",
                        "basis": "비교표시" if offset else "당기",
                        "currency": row.get("currency") or "",
                    })
                if not accounts:
                    continue
                mapped = self.map_financial(company, {
                    **report,
                    "period": period,
                    "year": year,
                    "division": chosen_division,
                    "financial_receipt": division_rows[0].get("rcept_no") or report.get("receipt"),
                    "accounts": accounts,
                    "comparative": bool(offset),
                })
                selected[year] = [mapped.object_id]
            if latest_year is not None and all(
                y in selected for y in range(latest_year - years + 1, latest_year + 1)
            ):
                break

        expected = (
            list(range(latest_year - years + 1, latest_year + 1))
            if latest_year is not None else []
        )
        missing = [y for y in expected if y not in selected]
        if not reports:
            warnings.append("조회 가능한 사업보고서가 없습니다. 비상장기업 등은 OpenDART 재무정보가 제공되지 않을 수 있습니다.")
        elif not selected and not errors:
            warnings.append("OpenDART에서 해당 연도의 재무정보를 제공하지 않습니다. 비상장기업 등은 재무정보 조회가 제한될 수 있습니다.")
        if missing and selected:
            warnings.append(f"{company.company_name}: 재무정보가 없는 사업연도 {', '.join(map(str, missing))}")
        if any(self.objects[i].comparative for ids in selected.values() for i in ids):
            warnings.append("이전 사업연도 일부 수치는 최근 사업보고서의 비교표시 금액입니다. 정정 또는 재작성된 수치가 반영될 수 있습니다.")

        result = {
            "ids": [i for y in sorted(selected) for i in selected[y]],
            "years": expected,
            "missing_years": missing,
            "warnings": warnings,
            "errors": errors,
        }
        self._loaded[key] = result
        return result


def object_label(obj: Any) -> str:
    if isinstance(obj, Company):
        return obj.company_name
    if isinstance(obj, FinancialReport):
        division = "연결" if obj.statement_type == "CFS" else "별도"
        return f"{obj.reporting_period} {dart.REPORTS.get(obj.report_code or '', '재무보고서')} ({division})"
    if isinstance(obj, Shareholder) and obj.stock_kind:
        return f"{obj.name} ({obj.stock_kind})"
    return getattr(obj, "name", "") or obj.object_id


def render_ontology(repository: PublicOntologyRepository, root_id: str | None = None,
                    object_ids: set[str] | None = None) -> dict[str, Any]:
    """Project ontology objects and edges into labels for the existing Graphviz view."""
    nodes: dict[str, dict[str, Any]] = {}

    def ratio(value: Any) -> str | None:
        return f"{value}%" if value is not None else None

    for object_id, obj in repository.objects.items():
        if object_ids is not None and object_id not in object_ids:
            continue
        p = getattr(obj, "provenance", {}) or {}
        label = object_label(obj)
        if isinstance(obj, Company):
            c = obj.profile
            kind = "기업"
            details = {
                "영문명": c.get("corp_name_eng"),
                "종목코드": obj.stock_code,
                "DART 고유번호": obj.company_id,
                "대표자": c.get("ceo_nm"),
                "설립일": dart.format_date(c.get("est_dt")),
                "결산월": f"{c['acc_mt']}월" if c.get("acc_mt") else None,
                "주소": c.get("adres"),
                "홈페이지": c.get("hm_url"),
            }
        elif isinstance(obj, Classification):
            kind = "업종" if obj.category == "industry" else "시장"
            details = {"DART 업종 코드": obj.code} if kind == "업종" else {"법인구분": obj.name}
        elif isinstance(obj, FinancialReport):
            kind = "재무제표"
            label = f"{obj.reporting_period} {dart.REPORTS.get(obj.report_code or '', '재무보고서')}"
            details = {
                "기준 기간": obj.reporting_period,
                "구분": "연결재무제표" if obj.statement_type == "CFS" else "별도재무제표",
                "보고서": p.get("title"),
                "접수일": dart.format_date(p.get("filed_at")),
                "접수번호": p.get("disclosure_reference"),
            }
        elif isinstance(obj, FinancialAccount):
            kind = "재무항목"
            a = obj.account
            currency = a.get("currency") or ""
            details = {
                "재무제표": a.get("statement"),
                "당기": dart.format_amount(a.get("amount"), currency),
                "당기 원문 금액": f"{a['amount']:,} {currency}" if a.get("amount") is not None else "정보 없음",
                "당기 기준": a.get("basis"),
                "당기 기간": a.get("period"),
                "해당 분기 3개월": dart.format_amount(a["quarter_amount"], currency) if a.get("quarter_amount") is not None else None,
                "전기": dart.format_amount(a.get("previous"), currency),
                "전기 기간": a.get("previous_period"),
            }
        elif isinstance(obj, Disclosure):
            kind = "공시"
            details = {
                "접수일": dart.format_date(obj.filed_at),
                "제출인": obj.filer,
                "접수번호": obj.receipt,
            }
        elif isinstance(obj, Shareholder):
            kind = "주주"
            details = {
                "주주명": obj.name,
                "관계": obj.relation,
                "주식 종류": obj.stock_kind,
                "기말 지분율": ratio(obj.ownership_ratio),
                "기말 주식 수": f"{obj.shares:,}" if obj.shares is not None else None,
                "기준일": obj.reporting_period,
            }
        elif isinstance(obj, EquityInvestment):
            kind = "투자대상"
            details = {
                "법인명": obj.investee_name,
                "출자 목적": obj.purpose,
                "기말 지분율": ratio(obj.ownership_ratio),
                "최초 취득일": obj.first_acquired,
                "기준일": obj.reporting_period,
            }
        else:
            continue
        details["온톨로지 객체"] = obj.object_type
        nodes[object_id] = {
            "id": object_id,
            "type": kind,
            "label": label,
            "details": {k: v for k, v in details.items() if v not in (None, "", "-")},
            "url": p.get("url"),
        }

    labels = {
        "HAS_INDUSTRY": "속한 업종",
        "LISTED_IN": "시장 구분",
        "HAS_FINANCIAL_REPORT": "재무제표",
        "HAS_ACCOUNT": "포함",
        "PUBLISHED": "관련 공시",
        "HAS_SHAREHOLDER": "주주",
        "HAS_EQUITY_INVESTMENT": "출자",
        "INVESTMENT_TARGET": "출자 대상",
        "INVESTS_IN": "출자",
    }
    edges = []
    for rel in repository.relationships.values():
        if rel.source_id not in nodes or rel.target_id not in nodes:
            continue
        label = labels.get(rel.link_type, rel.link_type)
        source, target = rel.source_id, rel.target_id
        if rel.link_type == "HAS_SHAREHOLDER":
            # Preserve the existing visual direction from shareholder to company.
            source, target = target, source
            if rel.ownership_ratio is not None:
                label = f"지분 {rel.ownership_ratio}%"
        elif rel.link_type in {"HAS_EQUITY_INVESTMENT", "INVESTS_IN"} and rel.ownership_ratio is not None:
            label = f"출자 {rel.ownership_ratio}%"
        edges.append({
            "source": source,
            "target": target,
            "label": label,
            "link_type": rel.link_type,
            "ontology_source": rel.source_id,
            "ontology_target": rel.target_id,
        })
    return {"root": root_id, "nodes": nodes, "edges": edges}
