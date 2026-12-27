# Evidence-Grounded Marketing Budget Agent

A HackerRank Orchestrate December 2026 project that converts marketing budget requests into evidence-backed allocation plans. It retrieves campaign history, checks eligibility and limits, inspects relevant creative, and validates spending deterministically.

> Challenge kickoff inputs are intentionally excluded. The source expects request CSVs, campaign briefs, eight SQLite databases, and referenced media under a local dataset/ folder. Supply authorized copies locally to run the full pipeline. No private request rows, traces, or scored output are included.

## Problem statement

Recommend which ads to fund, where to run them, and how to split a fixed budget. Each request specifies a primary objective, qualifying event, secondary metric constraint, evidence cutoff (as_of), and deadline. Recommendations must rely on available evidence, respect eligible markets and spend caps, and leave unsupported funds unallocated. The project also implements an evaluator for evidence use and decision constraints.

## Project overview

Two provider paths share retrieval, orchestration, creative inspection, usage accounting, and deterministic validation:

- code/main.py uses Google Gemini through the Google Gen AI SDK for text and multimodal planning.
- code/run_codex.py uses a locally authenticated Codex CLI with read-only ephemeral execution and strict JSON output.
- code/marketing_agent/ contains agent orchestration, provider planners, evidence repository, media inspector, models, usage ledger, and validation.
- code/evaluation/main.py checks output shape, evidence grounding, cutoff compliance, allocations, creative grounding, and comparison structure.
- code/tests/ contains unit and dataset integration tests.

No Semantic Kernel dependency or integration is present.

## Architecture and workflow

See architecture.md and workflow.md for Mermaid diagrams.

## Technology stack

Python 3.10+, SQLite via the standard library, google-genai for Gemini, Codex CLI for the Codex path, ffmpeg/ffprobe for video frames, and unittest.

## Eight campaign databases and retrieval

CampaignRepository opens each store in read-only mode, filters records by as_of, joins ads and deliveries through IDs, resolves scopes, distinguishes confirmed, pending, partial, unavailable, and measured-zero outcomes, and calculates rates from counts.

| File | Evidence role |
| --- | --- |
| ads.sqlite | Ad catalog, ownership, copy, CTA, media references |
| case_scopes.sqlite | Markets, audience, placement, eligibility, scope limits |
| delivery_report.sqlite | Historical deliveries, dates, spend |
| outcome_reports.sqlite | Qualifying outcomes and settlement state |
| secondary_reports.sqlite | Secondary metric numerator, denominator, status |
| ad_limits.sqlite | Ad-specific booking, spend, fulfillment limits |
| ab_tests.sqlite | Completed experiment arms and results |
| video_segment_metrics.sqlite | Video engagement and timestamps |

It also reads request CSVs and Markdown campaign briefs. Peer ads can be benchmarks but are not campaign-owned funding candidates.

## AI planning workflow

1. Parse a request and campaign brief.
2. Retrieve scopes, campaign ads, dated deliveries, outcome and secondary reports, limits, comparisons, and media references.
3. Inspect images or timestamped video frames when creative details matter; label catalog-only analysis as text-only.
4. Send a compact evidence pack to Gemini or Codex CLI for a structured plan.
5. Reconcile selected IDs and citations with retrieved evidence.
6. Validate deterministically and write output, traces, and usage artifacts.

## Deterministic validation

Code enforces hard constraints independently of model output: campaign ownership, scope eligibility, positive unique ad/scope allocations, budget and applicable caps, confirmed primary and secondary evidence, secondary limits, indivisible bookings, and supported net-value calculations. Unsupported spend remains unallocated. The evaluator reconciles output with retrieved evidence and checks no post-cutoff records were used.

## Evaluation methodology and actual results

The saved full-run report records 500 requests, 500 PASS, 0 WARN, 0 FAIL. Budget, eligible-placement, secondary-limit, evidence/citation, and as_of checks each passed 500/500. All 161 creative-intent cases were grounded; 177 cases had comparison output.

The selected result combined 224 historical Gemini decisions and 276 Codex-planned cases. It is a mixed-provider run, not 500 cases from one provider. Historical usage recorded 2,267,390 Gemini tokens and 8,630,953 Codex input plus output/reasoning tokens. Gemini summaries assumed free-tier pricing. Codex did not expose per-token cost or remaining allowance, so no comparable monetary total is claimed.

These are saved challenge-run results, not results reproduced from this sanitized copy. PASS indicates constraint compliance under the implemented checks, not guaranteed semantic optimality.

## Installation

Use Python 3.11+:

    py -3 -m venv .venv
    .\.venv\Scripts\Activate.ps1
    python -m pip install -r requirements.txt

For video inspection, install ffmpeg and ffprobe on PATH. Put authorized challenge inputs under dataset/, which is Git-ignored.

## Credentials

The Gemini runner reads GEMINI_API_KEY, falling back to GOOGLE_API_KEY. Optional settings: GEMINI_MODEL, GEMINI_VISION_MODEL, GEMINI_BILLING_TIER, GEMINI_MAX_RPM, GEMINI_MAX_RETRIES, and GEMINI_RETRY_PADDING_SECONDS. The program does not automatically load .env.

For a temporary PowerShell session:

    $env:GEMINI_API_KEY = 'your-key'
    $env:GEMINI_MODEL = 'gemini-3.1-flash-lite'

Do not commit keys. The Codex runner uses codex login and user-level saved CLI authentication. It refuses API-key environment variables and does not fall back to Gemini.

## Execution

With the challenge data present, one offline smoke request:

    python code\main.py --sample --limit 1 --offline --no-vision --output .\sample-run.csv --trace-path .\run-artifacts\trace.jsonl --usage-report .\run-artifacts\usage.md

Gemini AI planning:

    python code\main.py --sample --limit 1 --no-vision --output .\sample-run.csv --trace-path .\run-artifacts\trace.jsonl --usage-report .\run-artifacts\usage.md

Codex CLI planning:

    codex login
    python code\run_codex.py --start-index 0 --limit 1 --output .\sample-run.csv --trace-path .\run-artifacts\trace.jsonl --usage-report .\run-artifacts\usage.md

Evaluate with the exact matching requests and traces:

    python code\evaluation\main.py --requests .\path\to\matching_requests.csv --output .\sample-run.csv --traces .\run-artifacts\trace.jsonl --dataset-dir .\dataset --report .\run-artifacts\evaluation.md

Use fresh artifact paths. Runners refuse to overwrite existing outputs. See runner --help.

## Tests

    python -m unittest discover -s code\tests -p "test_*.py" -v

Dataset integration classes skip when dataset/ is absent. With authorized data, test_smoke.py verifies full retrieval, briefs, media references, cutoffs, comparisons, and planning constraints.