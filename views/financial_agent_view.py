"""AI analysis panel for the public Company Explorer."""

from __future__ import annotations

import json
from typing import Any

import pandas as pd
import streamlit as st

from analysis.financial_agent import TOOL_LABELS, FinancialAgent
from ontology.explorer import dart_url, format_amount
from ontology.models import Company, EquityInvestment, FinancialReport
from ontology.public import object_label, render_ontology

STATUS = {
    "ok": "완료",
    "partial": "부분 조회",
    "no_data": "데이터 없음",
    "unavailable": "조회 불가",
    "api_error": "API 오류",
    "limit_reached": "한도 도달",
    "invalid_arguments": "잘못된 요청",
    "denied": "허용되지 않음",
    "error": "오류",
}


def _table(rows: list[dict[str, Any]], **kwargs: Any) -> None:
    if rows:
        st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch", **kwargs)


def _prepare(result: dict[str, Any], corp: str) -> dict[str, Any]:
    repo = result.pop("_repository")
    used = {o["object_id"] for o in result["objects"]}

    # Search results can contain several unrelated matches. Keep only companies
    # that were exact matches or were used by a subsequent tool.
    relevant = set()
    search_only = set()
    for call in result["results"]:
        ids = {s["object_id"] for s in call.get("source", [])}
        if call["tool"] == "search_company":
            search_only.update(ids)
            relevant.update(call["data"].get("exact_matches", []))
        else:
            relevant.update(ids)
    used -= search_only - relevant
    result["objects"] = [o for o in result["objects"] if o["object_id"] in used]

    graph_ids = set()
    for identifier in used:
        obj = repo.objects.get(identifier)
        if isinstance(obj, (Company, EquityInvestment, FinancialReport)):
            graph_ids.add(identifier)
    edges = [
        r for r in result["relationships"]
        if r["source_id"] in graph_ids and r["target_id"] in graph_ids
    ]
    connected = {r["source_id"] for r in edges} | {r["target_id"] for r in edges}

    # Limit the displayed graph while retaining complete tables below.
    priority = {"HAS_EQUITY_INVESTMENT": 0, "INVESTMENT_TARGET": 0, "INVESTS_IN": 0,
                "HAS_FINANCIAL_REPORT": 1}
    edges.sort(key=lambda r: priority.get(r["link_type"], 2))
    shown: set[str] = set()
    for edge in edges:
        pair = {edge["source_id"], edge["target_id"]}
        if len(shown | pair) <= 30:
            shown |= pair
    if not shown:
        shown = set(list(sorted(graph_ids))[:10])
    result["graph"] = render_ontology(repo, object_ids=shown)
    result["graph_truncated"] = len(connected) > len(shown)

    labels = {i: object_label(repo.objects[i]) for i in repo.objects if i in used}
    result["labels"] = labels
    result["context_corp"] = corp
    return result


