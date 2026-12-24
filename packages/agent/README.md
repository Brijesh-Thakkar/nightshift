# packages/agent

- **Purpose:** the agent loop, hypothesis ledger, verifier, LLM gateway and versioned prompts.
- **May depend on:** `packages/core` and `packages/telemetry`.
- **Import boundary:** it cannot import `apps/executor` or `lab/faults`.
- **Must never contain:** write credentials, a shell, `kubectl`, raw SQL, a general HTTP tool, or incident labels.

## Parts

| Module | What it does |
|---|---|
| `gateway/` | The only code that talks to a model: Claude, Gemini and a scripted fake, with prices, recordings and a fixed address for each provider |
| `budget.py` | Every limit of PRD section 6.3, reserved before a call |
| `method.py` | What a system is told and allowed. The baselines B3 and B4 use it too. |
| `loop.py` | `investigate`: triage, tools, ledger, answer, checks |
| `ledger.py` | The hypotheses, and what must be done before an answer is taken |
| `verifier.py` | Checks each claim against the telemetry, without an LLM |
| `reader.py` | The second reader, which can only take away |
| `store.py`, `steps.py` | Saves each step, and continues after a crash |
| `prompts/` | Fixed texts. Their hash is in every result. |

From `packages/telemetry` it may import only `answer`, `toolbox` and `triage`. [ADR 0010](../../docs/adr/0010-agent.md) has the reasons.

The model is chosen in the environment with `NIGHTSHIFT_LLM_MODEL` and `NIGHTSHIFT_LLM_EFFORT`. The key is read from `GEMINI_API_KEY` or `ANTHROPIC_API_KEY`, and from nowhere else. Without a choice the model is `gemini-3.5-flash-lite`, which has a free tier. Nothing needs the key for Claude.
