# NexusPilot AX — Preliminary Related Work

Author: Anil Dharmavaram
Date: 2026-12-17
Status: Preliminary literature review

## Agent evaluation

### AgentBench (ICLR 2024)

https://arxiv.org/abs/2308.03688

Relevance:
Evaluation of LLM agents in interactive environments.

### Tau-bench (2024)

https://arxiv.org/abs/2406.12045

Relevance:
Independent evaluation of resulting database state
against expected task outcomes.

### ToolSandbox (NAACL Findings 2025)

https://aclanthology.org/2025.findings-naacl.65/

Relevance:
State-dependent tool use and insufficient-information
evaluation.

## Agent security

### AgentDojo (NeurIPS 2024)

https://arxiv.org/abs/2406.13352

Relevance:
Evaluation of agents operating on untrusted data
and adversarial instructions.

## Agent reliability

### ReliabilityBench (2026 preprint)

https://arxiv.org/abs/2601.06112

Relevance:
Consistency, robustness and controlled tool failures.

### Idempotency Is Not Recovery (2026 preprint)

https://arxiv.org/abs/2611.23353

Relevance:
Distinguishing duplicate suppression from recovery.

Requires detailed comparison with NexusPilot before
any originality or novelty claims.

### Agent Error Simulator (2026)

https://ieeexplore.ieee.org/abstract/document/11761382

Relevance:
Controlled fault injection in agentic workflows.

### From human intent to governed process execution

https://www.sciencedirect.com/science/article/abs/pii/S0306437926001407

Relevance:
Process-bound execution authority and governance.

Requires further examination of architectural overlap.

## Established engineering techniques

### AWS — Making retries safe with idempotent APIs

https://aws.amazon.com/builders-library/making-retries-safe-with-idempotent-APIs/

Relevance:
Stable operation identity and safe retries.

### RFC 9110 — HTTP Semantics

https://www.rfc-editor.org/rfc/rfc9110.html

Relevance:
Idempotency and conditional requests for controlling
conflicting external modifications.

### Temporal — Durable Execution

https://docs.temporal.io/durable-execution

Relevance:
Persistent execution state and recovery after failures.

## Proposed research positioning

NexusPilot AX investigates the combination of:

1. Evidence-grounded extraction.
2. Change-aware source versioning.
3. Version-bound human authorization.
4. Durable execution.
5. Outcome reconciliation.

The intended contribution is a reproducible
implementation and controlled comparative evaluation
of these mechanisms within a document-driven
calendar action environment.

Individual architectural mechanisms are established
engineering techniques.

## Evaluation implications

- Independently inspect external state.
- Distinguish reported success from actual success.
- Retain native provider protections in both groups.
- Measure provider calls separately from mutations.
- Evaluate stale authorization independently.
- Measure recovery following controlled failures.
- Report equal performance and negative findings.
- Measure the overhead of additional safeguards.
- Separate deterministic experiments from live LLM
  evaluation.

## Review limitations

This is a preliminary review of research abstracts,
publication pages and technical documentation.

A systematic literature search and detailed
full-paper analysis have not yet been completed.

No scientific novelty or superiority is established.

No comparative experimental results have been
collected.
