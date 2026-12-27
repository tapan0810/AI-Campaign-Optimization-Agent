::: {align="center"}
# 🚀 AI Campaign Optimization Agent

### Turning campaign data into explainable marketing decisions

**HackerRank Orchestrate --- December 2026**

[![Hackathon](https://img.shields.io/badge/Hackathon-HackerRank%20Orchestrate-2563EB?style=for-the-badge)](https://www.hackerrank.com/contests/hackerrank-orchestrate-december26/challenges/are-the-campaigns-working)
[![Global
Rank](https://img.shields.io/badge/Worldwide%20Rank-#341%20of%204%2C459-16A34A?style=for-the-badge)](#-hackathon-achievement)
[![Evaluation](https://img.shields.io/badge/Evaluator-500%2F500%20PASS-0F766E?style=for-the-badge)](#-hackathon-results)

**An AI-assisted campaign analysis and budget optimization system built
for the challenge *"Are the Campaigns Working?"***

[Explore the
repository](https://github.com/tapan0810/AI-Campaign-Optimization-Agent)
· [Architecture](architecture.md) · [Workflow](workflow.md)
:::

------------------------------------------------------------------------

## 🏆 Hackathon achievement

I'm proud to share that this project secured:

```{=html}
<table>
```
```{=html}
<tr>
```
```{=html}
<td align="center" width="33%">
```
```{=html}
<h1>
```
#341
```{=html}
</h1>
```
`<b>`{=html}Global rank`</b>`{=html}
```{=html}
</td>
```
```{=html}
<td align="center" width="33%">
```
```{=html}
<h1>
```
4,459
```{=html}
</h1>
```
`<b>`{=html}Worldwide participants`</b>`{=html}
```{=html}
</td>
```
```{=html}
<td align="center" width="33%">
```
```{=html}
<h1>
```
500/500
```{=html}
</h1>
```
`<b>`{=html}Evaluator PASS`</b>`{=html}
```{=html}
</td>
```
```{=html}
</tr>
```
```{=html}
</table>
```
This was more than a prompt-writing exercise. I approached the challenge
as an end-to-end engineering problem: retrieve the right information,
give an AI planner useful context, validate its proposals with
deterministic code, and produce structured decisions that can be
evaluated and traced.

## 🎯 The challenge

Marketing teams rarely make decisions from one dataset. Understanding
whether a campaign is working can require looking across advertising
records, delivery, outcomes, secondary metrics, budget limits,
experiments, and creative performance.

The challenge was to turn this fragmented information into useful
answers to questions such as:

-   Which campaigns and ads have evidence of performance?
-   How should a limited budget be allocated across eligible
    opportunities?
-   Are there campaign limits, spend caps, or booking constraints?
-   What does the available creative and performance evidence suggest?
-   Can each recommendation be traced to the information that supports
    it?

The objective was to build a workflow that produces **structured,
evidence-linked recommendations**, not just a conversational summary.

## 💡 What the system does

At a high level, the agent:

1.  Reads the campaign request and its decision-time cutoff.
2.  Retrieves relevant information from **eight SQLite data stores**.
3.  Builds a compact evidence context for the planner.
4.  Uses an AI planner to propose campaign allocations and
    recommendations.
5.  Runs deterministic checks against the proposal and retrieved
    evidence.
6.  Produces structured output with allocations, metrics, comparisons,
    creative recommendations, evidence references, and rationale.
7.  Evaluates the generated output and records trace information for
    review and recovery.

### Capability overview

  -----------------------------------------------------------------------
  Area                                Implementation
  ----------------------------------- -----------------------------------
  Campaign data access                Read-only, cutoff-aware retrieval
                                      from eight SQLite stores

  Planning                            Gemini and Codex planner paths
                                      using a shared planning contract

  Creative context                    Image/video inspection support
                                      through the media-inspection
                                      component

  Budget decisions                    Proposed allocations and
                                      unallocated-budget calculation

  Business constraints                Deterministic checks for
                                      eligibility, budgets, limits, and
                                      related rules

  Explainability                      Evidence references, comparisons,
                                      metrics, and written rationale

  Reliability                         Structured schemas, traces,
                                      evaluation, batching, and recovery
                                      utilities
  -----------------------------------------------------------------------

## 🏛️ Architecture: AI reasoning + deterministic control

A key design choice was to **separate probabilistic reasoning from
deterministic enforcement**.

The AI planner is responsible for interpreting context and proposing a
plan. It is not treated as the final authority on business rules. A
separate validation layer checks the proposal against retrieved evidence
and explicit constraints before the result proceeds.

``` mermaid
flowchart TD
    A["Campaign request + brief"] --> B["CampaignRepository"]
    C[("8 SQLite data stores")] --> B
    D["Image / video assets"] --> E["MediaInspector"]
    B --> F["Evidence context"]
    E --> F
    F --> G["AI planner"]
    G --> H["Structured campaign plan"]
    H --> I["MarketingBudgetAgent"]
    I --> J["Deterministic validation"]
    J --> K{"Validation outcome"}
    K -->|Accepted| L["Campaign output"]
    K -->|Rejected / recovery| M["Recovery workflow"]
    M --> G
    L --> N["Evaluator + trace review"]
```

### Why this separation matters

-   **AI planner:** handles contextual interpretation, comparisons, and
    recommendations.
-   **Campaign repository:** retrieves records and calculates/assembles
    relevant evidence under the request's cutoff.
-   **Media inspector:** provides visual context from supported image
    and video assets when creative details matter.
-   **Deterministic validation:** checks explicit business constraints
    and consistency conditions.
-   **Evaluator:** checks the produced output against the challenge's
    evaluation contract.

This architecture improves control and traceability. It does not, by
itself, prove that every recommendation is economically optimal; that
requires independent outcome-based validation.

## 🔍 Data retrieval and evidence handling

The application uses a `CampaignRepository` to access the challenge's
structured campaign data through **eight read-only SQLite stores**.

The retrieval workflow is designed around the decision context:

-   Read the campaign request and brief.
-   Identify relevant campaigns, scopes, ads, and report records.
-   Apply the `as_of` cutoff so evidence after the decision point is not
    used.
-   Assemble relevant outcome, delivery, secondary-metric, limit, and
    experiment information.
-   Pass a compact evidence package to the planner.
-   Preserve source identifiers so decisions can be traced to retrieved
    records.

The repository also distinguishes important evidence states such as
pending, unavailable, partial, and measured-zero outcomes. These states
should not be treated as interchangeable.

## 🧠 Planning and model integration

The project contains two planner paths behind a common application
workflow:

-   **Gemini planner:** integrates with the Gemini API using
    configuration supplied through the environment.
-   **Codex planner:** invokes the Codex CLI using its user-level
    authentication.

During the hackathon, I began with Gemini and later moved part of the
workflow to Codex. The final run contains **224 Gemini decisions and 276
Codex-planned cases**. Both were processed through the same output
contract and evaluator.

That common evaluation demonstrates output compliance, but it does not
prove that the two models make equivalent decisions. A controlled paired
evaluation on identical cases would be needed to measure that.

### Structured planning

The planner is expected to return a structured campaign plan aligned
with the JSON schema in `code/schemas/`. This makes it possible for the
application to parse, validate, and process the proposal instead of
relying on free-form text.

## 🛡️ Deterministic validation

The planner proposes; the application validates.

The validation layer checks the generated plan against retrieved
evidence and business constraints, including:

-   Campaign and ad eligibility.
-   Available budget and allocation limits.
-   Spend caps and secondary constraints.
-   Evidence availability and source references.
-   Metric and economic consistency.
-   Booking and indivisible-allocation rules where applicable.

Invalid or unsupported proposals can be rejected or sent through the
recovery workflow rather than being accepted simply because the LLM
produced plausible text.

## 📊 Hackathon results

The final submission run was evaluated across 500 cases:

  Result            Count
  ------------- ---------
  PASS            **500**
  WARN              **0**
  FAIL              **0**
  Total cases     **500**

Additional integrity checks recorded:

-   500 unique case IDs in the final output.
-   500 CSV rows matched to their corresponding trace records.

The public copy also includes the local test suite. In the prepared
environment, it reported **62 tests: 45 passed and 17 skipped**. The
skipped tests require the original challenge dataset, which is
intentionally not included in this public repository.

### Interpreting the result responsibly

The 500/500 result means the final outputs passed the challenge
evaluator's checks. It should not be read as proof that:

-   Every budget split was the globally optimal business decision.
-   Retrieval always ranked the best possible report first.
-   Gemini and Codex produced statistically equivalent recommendations.
-   The recommendations have already improved outcomes for a live
    marketing team.

The 37-case reference calibration was a limited diagnostic, not a full
independent benchmark of all 500 final cases. I see historical
backtesting against held-out outcomes as the next major validation
milestone.

## 🧰 Technology used

  -----------------------------------------------------------------------
  Technology                          Role
  ----------------------------------- -----------------------------------
  **Python**                          Core application, orchestration,
                                      validation, evaluation, and
                                      utilities

  **SQLite**                          Structured, read-only campaign data
                                      retrieval

  **Google Gemini**                   Initial AI planner / development
                                      workflow

  **OpenAI Codex CLI**                Codex planner path and AI-assisted
                                      engineering workflow

  **JSON Schema**                     Structured campaign-plan contract

  **unittest**                        Automated test suite

  **Mermaid**                         Architecture and workflow
                                      documentation
  -----------------------------------------------------------------------

## 📁 Repository layout

``` text
AI-Campaign-Optimization-Agent/
│
├── code/
│   ├── marketing_agent/
│   │   ├── agent.py
│   │   ├── planner.py
│   │   ├── gemini_gateway.py
│   │   ├── codex_planner.py
│   │   ├── repository.py
│   │   ├── media_inspector.py
│   │   ├── validation.py
│   │   ├── models.py
│   │   └── usage.py
│   │
│   ├── evaluation/
│   ├── schemas/
│   ├── tests/
│   ├── main.py
│   ├── run_codex.py
│   ├── select_cases.py
│   ├── split_requests.py
│   ├── merge_batches.py
│   └── recover_batch_traces.py
│
├── examples/
│   └── sample_output.csv
├── architecture.md
├── workflow.md
├── requirements.txt
├── .env.example
├── .gitignore
└── AUDIT_MANIFEST.md
```

The repository is a sanitized public copy. The original challenge
datasets, private databases, session traces, generated submission
archives, and intermediate run artifacts are intentionally excluded. See
[`AUDIT_MANIFEST.md`](AUDIT_MANIFEST.md) for the detailed
inclusion/exclusion inventory.

## 🚀 Getting started

### Prerequisites

-   Python **3.11 or later**
-   Git
-   Codex CLI for the Codex planner path
-   A Gemini API key for the Gemini planner path

### 1. Clone the repository

``` bash
git clone https://github.com/tapan0810/AI-Campaign-Optimization-Agent.git
cd AI-Campaign-Optimization-Agent
```

### 2. Create a virtual environment

**Windows PowerShell**

``` powershell
py -3.11 -m venv .venv
.venv\Scripts\Activate.ps1
```

**macOS / Linux**

``` bash
python3.11 -m venv .venv
source .venv/bin/activate
```

### 3. Install Python dependencies

``` bash
python -m pip install --upgrade pip
pip install -r requirements.txt
```

The root `requirements.txt` contains the optional Gemini SDK dependency.
The Codex planner uses the separately installed Codex CLI.

### 4. Configure credentials

Copy `.env.example` to `.env` and set only the values required for the
planner path you intend to run.

For example, the Gemini path reads its API key from `GEMINI_API_KEY`.
The Codex path uses Codex CLI's own login and user-level authentication.

**Never commit `.env`, API keys, or credentials.**

### 5. Inspect the available command-line options

From the repository root:

``` bash
python code/run_codex.py --help
python code/main.py --help
python code/evaluation/main.py --help
```

The application requires the corresponding challenge input files and
data stores at runtime. Those challenge-provided datasets are not
distributed in this public repository, so a complete 500-case run cannot
be reproduced from this checkout alone.

### 6. Run the available tests

``` bash
python -m unittest discover -s code/tests -v
```

Dataset-dependent tests may be skipped when the original challenge data
is absent.

## 🔐 Security and responsible use

-   SQLite access is read-only in the application workflow.
-   The Codex planner is run with restricted execution settings.
-   Credentials are supplied through environment configuration or the
    Codex CLI's user-level authentication.
-   Challenge datasets and private execution traces are not included in
    this public copy.
-   Generated allocations are recommendations and should receive human
    review before any real budget is committed.

## 🧭 What I would improve next

The hackathon helped me identify the difference between a technically
compliant output and a demonstrably good business decision. The next
iteration should focus on:

1.  **Independent historical backtesting** --- evaluate recommendations
    against held-out campaign outcomes.
2.  **Baseline comparisons** --- compare with equal-budget and
    past-performance allocation strategies.
3.  **Retrieval relevance testing** --- create labelled relevance cases
    and measure Precision@K, Recall@K, and NDCG@K.
4.  **Structured data contracts** --- replace fragile keyword/regex
    judgments with explicit structured fields wherever possible.
5.  **Planner consistency** --- standardize on one planner or run
    controlled paired tests across models.
6.  **Financial precision** --- use decimal or integer-cent arithmetic
    with an explicit rounding policy.

## 🙌 Key takeaway

My biggest learning from Orchestrate was that a useful AI agent is much
more than an LLM call. The quality of the system depends on the complete
engineering around the model: reliable data retrieval, context
construction, structured planning, deterministic controls, traceability,
recovery, and meaningful evaluation.

This project is my exploration of that end-to-end approach---and a
foundation for the next step: proving recommendation quality through
independent backtesting and real-world feedback.

## 👨‍💻 Author

**Tapan Ray**\
Software Engineer \| .NET \| Azure \| AI Engineering

-   GitHub: [@tapan0810](https://github.com/tapan0810)
-   Project repository:
    [AI-Campaign-Optimization-Agent](https://github.com/tapan0810/AI-Campaign-Optimization-Agent)

------------------------------------------------------------------------

::: {align="center"}
**Built for HackerRank Orchestrate --- December 2026**

### 🌍 Global Rank #341 / 4,459 participants

If this project helps you understand agentic workflows, feel free to ⭐
the repository.
:::
