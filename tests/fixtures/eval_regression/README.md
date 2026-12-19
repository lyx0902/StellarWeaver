# Frozen Evaluation Behavior Baselines (P2.1)

This directory holds reviewed, offline behavioral baselines across three layers for the five real evaluation configurations:

| Layer | Files | Coverage |
| :--- | :--- | :--- |
| **Config (5)** | `tb41_fast19.json`, `tb41_shared_shadow.json`, `tb41_shared_active.json`, `swe_baseline.json`, `swe_full.json` | Effective model/timeout/stream settings, `ExecutionConfig`, tool names/order/Schema SHA-256, System Prompt / reminder / Critic template SHA-256, all active Harness flags & effective numeric parameters, context/limits/retry settings, and Web-isolation invariants. |
| **Wire (5)** | `wire/tb41_fast19.json`, `wire/tb41_shared_shadow.json`, `wire/tb41_shared_active.json`, `wire/swe_baseline.json`, `wire/swe_full.json` | Full normalized outbound DeepSeek `stream=True` HTTP request sequences captured from REAL `StellarWeaverHarborAgent.run()` and REAL `swebench.solve_task()` (with real frozen `policy.json` grants, dynamic `task_evidence`/`budget_guidance`, completion reminders, and Critic handoffs). |
| **Compaction (1)** | `context_compaction.json` | Exact `cd1ca7c` 20-group compaction outcome (`355,533 -> 234,673`, retained tool IDs `7..19`, `projection_sha256`) plus real-profile (`tb41_fast19`, `swe_baseline`, `swe_full`) `ContextManager.build()` threshold-crossing outcomes. |

## Layered Comparison Contract

- **Strong Behavior Contract**: every enabled Harness switch and every active numeric/enum parameter (including `fresh_context_critic_stall_rounds`, `stream_repetition_max_retries`, SWE exploration caps, `request_timeout_seconds`, `effective_stream`, and `ExecutionConfig`) is unconditionally frozen — never hidden just because it currently matches a default value.
- **No False-Positive Fatigue on Future Web Flags**: adding a new Web-only boolean field to `HarnessConfig` that defaults to `False` in evaluation configs will NOT break `harness_active`, while enabling any switch, changing any active threshold, altering a tool schema/prompt/wire message, or leaking a forbidden tool fails immediately with a field-by-field diff.
- **Provenance Metadata**: every baseline records full 40-char `source_commit`, `eval_source_dirty`, runtime `environment_versions`, UTC timestamp, and audit `--reason`.

## Running & Refreshing

Run the offline evaluation regression suite (strictly read-only, zero API calls):

```powershell
uv run pytest -m eval_regression -q
```

Preview baseline diff across all 11 baseline files without modifying disk (exit 1 on drift):

```powershell
uv run python tests/fixtures/eval_regression/refresh_baselines.py
```

Only when an evaluation behavior change is **intentional and reviewed**, refresh baselines explicitly with an audit reason and inspect `git diff`:

```powershell
uv run python tests/fixtures/eval_regression/refresh_baselines.py --update-baselines --reason "<why eval behavior changed>"
```
