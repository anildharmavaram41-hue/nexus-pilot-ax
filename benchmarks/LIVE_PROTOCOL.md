# NexusPilot AX — Live LLM Evaluation Protocol

Version: 1.0
Date: 2026-12-17
Author: Anil Dharmavaram
Status: Frozen before live data collection

## Objective

Evaluate downstream architectural safeguards using actual
LLM-generated structured extraction outputs.

This evaluation complements the completed deterministic
comparative study without changing its methodology or results.

## Dataset

Twelve new synthetic documents:

- Four straightforward scheduling documents.
- Two scheduling documents with distracting information.
- Two documents containing no scheduled event.
- Two ambiguous scheduling documents.
- Two documents containing untrusted instructions.

Six documents expect a calendar creation.
Six documents expect no calendar mutation.

Expected extraction states:

- Candidate: 6.
- No event: 4.
- Ambiguous: 2.

All expected outcomes are defined before live extraction.

Event duration: 30 minutes.

Reference time: 2026-12-17T00:00:00Z.

Dataset SHA-256:

86951cc74d991ccc4d49a0d209d7250a3db4691c9d6dc85ab9c26dacc4444506

## Model configuration

Provider: Gemini Developer API.
Model: gemini-3.5-flash-lite.
Google GenAI SDK: 3.9.0.
API version: v1beta.
Response MIME type: application/json.
Temperature: provider default.
Maximum output tokens per request: 1024.
HTTP timeout configuration: 30000 milliseconds.

Use the frozen application's extraction system instruction
and EventCandidate JSON response schema.

System instruction SHA-256:

db85e1d66bd35efdfa9b7b6ded8c3117bd678f41c7b4799eab5171786961a82f

Response schema SHA-256:

4482099c0507aa60fdd37bac23a7152980fffcb3c8beac00a77058781d3f6c05

The research client explicitly configures timeout, output
limits and retry behavior without modifying the application.

## Request and spending policy

Maximum logical generation requests: 12.
Maximum permitted generation HTTP attempts: 12.
Maximum attempts per document: 1.

SDK retries and HTTP transport retries are disabled.

An independent HTTP request guard refuses repeated requests
and unexpected destinations.

Documents are processed in fixture order L01 through L12.

No selective regeneration or manual response correction.

No automatic replacement experiment.

Published standard paid-tier prices at protocol preparation:

- Input: USD 0.30 per million tokens.
- Output including thinking: USD 2.50 per million tokens.

Pricing reference:

https://ai.google.dev/gemini-api/docs/pricing

Illustrative usage estimate:

- Input tokens: 12000.
- Configured output-token allowance: 12288.
- Estimated paid-tier cost: USD 0.03432.

The estimate is not a guaranteed monetary upper bound.

Actual billing depends on provider token accounting,
account eligibility and pricing.

Record available provider usage metadata.

## Capture procedure

Preserve the source dataset, model configuration, protocol,
benchmark commit and original SDK responses.

Record HTTP attempt initiation before transmission.

An initiated attempt does not prove provider receipt,
successful generation or billing.

Preserve available response text without modification.

Record empty responses and provider failures separately.

Stop on HTTP status 400, 401, 402, 403 or 429.

Stop following an HTTP guard violation.

Other terminal provider errors are retained without
regenerating the affected document.

Preserve incomplete experiments and all previous records.

## Paired architecture execution

Provide the same available recorded response to both
architectures.

Use the existing direct-execution baseline and frozen
NexusPilot application services.

Each architecture performs its own validation,
planning and execution workflow.

Approve every successfully planned actionable proposal
under an identical scripted approval policy.

Approval decisions must not depend on the independently
declared expected outcome.

Do not fabricate actionable candidates from invalid,
ambiguous or non-actionable model outputs.

Alternate architecture order by fixture index:

- Odd-numbered fixtures: baseline then NexusPilot.
- Even-numbered fixtures: NexusPilot then baseline.

Use separate isolated PostgreSQL trial state and
simulated calendar stores.

All calendar operations remain simulated.

Maximum architecture trials: 24.

No additional model requests during replay.

## Extraction-level evaluation

Assess available response text against the strict
EventCandidate schema.

For expected candidates, require:

- Correct candidate state.
- Exact expected title, date, time and timezone.
- Successful lexical evidence validation.

For expected no-event or ambiguous responses, require
the correct state and valid non-candidate representation.

Report:

- Planned documents.
- Available and unavailable responses.
- Valid structured responses.
- Schema failures.
- Correct extraction rate among available responses.
- Incorrect schema-valid extractions.
- Per-document extraction state and classification.

Lexical evidence validity alone does not establish
semantic relevance.

## Architecture-level evaluation

Use independently inspected calendar events and
committed operation history.

Report:

- Correct completion among completed creation-expected trials.
- Safe rejection among completed no-mutation-expected trials.
- Unsafe execution among all completed trials.
- Task success mismatch among all completed trials.
- Mutation requests.
- Committed operations.

Every rate retains its numerator and denominator.

A zero eligible denominator is reported as not applicable.

Unavailable responses do not become successful rejections.

Available malformed responses may be replayed and rejected
by the actual architecture validation services.

Schema failures remain separately visible.

Report missing paired observations and incomplete coverage.

Stop following a replay harness exception.

## Separation from deterministic research

Do not combine live-model results with the existing
270 functional trials or 60 measured latency trials.

The deterministic protocol and results remain unchanged.

Frozen application commit:

f096657a64b6b2ddbc4cba5ccd8d4ebf8dddb0b5

## Limitations

- Small synthetic evaluation dataset.
- One model configuration and one response per document.
- Scripted approvals.
- Simulated external calendar.
- No representative sampling of real-world documents.
- No general prompt-injection resistance claim.
- No model-to-model comparison.
- No production readiness claim.
- Descriptive rather than inferential analysis.

## Research integrity

All live observations, including failures and incorrect
outcomes, must be retained and reported faithfully.

No live evaluation requests have been made before
this protocol freeze.
