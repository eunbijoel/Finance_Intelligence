# Finance Intelligence

[한국어 README](README.md)

A tool for searching and visualizing relationships between companies, financial statements, disclosures, shareholders, and investees using real OpenDART data. The existing company review workflow also analyzes financial data and uploaded documents to draft reviewer memos, follow-up questions, and risk signals.

---

## Run

```bash
cd ~/finance_intelligence
source .venv/bin/activate   # Windows: .venv\Scripts\activate
streamlit run app.py
```

For the first run, create the virtual environment and install the dependencies:

```bash
cd ~/finance_intelligence
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

Company exploration requires `DART_API_KEY` in the project's `.env` file.

---

## Explore company information

The app opens on **기업 정보 탐색** (Explore company information). You can also select this menu in the left sidebar. No review case or user switch is needed.

1. Enter a company name or stock code, such as `삼성전자` or `005930`, in **기업명 또는 종목코드**, then click **DART에서 검색**.
2. The first matching company loads automatically. To view another match, select it under **검색 결과** and click **선택한 기업 조회**.
3. Check the latest financial figures and reporting period at the top, and the relationship graph below.
4. Use **그래프에 표시할 정보** to show or hide industries, markets, financial statements, financial items, disclosures, shareholders, and investees.
5. Enter a term such as `부채` (liabilities) or a shareholder's name in **불러온 정보에서 검색**, then choose an item under **상세 항목**. Details appear below the graph. Click **DART 원문 보기** to open the original filing when available.
6. If a shareholder or investee matches a company name registered with DART, use **이 기업으로 이동** to explore that company.
7. Expand **전체 재무제표** or **최근 1년 공시** at the bottom for the full financial statements and disclosures from the past year.

```mermaid
flowchart LR
    S[Shareholder] -->|owns| C[Company]
    C --> I[Industry]
    C --> M[Market]
    C --> F[Financial statement]
    F --> A[Financial item]
    C --> D[Disclosure]
    C -->|invests in| V[Investee]
```

### Data

- This screen uses only real OpenDART data. Each search retrieves the current DART company directory, and loading a company retrieves its latest available financial report, including quarterly and semiannual reports.
- Click **최신 정보 새로고침** to reload the current company.
- Consolidated statements are preferred; separate statements are used when consolidated data is unavailable. Interim income figures use year-to-date amounts when provided.
- If the latest report has no investment data, the screen retrieves investments from the latest annual report and shows their reference date in the details.
- A missing API key or a failed DART request produces an error message. DART may not provide financial statements for some unlisted companies.
- Industries are displayed as codes because the DART company overview provides industry codes only.

### AI company analysis

After loading a company, enter a question in **AI 기업 분석** at the bottom of the page and click **AI 분석 실행**. For example, ask which investees of Samsung Electronics had declining operating income over the last three annual reporting periods.

A single LangGraph agent uses the configured LLM to select the tools needed for the question. The agent and the Company Explorer graph share the same Financial Ontology. Financial comparisons are calculated in Python. Results include relationships, financial tables, DART sources, and data limitations. Objects used by the agent are highlighted in blue, and **Agent 실행 상세** shows the tools that actually ran.

- The agent has read-only access to public company information and cannot access review cases, internal documents, approval states, or audit records.
- Each run is limited to 8 iterations, 20 tool calls, and 60 OpenDART API requests. Repeated data requests within a run reuse cached results.
- DART investment records do not include the investee's DART identifier. Disclosed investments are stored as `Company → HAS_EQUITY_INVESTMENT → EquityInvestment`. `INVESTMENT_TARGET` and `INVESTS_IN` connect companies only when the target is identified. Same-name companies remain unverified candidates, and any analysis of their financials is labeled as reference information.
- Annual comparisons may use comparative figures for previous years included in the latest annual report.
- This feature requires a running LLM that supports tool calling. LLM or tool-calling failures are displayed as errors.

---

## Existing company review workflow

```
Documents → AI review → Reviewer confirm → Review complete
```

1. Under **관리 정보** (Admin info), select **김심사 (Reviewer)**
2. Open **새 기업 검토** → enter company, amount, purpose, product, due date, and approver → **기업 검토 시작**
3. **Step 1:** upload a business plan → **AI 검토 시작**
4. **Step 2:** check critical issues, items needing review, and missing documents → **검토 의견 작성**
5. **Step 3:** save your opinion → **승인 담당자에게 전달**
6. Switch to **박책임 (Approver)** → **Step 4** → **검토 완료**
7. Open **완료된 검토** to see the result

At the bottom of a review detail page, **검토 관계** shows the documents, analysis, risk findings, and reviewers for that case. Expand **연결된 객체 보기** to see their relationships.

Changes made from the review screens pass through a central action gateway that checks permissions and review status. Main changes and their audit records are saved together, and denied requests are recorded separately.

Without a DART API key, the existing review workflow uses sample data. The company exploration screen never uses sample data.

### Roles

| Role | Can | Restrictions |
| ---- | --- | ------------ |
| **Reviewer** (Maker) | Upload, run AI review, write opinions, and send assigned cases to the approver | Cannot complete the final review |
| **Approver** (Checker) | Compare opinions, request changes, and complete assigned reviews | Assigned cases only |
| **Admin** | View all cases | Cannot create, edit, or complete reviews |

Backend role codes (`MAKER` / `CHECKER`) are unchanged.

---

## Sidebar

| Menu | Purpose |
| ---- | ------- |
| **기업 정보 탐색** | Start screen: search real DART data and view company relationships |
| **내 검토 업무** | What to do now, due date, step |
| **새 기업 검토** | Create a review and upload documents |
| **완료된 검토** | Approved / closed cases |

**관리 정보** (collapsed): user switcher, versions, company search without a case.

---

## Feature summary

Company-centered ontology, financial ratios, risk rules, cross-checks, document hashing, separate AI and human memos, analysis versions, audit log, and reproduction.

---

## Configuration (`.env`)

Create `.env` in the project root. Do not commit it to Git.

| Variable | Description |
| -------- | ----------- |
| `DART_API_KEY` | [OpenDART](https://opendart.fss.or.kr/) API key |
| `LLM_PROVIDER` | `ollama` (default) or `openai` |
| `LLM_MODEL` | Default `gemma4:31b` |
| `FI_MOCK_LLM` | `true` skips LLM |
| `FI_DB_PATH` | SQLite path |

---

## Project structure

```
finance_intelligence/
├── app.py
├── config.py
├── views/          # Company exploration and review screens
├── review/         # Review cases, statuses, comments
├── analysis/       # DART, document parsing, financial analysis
├── storage/        # Database, uploads, audit logs
├── ontology/       # Objects and relationships
├── governance/     # Governed review actions
├── data/
└── tests/
```

Questions or ideas? Open an issue or PR.
