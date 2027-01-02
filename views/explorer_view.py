"""Search and visualize company information from OpenDART."""

from __future__ import annotations

import json
from typing import Any

import pandas as pd
import streamlit as st

from ontology.explorer import (
    DartError,
    build_graph,
    dart_url,
    format_amount,
    format_date,
    load_companies,
    load_company,
    normalize,
    search_companies,
)

COLORS = {
    "기업": "#0d9488",
    "업종": "#ddd6fe",
    "시장": "#e2e8f0",
    "재무제표": "#bfdbfe",
    "재무항목": "#dbeafe",
    "공시": "#fef3c7",
    "주주": "#fce7f3",
    "투자대상": "#dcfce7",
}
GRAPH_LIMITS = {"재무항목": 6, "공시": 4, "주주": 4, "투자대상": 4}
MAIN_ACCOUNTS = ["매출액", "영업이익", "당기순이익(손실)", "당기순이익", "자산총계", "부채총계", "자본총계"]


def _company_label(company: dict[str, str]) -> str:
    stock = company.get("stock_code")
    listing = f"종목코드 {stock}" if stock else "비상장"
    return f"{company['corp_name']} · {listing} · DART {company['corp_code']}"


def _open(corp_code: str) -> None:
    # Clear previous company data so a failed request cannot appear to be the new result.
    st.session_state.pop("explorer_data", None)
    st.session_state.pop("explorer_selected", None)
    st.session_state.pop("explorer_ai_result", None)
    try:
        with st.spinner("OpenDART에서 최신 기업 정보를 불러오는 중입니다..."):
            st.session_state.explorer_data = load_company(corp_code)
    except DartError as exc:
        st.session_state.explorer_error = str(exc)


def _open_related(matches: list[dict[str, str]], target: int) -> None:
    st.session_state.explorer_results = matches
    st.session_state.explorer_choice = target
    _open(matches[target]["corp_code"])


def _quote(value: str) -> str:
    return json.dumps(value, ensure_ascii=False)


def graph_dot(graph: dict[str, Any], visible: set[str], selected: str,
              highlighted: set[str] | None = None,
              highlighted_edges: set[tuple[str, str, str]] | None = None) -> str:
    lines = [
        "digraph G {",
        'graph [rankdir=LR, bgcolor="transparent", nodesep=0.25, ranksep=0.8];',
        'node [shape=box, style="rounded,filled", fontname="sans-serif", fontsize=11, color="#94a3b8", fontcolor="#0f172a"];',
        'edge [fontname="sans-serif", fontsize=9, color="#94a3b8", fontcolor="#64748b"];',
    ]
    for node_id, node in graph["nodes"].items():
        if node_id not in visible:
            continue
        label = node["label"]
        if len(label) > 28:
            label = label[:27] + "…"
        attrs = [
            f"label={_quote(node['type'] + chr(10) + label)}",
            f"fillcolor={_quote(COLORS.get(node['type'], '#f1f5f9'))}",
        ]
        if node["type"] == "기업":
            attrs.append('fontcolor="white"')
        if highlighted and node_id in highlighted:
            attrs.extend(['color="#2563eb"', "penwidth=3"])
        if node_id == selected:
            attrs.extend(['color="#dc2626"', "penwidth=3"])
        if node.get("url"):
            attrs.extend([f"URL={_quote(node['url'])}", 'target="_blank"'])
        lines.append(f"{_quote(node_id)} [{', '.join(attrs)}];")
    for edge in graph["edges"]:
        if edge["source"] in visible and edge["target"] in visible:
            key = (edge["source"], edge["target"], edge.get("link_type", ""))
            highlight = ', color="#2563eb", penwidth=2.5' if highlighted_edges and key in highlighted_edges else ""
            lines.append(
                f"{_quote(edge['source'])} -> {_quote(edge['target'])} [label={_quote(edge['label'])}{highlight}];"
            )
    lines.append("}")
    return "\n".join(lines)


def _visible_nodes(graph: dict[str, Any], kinds: list[str], selected: str) -> set[str]:
    nodes = graph["nodes"]
    visible = {graph.get("root", "company")}
    counts: dict[str, int] = {}
    ordered = list(nodes.values())
    ordered.sort(key=lambda n: (
        0 if n["type"] == "재무항목" and n["label"] in MAIN_ACCOUNTS else 1
    ))
    for node in ordered:
        kind = node["type"]
        if kind == "기업" or kind not in kinds:
            continue
        count = counts.get(kind, 0)
        if count < GRAPH_LIMITS.get(kind, 100):
            visible.add(node["id"])
            counts[kind] = count + 1
    if selected in nodes:
        visible.add(selected)
        if nodes[selected]["type"] == "재무항목":
            for edge in graph["edges"]:
                if edge["target"] == selected and edge.get("link_type") == "HAS_ACCOUNT":
                    visible.add(edge["source"])
    return visible