def render_financial_agent(data: dict[str, Any]) -> None:
    company = data["company"]
    corp = company["corp_code"]
    st.markdown("---")
    st.markdown("#### AI 기업 분석")
    st.caption(f"현재 선택된 기업: {company.get('corp_name')} · 공개 OpenDART 데이터만 조회합니다.")

    with st.form(f"explorer_ai_form_{corp}"):
        question = st.text_area(
            "분석 질문",
            placeholder="예: 이 기업의 주요 출자기업을 찾아주고 각 기업과의 관계를 설명해줘.",
            key=f"explorer_ai_question_{corp}",
        )
        submitted = st.form_submit_button("AI 분석 실행", type="primary")

    if submitted:
        st.session_state.pop("explorer_ai_result", None)
        if not question.strip():
            st.warning("분석할 질문을 입력해 주세요.")
        else:
            with st.status("AI 분석을 시작합니다.", expanded=True) as status:
                try:
                    agent = FinancialAgent(
                        companies=st.session_state.get("explorer_companies"),
                        progress=lambda message: status.write(message),
                    )
                    result = agent.run(question.strip(), selected_corp_code=corp)
                    st.session_state.explorer_ai_result = _prepare(result, corp)
                    if result["status"] == "error":
                        status.update(label="AI 분석 중 오류가 발생했습니다.", state="error")
                    elif result["status"] == "unavailable":
                        status.update(label="분석할 수 있는 데이터가 없습니다.", state="complete")
                    else:
                        status.update(label="AI 분석이 종료되었습니다.", state="complete")
                except Exception as exc:  # noqa: BLE001
                    status.update(label="AI 분석 중 오류가 발생했습니다.", state="error")
                    st.error(f"AI 분석을 실행하지 못했습니다: {type(exc).__name__}: {exc}")
            if st.session_state.get("explorer_ai_result"):
                # Redraw the existing graph above with the objects used by the agent.
                st.rerun()

    result = st.session_state.get("explorer_ai_result")
    if not result or result.get("context_corp") != corp:
        return

    st.markdown(f"**질문:** {result['question']}")
    if result.get("error"):
        st.error(f"AI 분석을 완료하지 못했습니다. {result['error']}")
    elif result["status"] == "partial":
        st.info("부분 분석 결과입니다. 조회 범위와 데이터 한계를 함께 확인해 주세요.")
    elif result["status"] == "completed":
        st.success("분석 완료")

    answer = result.get("answer") or {}
    for key, title in (
        ("summary", "분석 결과"),
        ("relationships", "주요 기업 및 관계"),
        ("financials", "재무 비교"),
        ("findings", "주요 발견 사항"),
        ("interpretation", "해석"),
    ):
        if answer.get(key):
            st.markdown(f"**{title}**")
            st.markdown(answer[key])

    labels = result.get("labels", {})
    objects = {o["object_id"]: o for o in result["objects"]}

    relation_rows = []
    for rel in result["relationships"]:
        if rel["link_type"] not in {
            "HAS_EQUITY_INVESTMENT", "INVESTMENT_TARGET", "INVESTS_IN", "HAS_SHAREHOLDER"
        }:
            continue
        target = objects.get(rel["target_id"], {})
        candidates = target.get("candidates") or []
        if rel["link_type"] == "HAS_EQUITY_INVESTMENT":
            identification = "대상 기업 확인" if target.get("target_corp_code") else "대상 기업 미확인"
        elif rel["link_type"] == "HAS_SHAREHOLDER":
            identification = "공시된 주주"
        else:
            identification = "확인됨"
        relation_rows.append({
            "출발 객체": labels.get(rel["source_id"], rel["source_id"]),
            "관계": rel["link_type"],
            "대상 객체": labels.get(rel["target_id"], rel["target_id"]),
            "지분율": f"{rel['ownership_ratio']}%" if rel.get("ownership_ratio") is not None else "정보 없음",
            "기준 시점": rel.get("reporting_period") or "정보 없음",
            "출자 목적": target.get("purpose") or "",
            "식별 상태": identification,
            "동일 명칭 후보": ", ".join(
                f"{c['company_name']} ({c['corp_code']})" for c in candidates
            ),
            "공시": dart_url(rel.get("disclosure_reference")),
        })
    if relation_rows:
        st.markdown("**분석에 활용된 기업 관계**")
        _table(relation_rows, column_config={"공시": st.column_config.LinkColumn("공시", display_text="DART")})

    graph = result.get("graph") or {"nodes": {}, "edges": []}
    if graph["edges"]:
        from views.explorer_view import graph_dot

        with st.expander("AI가 탐색한 전체 관계 그래프", expanded=False):
            visible = set(graph["nodes"])
            edge_keys = {(e["source"], e["target"], e.get("link_type", "")) for e in graph["edges"]}
            st.graphviz_chart(graph_dot(graph, visible, "", visible, edge_keys), width="stretch")
            if result.get("graph_truncated"):
                st.caption("그래프에는 최대 30개 객체를 표시합니다.")

    financial_rows = []
    for obj in result["objects"]:
        if obj.get("object_type") != "FinancialReport":
            continue
        owner = next(
            (r["source_id"] for r in result["relationships"]
             if r["link_type"] == "HAS_FINANCIAL_REPORT" and r["target_id"] == obj["object_id"]),
            "",
        )
        values = obj.get("values") or {}
        currency = obj.get("currency") or ""
        candidate = any(t["to"] == owner and t["identification"] == "unverified_same_name"
                        for t in result.get("traversals", []))
        financial_rows.append({
            "기업": labels.get(owner, owner),
            "구분": "동일 명칭 후보" if candidate else "조회 기업",
            "기준 기간": obj.get("reporting_period"),
            "재무제표": "연결" if obj.get("statement_type") == "CFS" else "별도",
            "통화": currency or "정보 없음",
            "매출액": format_amount(values.get("revenue"), currency),
            "영업이익": format_amount(values.get("operating_income"), currency),
            "당기순이익": format_amount(values.get("net_income"), currency),
            "공시": (obj.get("provenance") or {}).get("url"),
        })
    if financial_rows:
        st.markdown("**재무정보 비교표**")
        _table(financial_rows, column_config={"공시": st.column_config.LinkColumn("공시", display_text="DART")})

    changes = []
    for analysis in result.get("analyses", []):
        for item in analysis["data"].get("companies", []):
            for metric in item.get("metrics", {}).values():
                years = item.get("years") or []
                changes.append({
                    "기업": item["company_name"],
                    "구분": "동일 명칭 후보" if item.get("identification") == "unverified_same_name" else "조회 기업",
                    "지표": metric["label"],
                    "기간": f"{years[0]}~{years[-1]}" if years else "",
                    "전체 변화율": (
                        f"{metric['overall_change_pct']:,.2f}%"
                        if metric.get("overall_change_pct") is not None else "계산 불가"
                    ),
                    "추세": metric["trend"],
                })
    if changes:
        st.markdown("**기간별 변화**")
        _table(changes)

    excluded = []
    seen = set()
    for call in result["results"]:
        payload = call.get("data")
        if isinstance(payload, dict):
            for item in payload.get("excluded") or []:
                key = (item.get("object_id"), item.get("reason"))
                if key not in seen:
                    seen.add(key)
                    excluded.append({
                        "기업 또는 출자 대상": item.get("name"),
                        "상태": STATUS.get(item.get("status"), "제외"),
                        "사유": item.get("reason"),
                    })
    if excluded:
        st.markdown("**조회 불가 및 제외 대상**")
        _table(excluded)

    sources = []
    seen_sources = set()
    for obj in result["objects"]:
        p = obj.get("provenance") or {}
        if not p:
            continue
        key = (p.get("source"), p.get("disclosure_reference"), p.get("reporting_period"),
               obj["object_id"] if obj["object_type"] == "Company" else None)
        if key in seen_sources:
            continue
        seen_sources.add(key)
        sources.append({
            "객체": labels.get(obj["object_id"], obj["object_id"]),
            "출처": p.get("source"),
            "기준 기간": p.get("reporting_period") or "",
            "조회 시각": p.get("retrieved_at") or "",
            "원문": p.get("url"),
        })
    if sources:
        with st.expander(f"근거 및 출처 ({len(sources)}건)", expanded=True):
            _table(sources, column_config={"원문": st.column_config.LinkColumn("원문", display_text="DART")})

    limitations = answer.get("limitations_list") or answer.get("limitations") or []
    if isinstance(limitations, str):
        limitations = [limitations]
    if not limitations:
        limitations = list(dict.fromkeys(
            limitation for call in result["results"] for limitation in call.get("limitations", [])
        ))
    if limitations:
        st.markdown("**데이터 한계**")
        for limitation in limitations:
            st.markdown(f"- {limitation}")

    with st.expander("Agent 실행 상세"):
        if result.get("plan"):
            st.markdown("**분석 계획**")
            for step in result["plan"]:
                st.markdown(f"- {step}")
        st.caption(
            f"반복 {result['iterations']}회 · 도구 호출 {len(result['tool_calls'])}회 · "
            f"OpenDART 요청 {result['dart_requests']}회 · 캐시 재사용 {result['dart_cache_hits']}회"
        )
        for call in result["tool_calls"]:
            mark = "✓" if call["status"] in {"ok", "partial"} else "!"
            st.markdown(
                f"{mark} {call['number']}. **{TOOL_LABELS.get(call['tool'], call['tool'])}** "
                f"(`{call['tool']}`) · {STATUS.get(call['status'], call['status'])}"
            )
            st.code(json.dumps(call["arguments"], ensure_ascii=False), language="json")
        if result.get("traversals"):
            st.markdown("**출자 관계를 통한 후속 조회**")
            _table([
                {
                    "출발 기업": labels.get(t["from"], t["from"]),
                    "출자 사실": labels.get(t["investment"], t["investment"]),
                    "조회 기업": labels.get(t["to"], t["to"]),
                    "식별 상태": "확인됨" if t["identification"] == "confirmed" else "동일 명칭 후보",
                }
                for t in result["traversals"]
            ])
        if result.get("skipped_calls"):
            st.markdown("**실행하지 않은 호출**")
            for call in result["skipped_calls"]:
                st.write(f"{call['tool']}: {call['reason']}")
        if result.get("check"):
            check = result["check"]
            st.markdown("**근거 확인**")
            st.write("필요한 근거를 확인했습니다." if check.get("sufficient") else "일부 근거가 부족합니다.")
            for item in check.get("missing") or []:
                st.write(f"- {item}")
        if result.get("objects"):
            st.markdown("**사용한 객체와 관계**")
            st.json({
                "objects": result["objects"],
                "relationships": result["relationships"],
            }, expanded=False)
