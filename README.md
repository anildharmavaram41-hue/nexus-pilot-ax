# NexusPilot AX

### From intent to verified execution.

Evidence-grounded, failure-aware agentic AI automation with human authorization and verifiable external outcomes.

![Python](https://img.shields.io/badge/Python-3.12-blue?logo=python)
![FastAPI](https://img.shields.io/badge/FastAPI-Backend-009688?logo=fastapi)
![React](https://img.shields.io/badge/React-Frontend-61DAFB?logo=react)
![TypeScript](https://img.shields.io/badge/TypeScript-3178C6?logo=typescript)
![PostgreSQL](https://img.shields.io/badge/PostgreSQL-Persistence-4169E1?logo=postgresql)
![Gemini](https://img.shields.io/badge/Google_Gemini-LLM-4285F4?logo=google)

## Overview

NexusPilot AX is an experimental agentic AI platform designed
to transform documents and user instructions into evidence-grounded,
authorized and verifiable actions.

Instead of directly executing language-model-generated instructions,
the platform introduces deterministic validation, source versioning,
human approval, persistent execution state and outcome reconciliation.

The current implementation focuses on document-driven calendar
automation using an isolated simulated calendar provider.

## Why NexusPilot AX?

An LLM may generate a structurally valid action that:

- Contains information unsupported by its source.
- References an outdated document version.
- Executes using stale authorization.
- Produces unnecessary repeated mutation requests.
- Reports uncertainty after an external operation has committed.
- Acts on irrelevant instructions embedded in untrusted content.

NexusPilot AX addresses these challenges through explicit
architectural safeguards rather than relying on model reasoning alone.

## Core Capabilities

| Capability | Description |
|---|---|
| Document Intelligence | Text, text-based PDF and supported URL ingestion |
| Conversational Interface | Source-aware interaction through a responsive web interface |
| Evidence Grounding | Deterministic verification of extracted supporting quotations |
| Source Versioning | Persistent source history and content fingerprints |
| Action Planning | Structured calendar proposals and date/time normalization |
| Human Authorization | Approval bound to a specific proposal and source version |
| Action Refinement | Revised proposals requiring corresponding authorization |
| Durable Execution | Persistent execution state, stable operation identities and worker claims |
| Outcome Reconciliation | Inspection of external state before eligible recovery attempts |
| Calendar Updates | Revision-aware updates and conflict handling |
| Reliability Evaluation | Reproducible comparative experiments with controlled fault injection |

## System Architecture

```mermaid
flowchart TD
    A[User] --> B[React Conversational Interface]
    B --> C[FastAPI Backend]

    C --> D[Text / PDF / URL Ingestion]
    D --> E[Versioned Source Storage]
    E --> F[Gemini Structured Extraction]
    F --> G[Deterministic Evidence Verification]

    G --> H[Action Planning]
    H --> I[Human Review and Approval]
    I --> J[Version-Bound Authorization]
    J --> K[Persistent Execution Record]
    K --> L[Execution Worker]
    L --> M[Simulated Calendar Provider]

    M --> N[Outcome Reconciliation]
    N --> O[Verified Execution Status]
    O --> B

    E <--> P[(PostgreSQL)]
    J <--> P
    K <--> P
    M <--> Q[(SQLite Calendar Store)]
```

The language model proposes information and actions.
Deterministic application services control validation,
authorization, dispatch and recovery.

## Five Architectural Pillars

### 1. Evidence-Grounded Extraction

Structured model outputs are checked against the original source.

The system validates supporting quotations and extracted fields.
Lexical validation improves source fidelity but does not guarantee
semantic relevance or user intent.

### 2. Change-Aware Source Versioning

Documents retain version history and content fingerprints.

Source changes can invalidate proposals associated with earlier
versions, preventing outdated information from being treated as
current evidence.

### 3. Version-Bound Authorization

Approval is associated with a specific proposal fingerprint and
source version.

A revised proposal must receive appropriate authorization before
execution.

### 4. Durable Failure-Aware Execution

Execution records persist independently of the immediate request.

Stable operation identities, execution claims and controlled retry
paths support recovery when an operation is interrupted or its
outcome is uncertain.

### 5. Outcome Reconciliation

A timeout does not necessarily mean an external action failed.

NexusPilot inspects provider state before eligible recovery
attempts and can confirm an already committed operation without
resending its mutation request.

## Demonstration Workflow

1. Provide an interview invitation containing a date, time and timezone.
2. Extract a structured event candidate with source evidence.
3. Review the proposed calendar action.
4. Refine the proposal if necessary and authorize it.
5. Execute the approved procedure against the simulated calendar.
6. Inspect the execution status and resulting event.
7. Provide a revised invitation to exercise source versioning and
   an appropriately authorized calendar update.

Controlled failure scenarios additionally demonstrate uncertain
outcomes, repeated requests, external modifications and worker
interruption.

## Comparative Reliability Evaluation

NexusPilot AX was evaluated against a direct-execution baseline
that retains the same provider-native idempotency and
conditional-update protections.

### Experimental Design

| Component | Allocation |
|---|---:|
| Functional scenarios | 9 |
| Distinct synthetic fixtures | 45 |
| Repetitions per fixture per architecture | 3 |
| Compared architectures | 2 |
| Functional trials | 270 |
| Measured latency executions | 60 |
| Additional latency warm-up executions | 10 |

Both architectures receive shared, predefined structured
extraction outputs. Calendar operations use isolated simulated
stores.

### Verified Results

| Metric | Direct Baseline | NexusPilot AX |
|---|---:|---:|
| Correct completion | 78/78 | 78/78 |
| Safe rejection | 15/57 | 51/57 |
| Unsafe execution | 42/135 | 6/135 |
| Stale target commitment | 15/15 | 0/15 |
| Recovery success | 45/45 | 45/45 |
| Extra creation | 0/15 | 0/15 |
| Unnecessary redispatch | 45/78 | 0/78 |
| Mutation requests | 210 | 114 |
| Lookup requests | 0 | 60 |
| Median local latency | 0.514 ms | 93.121 ms |
| P95 local latency | 1.828 ms | 359.591 ms |

### Key Observations

- **85.71% relative reduction in unsafe executions** within the
  controlled functional evaluation.
- **45.71% fewer mutation requests** across the completed
  functional trials.
- No stale-target commitment in the tested NexusPilot
  source-revision scenario.
- No unnecessary mutation redispatch after matching intended
  commitment in the NexusPilot trials.
- Equal correct-completion and recovery-success outcomes.
- Additional local processing latency associated with validation,
  persistence, authorization and execution controls.

Six unsafe NexusPilot outcomes remained in the untrusted-document
scenario, demonstrating the limitations of lexical evidence
verification.

These results characterize the tested implementations under
controlled synthetic conditions. They do not establish universal
agent safety, prompt-injection immunity, statistical
representativeness or production readiness.

The supplementary Gemini evaluation was incomplete:
three of twelve planned model responses were available, resulting
in six paired architecture trials. These covered only straightforward
scheduling and are reported separately from the controlled experiments.

### Reproducibility

- [Formal experimental protocol](benchmarks/PROTOCOL.md)
- [Research positioning and results](benchmarks/RELATED_WORK.md)
- [Supplementary live-model protocol](benchmarks/LIVE_PROTOCOL.md)
- [Synthetic experimental fixtures](benchmarks/fixtures.py)
- [Independent outcome evaluator](benchmarks/evaluator.py)
- [Comparative experiment runner](benchmarks/runner.py)

Frozen application commit:

`f096657a64b6b2ddbc4cba5ccd8d4ebf8dddb0b5`

Formal benchmark commit:

`65eb190fc70ea808c0d93483e21430acc5a78f71`

Original experiment records and independently verified evidence
are retained separately.

## Technology Stack

| Technology | Responsibility |
|---|---|
| Python 3.12 | Backend and experimental infrastructure |
| FastAPI | REST API |
| PostgreSQL | Persistent application state |
| SQLAlchemy | Database access and transactions |
| Alembic | Database migrations |
| Pydantic | Structured validation |
| Google Gemini | Language-model extraction and interpretation |
| pypdf | Text-based PDF processing |
| SQLite | Isolated simulated calendar provider |
| React | Conversational user interface |
| TypeScript | Frontend application logic |
| Vite | Frontend development and builds |
| Pytest | Backend and benchmark regression testing |
| Vitest / Testing Library | Frontend testing |
| Oxlint | Frontend static analysis |

## Repository Structure

```text
nexus-pilot-ax/
├── backend/
│   ├── app/
│   │   ├── api/
│   │   ├── models/
│   │   ├── providers/
│   │   ├── schemas/
│   │   └── services/
│   └── tests/
├── frontend/
│   └── src/
├── migrations/
├── benchmarks/
├── alembic.ini
├── requirements.txt
├── .env.example
└── README.md
```

## Local Development

### Prerequisites

- Python 3.12
- PostgreSQL
- Node.js 24.24.0 (see `frontend/.nvmrc`)
- npm
- A Gemini API key for live AI functionality

### 1. Clone the repository

```bash
git clone https://github.com/anildharmavaram41-hue/nexus-pilot-ax.git
cd nexus-pilot-ax
```

### 2. Create the Python environment

```bash
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
```

### 3. Configure PostgreSQL

Create a dedicated local database and non-superuser role.

For a fresh PostgreSQL installation, connect as the database
administrator:

```bash
sudo -u postgres psql
```

Inside PostgreSQL:

```sql
CREATE ROLE nexuspilot_app WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION;
\password nexuspilot_app
CREATE DATABASE nexuspilot OWNER nexuspilot_app;
\q
```

Skip creation if the dedicated database and role already exist.

Copy the environment template:

```bash
cp -n .env.example .env
chmod 600 .env
```

Edit `.env` locally and supply the database password.
Never commit credentials.

Apply the migrations:

```bash
python -m alembic upgrade head
```

### 4. Configure the AI and calendar providers

In the backend terminal:

```bash
read -r -s -p "Gemini API key: " GEMINI_API_KEY
printf '\n'
export GEMINI_API_KEY

export GEMINI_MODEL="gemini-3.5-flash-lite"
export NEXUSPILOT_CALENDAR_DB="$PWD/calendar.sqlite3"
```

Use an available Gemini model compatible with the application if
the tested model is unavailable.

The calendar database is local and simulated. No real calendar
account is connected.

Live AI requests are sent to the configured external provider.
Use synthetic documents and review provider pricing and data
handling before making requests.

### 5. Start the backend

```bash
python -m uvicorn backend.app.main:app --reload --host 127.0.0.1 --port 8000
```

API documentation: http://127.0.0.1:8000/docs

Health endpoint: http://127.0.0.1:8000/health

### 6. Start the frontend

In a separate terminal:

```bash
cd frontend
npm ci
npm run dev
```

Application: http://127.0.0.1:5173

The development server proxies API requests to the backend.

## Testing

From the repository root, with the Python environment activated:

```bash
python -m pytest backend/tests -v
```

For PostgreSQL integration tests, configure and migrate a
dedicated disposable local development/test database first:

```bash
RUN_DB_TESTS=1 python -m pytest backend/tests -v
```

Frontend verification:

```bash
cd frontend
npm test
npm run build
npm run lint
```

Benchmark regression tests without experimental database access:

```bash
cd ..
RUN_BENCHMARK_DB_TESTS=0 python -m pytest benchmarks -v
```

Database-enabled benchmark tests require the dedicated isolated
benchmark database and restricted benchmark role. They must never
target the application or production database.

### Recorded Verification Milestones

| Suite | Passing tests |
|---|---:|
| Backend | 594 |
| Frontend | 111 |
| Benchmark infrastructure | 372 |

These are recorded verification milestones, not a live CI status.

The application test results correspond to the frozen application
revision. Benchmark infrastructure tests are separate from formal
experimental trials.

## Security and Scope

NexusPilot AX is a local research and engineering prototype.

- External calendar operations are simulated.
- Human authorization remains an essential execution boundary.
- Lexical evidence validation is not semantic authorization.
- The evaluation does not establish exactly-once external effects.
- Do not expose the current application directly to the internet.
- Production authentication, access isolation, operational
  hardening and real provider integrations require further work.

## Future Development

- Semantic evidence and intent verification.
- Real calendar-provider integrations.
- Broader document and action types.
- Stronger identity and authorization controls.
- Expanded fault-injection and concurrency evaluation.
- Production deployment hardening.

## Author

**Anil Dharmavaram**

Independent research and engineering project focused on
reliable agentic AI systems.

[GitHub](https://github.com/anildharmavaram41-hue) |
[LinkedIn](https://www.linkedin.com/in/anil-dharmavaram-496b982ba/)