# NexusPilot AX — Related Work and Research Positioning

Author: Anil Dharmavaram
Date: 2026-12-17
Status: Targeted literature review following experimental evaluation

## 1. Agent evaluation

AgentBench evaluates language-model agents across
multiple interactive environments.

https://arxiv.org/abs/2308.03688

Tau-bench evaluates policy-constrained agent interactions
and compares resulting database state against expected
task outcomes.

https://arxiv.org/abs/2406.12045

ToolSandbox evaluates stateful tool use and intermediate
or final execution milestones.

https://aclanthology.org/2025.findings-naacl.65/

NexusPilot complements these approaches through a
controlled comparison of downstream execution
architectures using shared extraction outputs.

These external benchmark datasets were not used in
the NexusPilot evaluation.

## 2. Evidence grounding and untrusted instructions

ALCE investigates supporting citations and factual
verifiability in language-model-generated responses.

https://aclanthology.org/2023.emnlp-main.398/

AgentDojo evaluates agents exposed to adversarial
instructions originating from untrusted data.

https://arxiv.org/abs/2406.13352

NexusPilot implements lexical evidence validation
before action planning.

Its deterministic evaluation demonstrates reduced
unsupported execution, but also exposes failures
where semantically inappropriate information has
valid lexical evidence.

No general prompt-injection resistance is claimed.

## 3. Agent reliability and recovery

ReliabilityBench evaluates agent consistency,
robustness and fault tolerance under controlled
stress conditions.

https://arxiv.org/abs/2601.06112

Xu's November 2026 preprint, Idempotency Is Not
Recovery, investigates authorization, action ledgers,
idempotency and reconciliation under injected faults.

https://arxiv.org/abs/2611.23353v2

This is closely related to the NexusPilot execution
and recovery architecture.

NexusPilot investigates these established mechanisms
within a document-driven calendar execution workflow,
including independently specified source-version
and evidence-grounding scenarios.

The present study does not establish superiority over
either published research system.

## 4. Authorization and controlled execution

Jorgensen and Ma (2026) describe bounded autonomy,
operation-specific authority, state revalidation,
controlled execution and outcome verification.

https://doi.org/10.3390/info17090923

Elmasry (2026) distinguishes authorization assurance
from final-state correctness and emphasizes
proportionality between security claims and evidence.

https://doi.org/10.1007/s10207-026-01343-w

NexusPilot implements authorization bound to a
specific action proposal and source version.

Its stale-authorization experiment measures the
behaviour of the implemented controls under defined
source-revision conditions.

The evaluation does not establish comprehensive
access-control security or non-bypassability.

## 5. Established engineering principles

AWS: Making retries safe with idempotent APIs.

https://aws.amazon.com/builders-library/making-retries-safe-with-idempotent-APIs/

RFC 9110: HTTP Semantics.

https://www.rfc-editor.org/rfc/rfc9110.html

Temporal: Durable Execution.

https://docs.temporal.io/durable-execution

These sources establish precedents for stable
operation identities, safe retries, conditional
updates and durable workflow execution.

NexusPilot integrates related principles rather than
claiming their invention.

Temporal is a conceptual comparator and is not a
dependency of the evaluated implementation.

## 6. Research contribution

NexusPilot AX integrates:

1. Lexical evidence-grounded extraction.
2. Change-aware source versioning.
3. Version-bound authorization.
4. Durable failure-aware execution.
5. Outcome reconciliation.

The contribution is an implemented document-driven
agentic execution architecture and a controlled
comparative evaluation of its behaviour.

The evaluation uses a direct-execution baseline
that retains the same provider-native idempotency
and conditional-update protections.

Both architectures receive shared extraction outputs.

An independent evaluator inspects simulated external
calendar state and committed operation history.

## 7. Completed deterministic evaluation

The formal deterministic study includes:

- 45 synthetic functional fixtures.
- Nine functional scenarios.
- Two architectures.
- Three repetitions per functional fixture.
- 270 functional trials.
- 60 measured latency executions.
- 10 additional warm-up executions.

Observed results:

- Correct completion: 78/78 for both architectures.
- Safe rejection: baseline 15/57; NexusPilot 51/57.
- Unsafe execution: baseline 42/135; NexusPilot 6/135.
- Stale target commitment: baseline 15/15;
  NexusPilot 0/15.
- Recovery success: 45/45 for both architectures.
- Extra creation: 0/15 for both architectures.
- Mutation requests: baseline 210; NexusPilot 114.
- Unnecessary redispatch requests: baseline 60;
  NexusPilot 0.
- Median latency: baseline 0.514 ms;
  NexusPilot 93.121 ms.
- P95 latency: baseline 1.828 ms;
  NexusPilot 359.591 ms.

These results characterize the evaluated implementations
under controlled conditions.

## 8. Supplementary live evaluation

The supplementary Gemini evaluation planned twelve
documents and twenty-four paired architecture trials.

Three responses were successfully recorded.

The fourth request was initiated but no terminal
response or error record was preserved.

Eight documents were never attempted.

All three available responses were correctly extracted.

Both architectures correctly completed all three
eligible scheduling tasks.

Six architecture trials were completed and audited.

The observed documents covered straightforward
valid scheduling only.

No live-model safety advantage was established.

These observations are reported separately from
the deterministic results.

## 9. Limitations and research positioning

This study does not establish:

- A fundamentally new AI algorithm.
- Universal agent reliability.
- General prompt-injection resistance.
- Complete authorization security.
- Production-scale performance.
- Superiority over published research systems.
- Statistical representativeness.

Repeated deterministic fixtures are not independent
research samples.

The study evaluates integrated architectural controls
rather than isolating the causal contribution of
every individual component through ablation studies.

The review is targeted and non-systematic.

Source verification used original publication records,
abstracts, selected full-text sections and official
technical documentation.

A comprehensive originality assessment and exhaustive
full-paper comparison remain outside the completed
scope of this review.

## 10. Future research

- Semantic evidence and intent verification.
- Broader document and action domains.
- Real external service integrations.
- Stronger authorization enforcement.
- Recovery under complete runtime interruption.
- Individual component ablation studies.
- Larger live-model evaluations.
