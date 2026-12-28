"""Company-centered exploration using only live OpenDART data."""

from __future__ import annotations

import io
import re
import xml.etree.ElementTree as ET
import zipfile
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import requests

import config

DART_BASE = "https://opendart.fss.or.kr/api"
MARKETS = {"Y": "유가증권시장", "K": "코스닥시장", "N": "코넥스시장", "E": "기타법인"}
REPORTS = {"11011": "사업보고서", "11013": "1분기보고서", "11012": "반기보고서", "11014": "3분기보고서"}


class DartError(Exception):
    pass


def now() -> datetime:
    return datetime.now(ZoneInfo("Asia/Seoul"))


def dart_url(receipt: str | None) -> str | None:
    if receipt and re.fullmatch(r"\d{14}", receipt):
        return f"https://dart.fss.or.kr/dsaf001/main.do?rcpNo={receipt}"
    return None


def _request(endpoint: str, **params: Any) -> requests.Response:
    if not config.DART_API_KEY:
        raise DartError("실제 DART 데이터를 조회하려면 .env에 DART_API_KEY를 설정해 주세요.")
    try:
        response = requests.get(
            f"{DART_BASE}/{endpoint}",
            params={**params, "crtfc_key": config.DART_API_KEY},
            timeout=30,
        )
        response.raise_for_status()
        return response
    except requests.RequestException:
        # Request exceptions can contain the API key in the URL.
        raise DartError("OpenDART에 연결하지 못했습니다. 잠시 후 다시 시도해 주세요.") from None


def _get(endpoint: str, **params: Any) -> dict[str, Any]:
    response = _request(endpoint, **params)
    try:
        data = response.json()
    except ValueError:
        raise DartError("OpenDART 응답을 읽지 못했습니다.") from None
    status = data.get("status")
    if status in {"000", "013"}:
        return data
    raise DartError(f"OpenDART 조회 오류 ({status}): {data.get('message') or '알 수 없는 오류'}")


def load_companies() -> list[dict[str, str]]:
    response = _request("corpCode.xml")
    try:
        with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
            name = next(n for n in archive.namelist() if n.lower().endswith(".xml"))
            root = ET.fromstring(archive.read(name))
    except (zipfile.BadZipFile, StopIteration, ET.ParseError):
        message = ""
        try:
            error = ET.fromstring(response.content)
            message = error.findtext("message") or ""
        except ET.ParseError:
            pass
        raise DartError(f"OpenDART 기업 목록을 불러오지 못했습니다. {message}".strip()) from None
    return [
        {
            key: (item.findtext(key) or "").strip()
            for key in ("corp_code", "corp_name", "corp_eng_name", "stock_code", "modify_date")
        }
        for item in root.findall("list")
    ]


def normalize(value: str | None) -> str:
    text = (value or "").lower()
    for token in ("(주)", "㈜", "주식회사"):
        text = text.replace(token, "")
    return re.sub(r"\s+", "", text)


def search_companies(companies: list[dict[str, str]], query: str, limit: int = 30) -> list[dict[str, str]]:
    q = normalize(query)
    if not q:
        return []
    matches = []
    for company in companies:
        name = normalize(company.get("corp_name"))
        english = normalize(company.get("corp_eng_name"))
        stock = company.get("stock_code") or ""
        if q in {stock.lower(), (company.get("corp_code") or "")}:
            score = 0
        elif q in {name, english}:
            score = 1
        elif name.startswith(q) or (english and english.startswith(q)):
            score = 2
        elif q in name or (english and q in english):
            score = 3
        else:
            continue
        matches.append((score, 0 if stock else 1, company.get("corp_name") or "", company))
    matches.sort(key=lambda item: item[:3])
    return [item[3] for item in matches[:limit]]


def number(value: Any) -> int | float | None:
    text = str(value if value is not None else "").replace(",", "").strip()
    if text in {"", "-"}:
        return None
    try:
        result = float(text)
    except ValueError:
        return None
    if result != result or result in (float("inf"), float("-inf")):
        return None
    return int(result) if result.is_integer() else result


