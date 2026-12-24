# 0010: The agent, its gateway, and B3 and B4

**Status:** accepted, 24 December 2026

## Context

PRD sections 6.1 to 6.7 describe one agent with a ledger, a verifier and a second reader, and section 8.3 describes two baselines with an LLM. The requirements are AGT-10, AGT-12, LLM-02, LLM-03, SEC-11 and SEC-17.

There is no API key yet. **No real model was ever called, and there is no result.** Everything was tested with scripted answers and made-up incidents.

## Decision

- **One loop for all systems.** NightShift, its ablations, B3 and B4 are `Method` values that switch parts on or off. So they share the model, tools, limits, retries and answer format. The ablations are `nightshift-no-hint` and `nightshift-no-check`.
- **Live data only in tool results.** Prompts are fixed files without blanks. What our own code looks up first, such as triage, is shown as the result of a tool that we called for the model.
- **The conversation only grows.** A cut-off or malformed reply is left out, and a short notice follows. Blocks of the model go back exactly as they came.
- **Reserve, then call.** Before a call, the budget sets aside the longest possible prompt and answer at the highest price. If they don't fit, the call isn't made. Tool calls of one turn are reserved together, all or none. Room for the second reader is kept until it runs.
- **A journal instead of saved state.** Calls, tools, checks and waits are written down before the next step. A restarted run goes through the same code and takes those from the journal. The journal has a hash of the prompts, tools, model, limits and incident, and refuses to continue with others.
- **Outbound hosts are constants.** The SDKs get an HTTP client that refuses any other address, redirects, proxies and addresses from the environment.
- **The second reader can't name a cause.** Its answer has no field for one, and the code only lowers confidences or empties the answer.

## How an answer is checked

First the ledger: three hypotheses that differ in component or type, the change log from before the onset without a filter, and one query that could have disproved the favourite. Such a query ran after the hypothesis was written down, measured that component between onset and alert, and answered `anomaly` or `no_anomaly`. For a store, a direct caller counts too. A refusal here isn't a failed verification.

Then the verifier, without an LLM:

| Verdict | Rules |
|---|---|
| All | Each cited ID exists, and its query gives the same result again |
| `fault` | Each cause cites evidence, was abnormal, and is claimed to begin within the recording and at most one scrape interval after what was measured. Each step links two components with a seen call or a dependency from PRD section 5.1, in **either direction**. Both ends were abnormal, and the first not later than the second. All paths start at a cause and end at the service that raised the alert. |
| `no_fault` | It cites a normal result from after the onset, and **nothing failed**: no failed calls, error bursts, pod trouble or silence. Higher or slower metrics alone are allowed, because a busy hour causes them too. |
| `insufficient_evidence` | It says what is missing. It is never refused for being too careful. |

After a second failure the answer is kept as `low confidence, not verified`. Its confidences are cut to 0.3 at most, the reasons go into its `unknowns`, the second reader is skipped, and the report counts these runs.

## Choices that the PRD leaves open

| Topic | Choice |
|---|---|
| Prompts | Inside the Python packages, so a deployed worker has them. PRD section 4.5 shows `packages/agent/prompts/`. |
| Relations `runs_on` and `configured_by` | Refused in a path, because nodes and changes aren't components. They are cited as evidence. |
| Retries | Three tries, with waits of 2 and 8 seconds or what the provider asks for. If retries use up the budget, the run is a `provider_error`. |
| Crash during a call | Nobody knows if it was charged, so it counts in full and is asked again |
| Time while the process is down | Doesn't count towards the five minutes |
| Tool calls | Ledger updates, the submission and the queries of triage count towards the 40 |
| Second reader fails | The answer stays, and is marked `unavailable`. If the provider is down, the run is a `provider_error`. |
| Total budget of an evaluation | It doesn't start if all runs at $0.10 could pass `--max-usd`. A half-finished evaluation can't be scored. |
| B3's summary | The results of fixed queries with the same tools, up to 50,000 estimated tokens |
| B4 | The same rules for evidence and answers in its prompt. It isn't told about parts that it lacks. |

## What changed since PRD Appendix B

Checked on 24 December 2026. All points still hold for Haiku 5.5. New or different:

- **Thinking and effort:** adaptive thinking is on by default, with `medium` effort. Opus 5.6 refuses to turn it off, and refuses a forced tool choice.
- **Sampling settings:** from API version 2026-10-21, any use of them is an error, not only other values than the default.
- **Strict tools** don't allow number ranges, list lengths or free keys. The code removes those from the schema it sends, and checks them itself afterwards.
- **New stop reasons:** `model_context_window_exceeded`, `pause_turn`, `server_timeout` and, on later models, `schema_enforcement_failed`. An unknown one counts as unusable, and none of its tools run.
- **History:** thinking blocks are now tied to the account and to the unchanged conversation. Their text is empty by default.
- **Notices** in the middle of a conversation can be `system` messages.
- **Writing to the cache** costs $0.125 for a million tokens on Haiku. The PRD doesn't list it, and the budget uses it as the worst case.
- **Google's documentation** moved to `aistudio.google.com`. It calls `generateContent` legacy but supported. We use it because the whole conversation stays on our side.

## Alternatives rejected

- **An agent framework or the SDK's tool runner:** they own the loop, which is where our limits and the journal have to be.
- **Checking the budget after each call:** the last call could pass the limit.
- **Saving only the conversation:** it can't show if a call was open when the process died.
- **An LLM as verifier:** it could be talked into something, and it can't prove that a result exists.

## Consequences and limits

- **Not tested against a real API:** strict schemas, the tool call that we make for the model, Gemini's placeholder for its signature, and cache hits. The first run with a key has to check them.
- **The verifier can't see meaning.** A real but unrelated result passes, and so does a wrong cause with a plausible path. The second reader looks for that, and it is an LLM.
- **A wrong onset estimate** affects the rules about time. A component that shows its trouble only after its effect is refused, even if it is the cause.
- **Failed calls exclude `no_fault`.** A burst of ordinary errors in a harmless incident would make a right answer unverified. Dev incidents will show if this happens.
- **Token counts before a call are estimates** with a margin. If a provider reports more than was reserved, the run ends, but that call was already made.
- **Opus 5.6 as a second model** doesn't fit into $0.10 for a whole run at its price. Its limit needs a decision.
- **Prices are list prices,** checked by hand. The cost of Gemini's free tier is recorded as if it were paid.
- **Partly met:** AGT-10, because the Postgres version of the store comes with the worker. SEC-17, because only the hosts of the LLM APIs exist so far.
- **Not started:** AGT-11 (lease), LLM-04 (reservation in the database) and the red-team suite.
