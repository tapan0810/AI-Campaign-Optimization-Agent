# Workflow

```mermaid
sequenceDiagram
    actor User
    participant Runner as Gemini or Codex runner
    participant Repo as CampaignRepository
    participant DB as Eight SQLite stores
    participant Media as MediaInspector
    participant Model as Gemini API or Codex CLI
    participant Gate as Deterministic validation
    participant Eval as Evaluator
    User->>Runner: Request batch and artifact paths
    Runner->>Repo: Load request and brief
    Repo->>DB: Read eligible scopes, ads, delivery and report evidence
    DB-->>Repo: Cutoff-filtered records and IDs
    Repo-->>Runner: Compact evidence pack
    opt Creative detail can affect decision
        Runner->>Media: Inspect image, video, or copy
        Media-->>Runner: Grounded details and source IDs
    end
    Runner->>Model: Request, evidence, comparisons, creative context
    Model-->>Runner: Structured plan
    Runner->>Gate: Plan plus retrieved evidence
    Gate-->>Runner: Validated allocation or rejection
    Runner->>Runner: Write output, trace, and usage
    User->>Eval: Output, matching requests, and traces
    Eval->>Repo: Reconcile claims with retrieved evidence
    Eval-->>User: PASS, WARN, or FAIL report
```

## Decision rules

- Use only reports available by as_of.
- Distinguish pending, unavailable, partial, and measured-zero outcomes.
- Fund only campaign-owned ads in eligible scopes with confirmed primary and secondary evidence.
- Respect budgets, secondary limits, spend caps, and indivisible bookings.
- Cite source IDs and leave unsupported funds unallocated.
- Treat completed comparisons as evidence and proposed tests as future plans.