def format_amount(value: Any, currency: str = "KRW") -> str:
    n = number(value)
    if n is None:
        return "정보 없음"
    if currency == "KRW":
        if abs(n) >= 1_000_000_000_000:
            return f"{n / 1_000_000_000_000:,.2f}조 원"
        if abs(n) >= 100_000_000:
            return f"{n / 100_000_000:,.2f}억 원"
        return f"{n:,.0f}원"
    return f"{n:,.0f} {currency}".strip()


def format_date(value: str | None) -> str:
    text = (value or "").strip()
    if re.fullmatch(r"\d{8}", text):
        return f"{text[:4]}-{text[4:6]}-{text[6:]}"
    return text


def _disclosures(corp_code: str, days: int, **params: Any) -> list[dict[str, Any]]:
    today = now().date()
    data = _get(
        "list.json",
        corp_code=corp_code,
        bgn_de=(today - timedelta(days=days)).strftime("%Y%m%d"),
        end_de=today.strftime("%Y%m%d"),
        page_count=100,
        sort="date",
        sort_mth="desc",
        **params,
    )
    return sorted(data.get("list") or [], key=lambda d: (d.get("rcept_dt") or "", d.get("rcept_no") or ""), reverse=True)


def periodic_reports(disclosures: list[dict[str, Any]], acc_month: int) -> list[dict[str, Any]]:
    periods: dict[str, dict[str, Any]] = {}
    for disclosure in disclosures:
        title = (disclosure.get("report_nm") or "").strip()
        match = re.search(r"(사업보고서|반기보고서|분기보고서)\s*\((\d{4})\.(\d{2})\)", title)
        if not match:
            continue
        kind, year, month = match.group(1), int(match.group(2)), int(match.group(3))
        if not 1 <= month <= 12:
            continue
        offset = (month - acc_month) % 12
        if kind == "사업보고서":
            code = "11011"
        elif kind == "반기보고서":
            code = "11012"
        elif offset == 3:
            code = "11013"
        elif offset == 9:
            code = "11014"
        else:
            continue
        period = f"{year:04d}.{month:02d}"
        # Keep the most recently filed disclosure for each reporting period.
        if period not in periods:
            years = [year] if acc_month == 12 else list(dict.fromkeys([year, year - 1, year + 1]))
            periods[period] = {
                "period": period,
                "title": title,
                "code": code,
                "years": years,
                "receipt": disclosure.get("rcept_no"),
                "filed": disclosure.get("rcept_dt"),
            }
    return [periods[p] for p in sorted(periods, reverse=True)]


def _financial_report(corp_code: str, report: dict[str, Any]) -> dict[str, Any] | None:
    for year in report["years"]:
        data = _get(
            "fnlttSinglAcnt.json",
            corp_code=corp_code,
            bsns_year=str(year),
            reprt_code=report["code"],
        )
        rows = data.get("list") or []
        if not rows:
            continue
        dates = [str(r.get("thstrm_dt") or "") for r in rows]
        matching = any(report["period"] in d for d in dates)
        same_receipt = any(r.get("rcept_no") == report.get("receipt") for r in rows)
        if not matching and not same_receipt:
            # December fiscal years are unambiguous when DART omits period dates.
            if len(report["years"]) != 1 or any(re.search(r"\d{4}\.\d{2}", d) for d in dates):
                continue
        division = "CFS" if any(r.get("fs_div") == "CFS" for r in rows) else "OFS"
        selected = [r for r in rows if r.get("fs_div") == division]
        if not selected:
            continue
        accounts = []
        seen = set()
        for row in selected:
            key = (row.get("sj_div"), row.get("account_nm"))
            if key in seen:
                continue
            seen.add(key)
            cumulative = number(row.get("thstrm_add_amount"))
            interim_income = report["code"] != "11011" and row.get("sj_div") in {"IS", "CIS"}
            use_cumulative = interim_income and cumulative is not None
            accounts.append({
                "name": row.get("account_nm") or "",
                "statement": row.get("sj_nm") or "",
                "amount": cumulative if use_cumulative else number(row.get("thstrm_amount")),
                "quarter_amount": number(row.get("thstrm_amount")) if use_cumulative else None,
                "previous": number(row.get("frmtrm_add_amount")) if use_cumulative else number(row.get("frmtrm_amount")),
                "period": row.get("thstrm_dt") or report["period"],
                "previous_period": row.get("frmtrm_dt") or "",
                "basis": "누적" if use_cumulative else (row.get("thstrm_nm") or ""),
                "currency": row.get("currency") or "",
            })
        return {
            **report,
            "year": year,
            "division": division,
            "division_name": "연결재무제표" if division == "CFS" else "별도재무제표",
            "financial_receipt": selected[0].get("rcept_no") or report.get("receipt"),
            "accounts": accounts,
        }
    return None


