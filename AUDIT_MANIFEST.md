# Copy audit manifest

Assembled from the checkout at audit time. No Git repository was initialized.

## Included files

- AUDIT_MANIFEST.md (this file)
- .env.example
- .gitignore
- architecture.md
- code/evaluation/main.py
- code/evaluation/README.md
- code/evaluation/results_summary.md
- code/main.py
- code/marketing_agent/__init__.py
- code/marketing_agent/agent.py
- code/marketing_agent/codex_planner.py
- code/marketing_agent/gemini_gateway.py
- code/marketing_agent/media_inspector.py
- code/marketing_agent/models.py
- code/marketing_agent/planner.py
- code/marketing_agent/repository.py
- code/marketing_agent/usage.py
- code/marketing_agent/validation.py
- code/merge_batches.py
- code/recover_batch_traces.py
- code/replace_case_runs.py
- code/run_codex.py
- code/schemas/campaign_plan.schema.json
- code/select_cases.py
- code/split_requests.py
- code/tests/test_codex_planner.py
- code/tests/test_evaluation_contract.py
- code/tests/test_gemini_gateway.py
- code/tests/test_main_output_safety.py
- code/tests/test_media_inspector.py
- code/tests/test_merge_batches_safety.py
- code/tests/test_recover_batch_traces.py
- code/tests/test_smoke.py
- examples/sample_output.csv
- README.md
- requirements.txt
- workflow.md

## Excluded material

Each listed directory excludes every descendant file.

- .git/ — repository metadata and objects.
- .venv/ — local Python runtime and installed packages.
- dataset/ — all 131 kickoff files: request CSVs, sample requests/output, 30 campaign briefs, eight SQLite databases, and media.
- submission-stage/ — staged submission copy and artifacts.
- agent-trace/ and agent-trace.zip — private coding-session traces.
- chat_transcript.zip and code.zip — generated archives.
- code/traces/ — scored and intermediate traces, run summaries, and recovery manifests.
- code/runtime_batches/ — private batch request CSVs.
- code/evaluation/evaluation*.md, usage*.md, progress*.md, sample_calibration.md, and creative_warning_retry* — detailed or intermediate evaluation and usage artifacts. Only evaluator source and a sanitized summary were retained.
- Root output*.csv, creative_warning_retry.csv, sample-output.csv, and sample-smoke.csv — scored or intermediate outputs.
- Root batch_02_recovery_manifest*.json — recovery manifests.
- log.txt — private append-only development transcript.
- AGENTS.md, SUBMISSION.md, agent_trace_instructions.md, problem_statement.md, and the original root and code README files — challenge/submission instructions or superseded docs; public documentation was rewritten.
- code/.env.example — replaced by a sanitized root .env.example.
- code/requirements.txt — replaced by a verified root requirements file.
- Other non-Python and non-schema files under code/ — intermediate reports and documentation not required by the runtime.

The retained test file code/tests/test_smoke.py has two class-level skip guards added in this public copy. They skip dataset-dependent classes when the omitted dataset/ads.sqlite is absent; the original checkout was not modified.
