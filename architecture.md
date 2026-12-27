# Architecture

```mermaid
flowchart LR
    Input[Request CSV and campaign briefs]
    Stores[(Eight read-only SQLite stores)]
    Assets[Local images and videos]
    Repo[CampaignRepository]
    Planner[Gemini planner or CodexPlanner]
    Inspector[MediaInspector]
    Agent[MarketingBudgetAgent]
    Gate[Deterministic validation]
    CSV[Allocation CSV]
    Trace[Per-case traces and usage]
    Eval[Independent evaluator]
    Input --> Repo
    Stores --> Repo
    Repo --> Agent
    Repo --> Planner
    Assets --> Inspector
    Inspector --> Planner
    Planner --> Agent
    Agent --> Gate
    Gate --> CSV
    Planner --> Trace
    CSV --> Eval
    Trace --> Eval
    Repo --> Eval
```

## Components

- Input layer: requests and briefs define objective, event, budget, deadline, and evidence cutoff.
- CampaignRepository: read-only SQLite access, cutoff-aware joins, and metric calculation.
- MediaInspector: inspects image/video and distinguishes catalog copy from visual evidence.
- Planners: Gemini and Codex implementations return structured plans under shared rules.
- MarketingBudgetAgent: coordinates retrieval/planning, resolves selections to evidence, and creates output rows/traces.
- Deterministic validation: checks evidence, eligibility, limits, budget, secondary metrics, booking rules, and economics.
- Evaluator: reconciles output and claims with request and retrieval traces.

SQLite data is read-only. Model output is treated as a proposal. Gemini credentials come from process environment; Codex uses user-level CLI authentication.