def load_company(corp_code: str) -> dict[str, Any]:
    company = _get("company.json", corp_code=corp_code)
    if company.get("status") == "013" or not company.get("corp_code"):
        raise DartError("OpenDART에서 기업 정보를 찾을 수 없습니다.")
    company = {k: v for k, v in company.items() if k not in {"status", "message"}}
    try:
        acc_month = int(company.get("acc_mt") or 12)
    except ValueError:
        acc_month = 12
    if not 1 <= acc_month <= 12:
        acc_month = 12

    warnings: list[str] = []
    with ThreadPoolExecutor(max_workers=2) as pool:
        recent_future = pool.submit(_disclosures, corp_code, 365)
        periodic_future = pool.submit(_disclosures, corp_code, 365 * 3, pblntf_ty="A")
        recent = recent_future.result()
        periodic = periodic_future.result()

    reports = periodic_reports(periodic, acc_month)
    financial = None
    for index, report in enumerate(reports[:4]):
        financial = _financial_report(corp_code, report)
        if financial:
            if index:
                warnings.append(
                    f"가장 최근 정기보고서({reports[0]['period']})의 재무 수치를 DART API에서 받지 못해, "
                    f"수치가 제공되는 {report['period']} 보고서를 표시합니다."
                )
            break

    base = financial or (reports[0] if reports else None)
    shareholders: list[dict[str, Any]] = []
    investments: list[dict[str, Any]] = []
    investment_period = None

    def related(endpoint: str, report: dict[str, Any]) -> list[dict[str, Any]]:
        year = report.get("year") or report["years"][0]
        return _get(endpoint, corp_code=corp_code, bsns_year=str(year), reprt_code=report["code"]).get("list") or []

    def clean(rows: list[dict[str, Any]], field: str) -> list[dict[str, Any]]:
        return [r for r in rows if (r.get(field) or "").strip() not in {"", "-", "계", "합계"}]

    if base:
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = {
                "최대주주": pool.submit(related, "hyslrSttus.json", base),
                "타법인 출자": pool.submit(related, "otrCprInvstmntSttus.json", base),
            }
            for label, future in futures.items():
                try:
                    rows = future.result()
                except DartError as exc:
                    warnings.append(f"{label}: {exc}")
                    continue
                if label == "최대주주":
                    shareholders = clean(rows, "nm")
                else:
                    investments = clean(rows, "inv_prm")
                    if investments:
                        investment_period = base["period"]

        if not investments:
            annual = next((r for r in reports if r["code"] == "11011"), None)
            if annual and annual["period"] != base["period"]:
                try:
                    # Non-December fiscal years need the same year convention as the financial data.
                    candidate_years = annual["years"]
                    for year in candidate_years:
                        rows = clean(related("otrCprInvstmntSttus.json", {**annual, "year": year}), "inv_prm")
                        rows = [
                            r for r in rows
                            if not r.get("stlm_dt") or str(r["stlm_dt"]).replace("-", ".")[:7] == annual["period"]
                        ]
                        if rows:
                            investments = rows
                            investment_period = annual["period"]
                            break
                except DartError as exc:
                    warnings.append(f"타법인 출자: {exc}")

    shareholders.sort(key=lambda r: number(r.get("trmend_posesn_stock_qota_rt")) or 0, reverse=True)
    investments.sort(key=lambda r: number(r.get("trmend_blce_qota_rt")) or 0, reverse=True)
    return {
        "company": company,
        "financial": financial,
        "disclosures": recent,
        "reports": reports,
        "shareholders": shareholders,
        "investments": investments,
        "investment_period": investment_period,
        "warnings": warnings,
        "fetched_at": now().strftime("%Y-%m-%d %H:%M:%S"),
    }