def render_explorer() -> None:
    st.markdown("### 기업 정보 탐색")
    st.caption("OpenDART의 실제 공시 데이터로 기업과 재무제표, 공시, 주주, 출자 관계를 확인합니다.")

    with st.form("explorer_search"):
        query = st.text_input("기업명 또는 종목코드", placeholder="예: 삼성전자, 005930")
        submitted = st.form_submit_button("DART에서 검색", type="primary")

    if submitted:
        st.session_state.pop("explorer_error", None)
        st.session_state.pop("explorer_results", None)
        st.session_state.pop("explorer_data", None)
        st.session_state.pop("explorer_selected", None)
        st.session_state.pop("explorer_ai_result", None)
        if not query.strip():
            st.warning("기업명 또는 종목코드를 입력해 주세요.")
        else:
            try:
                with st.spinner("OpenDART 기업 목록을 검색하는 중입니다..."):
                    companies = load_companies()
                st.session_state.explorer_companies = companies
                results = search_companies(companies, query)
                st.session_state.explorer_results = results
                st.session_state.explorer_query = query.strip()
                st.session_state.explorer_choice = 0
                if results:
                    _open(results[0]["corp_code"])
            except DartError as exc:
                st.session_state.explorer_error = str(exc)

    results = st.session_state.get("explorer_results")
    if results is not None:
        if not results:
            st.info("OpenDART에서 검색된 기업이 없습니다.")
        else:
            left, right = st.columns([5, 1])
            with left:
                choice = st.selectbox(
                    "검색 결과",
                    range(len(results)),
                    format_func=lambda i: _company_label(results[i]),
                    key="explorer_choice",
                )
            with right:
                st.write("")
                st.write("")
                load = st.button("선택한 기업 조회", use_container_width=True)
            if load:
                st.session_state.pop("explorer_error", None)
                _open(results[choice]["corp_code"])

    error = st.session_state.pop("explorer_error", None)
    if error:
        st.error(error)

    data = st.session_state.get("explorer_data")
    if not data:
        if results is None and not submitted and not error:
            st.info(
                "**사용 방법**\n\n"
                "1. 위에 기업명이나 종목코드(예: `삼성전자`, `005930`)를 입력하고 **DART에서 검색**을 누릅니다.\n"
                "2. 최신 재무 정보와 기업·재무제표·공시·주주·투자 기업의 연결 그래프를 확인합니다.\n"
                "3. **불러온 정보에서 검색**에 `부채`나 주주 이름을 입력하면 해당 항목의 상세 내용과 DART 원문을 볼 수 있습니다."
            )
        return

    company = data["company"]
    graph = build_graph(data, st.session_state.get("explorer_companies"))
    nodes = graph["nodes"]
    root = graph["root"]

    title, refresh = st.columns([5, 1])
    with title:
        st.markdown(f"#### {company.get('corp_name')}")
    with refresh:
        if st.button("최신 정보 새로고침", use_container_width=True):
            _open(company["corp_code"])
            st.rerun()
    st.caption(f"출처: OpenDART · 조회 시각: {data['fetched_at']} (한국 시간)")
    for warning in data["warnings"]:
        st.warning(warning)

    financial = data.get("financial")
    if financial:
        st.caption(
            f"재무 기준: {financial['period']} · {financial['division_name']} · "
            f"{financial['title']} · 접수일 {format_date(financial.get('filed'))}"
        )
        summary = []
        for names in (["매출액"], ["영업이익"], ["자산총계"], ["부채총계"]):
            account = next((a for a in financial["accounts"] if a["name"] in names), None)
            summary.append((names[0], account))
        for col, (name, account) in zip(st.columns(4), summary):
            with col:
                st.metric(name, format_amount(account["amount"], account["currency"]) if account else "정보 없음")
        if financial["code"] != "11011":
            st.caption("중간보고서의 매출액과 영업이익은 DART에서 제공하는 누적 금액을 우선 표시합니다.")
    else:
        st.info("OpenDART에서 최근 3년간 제공되는 재무제표를 찾을 수 없습니다.")

    kinds = [kind for kind in COLORS if kind != "기업" and any(n["type"] == kind for n in nodes.values())]
    corp = company["corp_code"]
    chosen_kinds = st.multiselect("그래프에 표시할 정보", kinds, default=kinds, key=f"explorer_kinds_{corp}")

    search = st.text_input(
        "불러온 정보에서 검색",
        placeholder="예: 부채, 주주 이름, 분기보고서, 투자 기업",
        key=f"explorer_filter_{corp}",
    ).strip().lower()
    filtered = [
        node_id for node_id, node in nodes.items()
        if not search or search in " ".join(
            [node["type"], node["label"], *[str(v) for v in node["details"].values()]]
        ).lower()
    ]

    selected = st.session_state.get("explorer_selected", root)
    if selected not in nodes:
        selected = root

    if filtered:
        if selected not in filtered:
            selected = filtered[0]
        selected = st.selectbox(
            f"상세 항목 ({len(filtered)}건)",
            filtered,
            index=filtered.index(selected),
            format_func=lambda i: f"[{nodes[i]['type']}] {nodes[i]['label']}",
            key=f"explorer_detail_{corp}_{search}",
        )
        st.session_state.explorer_selected = selected
    else:
        st.info("검색어와 일치하는 정보가 없습니다.")

    visible = _visible_nodes(graph, chosen_kinds, selected)
    ai_result = st.session_state.get("explorer_ai_result")
    highlighted: set[str] = set()
    highlighted_edges: set[tuple[str, str, str]] = set()
    if ai_result and ai_result.get("context_corp") == corp:
        highlighted = {obj["object_id"] for obj in ai_result["objects"]}
        highlighted_edges = {
            (e["source"], e["target"], e.get("link_type", ""))
            for e in graph["edges"]
            if any(
                r["source_id"] == e.get("ontology_source")
                and r["target_id"] == e.get("ontology_target")
                and r["link_type"] == e.get("link_type")
                for r in ai_result["relationships"]
            )
        }
        visible |= highlighted.intersection(nodes)
    st.graphviz_chart(
        graph_dot(graph, visible, selected, highlighted, highlighted_edges),
        width="stretch",
    )
    st.caption("그래프에는 종류별 주요 항목과 선택한 항목이 표시됩니다. 전체 항목은 위의 상세 항목 목록에서 검색할 수 있습니다.")
    if highlighted.intersection(nodes):
        st.caption("파란색 테두리는 AI 분석에서 사용한 객체와 관계입니다.")

    if filtered:
        node = nodes[selected]
        st.markdown(f"**{node['type']} · {node['label']}**")
        if node["details"]:
            st.dataframe(
                pd.DataFrame([{"항목": k, "내용": str(v)} for k, v in node["details"].items()]),
                hide_index=True,
                width="stretch",
            )
        relations = []
        for edge in graph["edges"]:
            if edge["source"] == selected or edge["target"] == selected:
                relations.append(
                    f"{nodes[edge['source']]['label']} → {edge['label']} → {nodes[edge['target']]['label']}"
                )
        if relations:
            with st.expander(f"연결된 관계 ({len(relations)}건)"):
                for relation in relations:
                    st.write(relation)
        if node.get("url"):
            st.link_button("DART 원문 보기", node["url"])

        if node["type"] in {"주주", "투자대상"}:
            related_name = node["details"].get("주주명") or node["details"].get("법인명")
            matches = [
                c for c in st.session_state.get("explorer_companies", [])
                if normalize(c["corp_name"]) == normalize(related_name)
                and c["corp_code"] != corp
            ]
            if matches:
                st.caption("DART 기업 목록에 같은 이름으로 등록된 기업입니다. 동명 기업일 수 있으니 확인해 주세요.")
                target = st.selectbox(
                    "같은 이름의 DART 기업",
                    range(len(matches)),
                    format_func=lambda i: _company_label(matches[i]),
                    key=f"explorer_related_{corp}_{selected}",
                )
                st.button(
                    "이 기업으로 이동",
                    on_click=_open_related,
                    args=(matches, target),
                )

    with st.expander("전체 재무제표"):
        if financial:
            rows = []
            for account in financial["accounts"]:
                rows.append({
                    "구분": account["statement"],
                    "항목": account["name"],
                    "당기": account["amount"],
                    "전기": account["previous"],
                    "통화": account["currency"],
                    "당기 기준": account["basis"],
                    "당기 기간": account["period"],
                    "전기 기간": account["previous_period"],
                })
            st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch")
        else:
            st.caption("제공되는 재무제표가 없습니다.")

    with st.expander(f"최근 1년 공시 ({len(data['disclosures'])}건)"):
        if data["disclosures"]:
            st.dataframe(
                pd.DataFrame([
                    {
                        "접수일": format_date(d.get("rcept_dt")),
                        "공시": (d.get("report_nm") or "").strip(),
                        "제출인": d.get("flr_nm"),
                        "원문": dart_url(d.get("rcept_no")),
                    }
                    for d in data["disclosures"]
                ]),
                hide_index=True,
                width="stretch",
                column_config={"원문": st.column_config.LinkColumn("원문", display_text="DART")},
            )
            if len(data["disclosures"]) == 100:
                st.caption("최근 공시 100건까지 표시합니다.")
        else:
            st.caption("최근 1년간 등록된 공시가 없습니다.")

    from views.financial_agent_view import render_financial_agent

    render_financial_agent(data)
