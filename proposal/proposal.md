# AI Portfolio Manager with Verified Allocation Rules

*Initial Project Proposal*

## 1. Introduction and goal

We want to build an AI portfolio manager that combines price data, news headlines, and macroeconomic reports to suggest daily portfolio allocations. The system will use a hosted open-weight language model and custom Model Context Protocol (MCP) servers to collect and interpret this information. Each daily report will explain the market landscape, the proposed allocation, and the evidence behind it.

We will start with a small, fixed set of ETFs and cash in a simulated portfolio. Here, weights mean the percentage of the portfolio assigned to each asset. Our main question is whether an AI agent can produce useful, evidence-based allocation signals while a separate formal methods layer enforces rules on what it can publish.

## 2. Data sources and AI component

We plan to use Alpha Vantage for daily prices, Federal Reserve RSS feeds for policy headlines and announcements, and FRED for indicators such as inflation, unemployment, and interest rates. Broader financial news is an extension if API access permits. We will save timestamped data snapshots and source URLs so experiments can be replayed when live services are unavailable.

We will build three Python MCP servers for prices, news, and macro data. A Python controller will connect these servers to a self-hosted model such as Qwen3-8B. The model will identify relevant events, relate them to price trends and economic conditions, and return candidate allocations with source-linked explanations in structured JSON. Price changes and other numerical features will be calculated in Python. We will use a pretrained model and develop the prompts, tool interfaces, and evidence selection.

The AI work will include testing whether news and macro context improve the explanations compared with price data alone. A simple report interface will show approved weights and their supporting evidence.

### High-level architecture

![High-level architecture](architecture.png)

## 3. Formal methods component

The Python controller will call Lean code to enforce a finite-state machine: COLLECTING → ANALYZING → VALIDATING → APPROVED → PUBLISHED. Approval means the checker accepted the candidate, not that the model approved itself. Missing data, invalid output, or failed checks lead to REJECTED, with no allocation published. The model cannot change workflow states or bypass the checker.

We propose three safety properties:

- **Allocation validity:** Every published allocation contains only allowed assets, with each weight between 0 and 1 and the total at most 1. Any remainder is cash. Internally, allocations use integer basis points, where 10,000 equals 100%, to avoid floating-point rounding issues.
- **Data freshness:** An allocation can be published only if all required inputs are present and within their configured freshness limits at publication time. Initial limits are 4 calendar days for closing prices, 7 days for included headlines, and 45 days for monthly macro releases. Source publication or observation timestamps, not download times, determine age; future timestamps are rejected.
- **Workflow integrity:** Publication requires approval of the exact candidate and data snapshot being published. Changing either invalidates approval. The Lean checker rechecks freshness before publishing, so an approved candidate cannot be released after its data expires.

Using Lean, we will implement the allocation checker and state-transition function, then prove that accepted allocations satisfy the rules and that every reachable publication state has valid approval. We will prove the properties hold initially and are preserved by each permitted transition. The Python controller will call this Lean code before publication. The guarantees cover the Lean logic, assuming correct integration and trusted timestamps.

## 4. Evaluation and deliverables

We will compare the agent with and without the checker on a target set of 20 saved daily snapshots and 30 injected failure cases, including stale or missing data, negative weights, totals above 100%, and changed candidates after approval. We will measure invalid-publication rates, rejection reasons, report latency, and evidence quality using a small manually labeled set of scenarios. Valid candidates will also be tested to ensure the checker does not reject everything.

Deliverables are an organized GitHub repository containing this proposal, three MCP servers, the model/controller integration, the Lean specification, machine-checked proofs, and executable checker, saved test cases, sample daily reports, evaluation results, and setup instructions. We will also prepare the required live presentation, student-written final report, and video.

---

### Changes since the proposal

- **Prices:** yfinance replaces Alpha Vantage (free, no rate limit, same daily OHLCV).
- **Universe:** the initial "small, fixed set of ETFs" became 63 liquid US-listed assets in 9 asset classes: broad US equity, the 11 sectors, industries and themes (semiconductors, software, banks, uranium, rare earths, ...), international equity, fixed income, commodities (metals, energy, agriculture), spot crypto ETFs, mega-cap single stocks, and the dollar. The set is still fixed, and cash is still the remainder.
- **Additional safety rule:** with a larger universe, publication no longer requires a price for every asset. Instead, every asset the allocation actually holds must have a fresh price, so one missing quote for an unheld ETF doesn't block the day.
- **Data breadth:** in addition to prices, Fed RSS, and FRED, the model also sees BLS, EIA, Treasury FiscalData, CFTC positioning, NY Fed term premium, OFR repo data, the Geopolitical Risk Index, Federal Register, Congress.gov, OFAC sanctions, a catalyst calendar, crypto flows, Kalshi prediction markets, and market-wide wire headlines. These sources are grouped into the same three MCP servers.
- **Freshness classes:** because weekly (CFTC, EIA, jobless claims) and quarterly (GDP) series are now included, we add `weekly: 10` and `quarterly: 120` day limits alongside the original three.
- **Model interface:** the controller talks to any OpenAI-compatible endpoint. The reference deployment is Qwen3-8B on vLLM (Modal).