def build_graph(data: dict[str, Any]) -> dict[str, Any]:
    company = data["company"]
    nodes: dict[str, dict[str, Any]] = {}
    edges: list[dict[str, str]] = []

    def add(node_id: str, kind: str, label: str, details: dict[str, Any], receipt: str | None = None) -> str:
        nodes[node_id] = {
            "id": node_id,
            "type": kind,
            "label": label,
            "details": {k: v for k, v in details.items() if v not in (None, "", "-")},
            "url": dart_url(receipt),
        }
        return node_id

    def link(source: str, target: str, label: str) -> None:
        edges.append({"source": source, "target": target, "label": label})

    root = add("company", "기업", company.get("corp_name") or "", {
        "영문명": company.get("corp_name_eng"),
        "종목코드": company.get("stock_code"),
        "DART 고유번호": company.get("corp_code"),
        "대표자": company.get("ceo_nm"),
        "설립일": format_date(company.get("est_dt")),
        "결산월": f"{company['acc_mt']}월" if company.get("acc_mt") else None,
        "주소": company.get("adres"),
        "홈페이지": company.get("hm_url"),
    })
    if company.get("induty_code"):
        industry = add("industry", "업종", f"업종 코드 {company['induty_code']}", {
            "DART 업종 코드": company["induty_code"],
        })
        link(root, industry, "속한 업종")
    market = MARKETS.get(company.get("corp_cls") or "")
    if market:
        add("market", "시장", market, {"법인구분": market})
        link(root, "market", "시장 구분")

    financial = data.get("financial")
    if financial:
        receipt = financial.get("financial_receipt")
        add("financial", "재무제표", f"{financial['period']} {REPORTS[financial['code']]}", {
            "기준 기간": financial["period"],
            "구분": financial["division_name"],
            "보고서": financial["title"],
            "접수일": format_date(financial.get("filed")),
            "접수번호": receipt,
        }, receipt)
        link(root, "financial", "재무제표")
        for index, account in enumerate(financial["accounts"]):
            currency = account["currency"]
            node_id = f"account:{index}"
            add(node_id, "재무항목", account["name"], {
                "재무제표": account["statement"],
                "당기": format_amount(account["amount"], currency),
                "당기 원문 금액": f"{account['amount']:,} {currency}" if account["amount"] is not None else "정보 없음",
                "당기 기준": account["basis"],
                "당기 기간": account["period"],
                "해당 분기 3개월": format_amount(account["quarter_amount"], currency) if account["quarter_amount"] is not None else None,
                "전기": format_amount(account["previous"], currency),
                "전기 기간": account["previous_period"],
            }, receipt)
            link("financial", node_id, "포함")

    for index, disclosure in enumerate(data.get("disclosures") or []):
        node_id = f"disclosure:{index}"
        add(node_id, "공시", (disclosure.get("report_nm") or "").strip(), {
            "접수일": format_date(disclosure.get("rcept_dt")),
            "제출인": disclosure.get("flr_nm"),
            "접수번호": disclosure.get("rcept_no"),
        }, disclosure.get("rcept_no"))
        link(root, node_id, "관련 공시")

    for index, holder in enumerate(data.get("shareholders") or []):
        node_id = f"shareholder:{index}"
        share = holder.get("trmend_posesn_stock_qota_rt")
        stock = holder.get("stock_knd") or ""
        add(node_id, "주주", f"{holder['nm']} ({stock})" if stock else holder["nm"], {
            "주주명": holder["nm"],
            "관계": holder.get("relate"),
            "주식 종류": stock,
            "기말 지분율": f"{share}%" if number(share) is not None else None,
            "기말 주식 수": holder.get("trmend_posesn_stock_co"),
            "기준일": holder.get("stlm_dt"),
        }, holder.get("rcept_no"))
        link(node_id, root, f"지분 {share}%" if number(share) is not None else "주주")

    for index, investment in enumerate(data.get("investments") or []):
        node_id = f"investment:{index}"
        share = investment.get("trmend_blce_qota_rt")
        add(node_id, "투자대상", investment["inv_prm"], {
            "법인명": investment["inv_prm"],
            "출자 목적": investment.get("invstmnt_purps"),
            "기말 지분율": f"{share}%" if number(share) is not None else None,
            "최초 취득일": investment.get("frst_acqs_de"),
            "기준일": investment.get("stlm_dt") or data.get("investment_period"),
        }, investment.get("rcept_no"))
        link(root, node_id, f"출자 {share}%" if number(share) is not None else "출자")

    return {"nodes": nodes, "edges": edges}
