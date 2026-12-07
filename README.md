# fde-customer-deploy-kit

A small Python toolkit that a **Forward Deployed Engineer (FDE)** uses to move an enterprise
customer onto a data / AI platform: **connect** to their data, **map** it to one standard model,
**check** the quality, add an **LLM** helper, **run** it as an API in Docker, and **go live**.

All data in this repo is fake. The LLM is a deterministic mock by default, so every demo gives
the same result and needs no API key.

## What an FDE does, and what this repo shows

An FDE sits next to the customer. The job is not only code. It is to listen, get the customer's
messy data working on the platform fast, prove it is safe, and leave something the customer
can run alone.

| FDE task | Where it lives in this repo |
|---|---|
| Read data from whatever the customer has (files, APIs) | `src/fde_kit/connectors/` (CSV, JSON, JSON Lines, paged REST with retries) |
| Fit their fields to the platform model, without new code | YAML files in `customers/<name>/mappings/` and `src/fde_kit/mapping.py` |
| Prove the data is good before go-live | `src/fde_kit/quality.py`, YAML contracts, JSON and Markdown reports |
| Use an LLM where it helps, with safety nets | `src/fde_kit/assist.py` (draft mappings, classify tickets) and `src/fde_kit/llm/` |
| Give the customer's other systems an API | `src/fde_kit/api.py` (FastAPI) |
| Run the same thing on a laptop, in staging, in production | `Dockerfile`, `docker-compose.yml`, `configs/`, per-customer overlays |
| See what is happening on site | `src/fde_kit/observability.py` (JSON logs, metrics, health and readiness) |
| Run the demo, hand over, and go live safely | `scripts/demo.sh`, `docs/runbook.md`, `docs/go-live-checklist.md` |

## Architecture

```mermaid
flowchart LR
    subgraph Customer["Customer systems"]
        CSV["CSV export"]
        JSON["JSON / JSONL files"]
        REST["REST API"]
    end

    subgraph Kit["fde-customer-deploy-kit"]
        CON["Connectors<br/>read raw rows"]
        MAP["YAML mapping<br/>to canonical model"]
        QA["Quality checks<br/>and contract tests"]
        LLM["LLM assist<br/>categories, draft mappings"]
        OUT["Clean rows, rejected rows,<br/>quality report"]
        API["FastAPI service<br/>and CLI"]
        OBS["Logs, metrics,<br/>/healthz /readyz /metrics"]
    end

    PLAT["Platform<br/>canonical customer and ticket"]

    CSV --> CON
    JSON --> CON
    REST --> CON
    CON --> MAP --> QA --> LLM --> OUT --> PLAT
    API -. starts and reads runs .-> CON
    OUT -. read by .-> API
    CON -. events .-> OBS
    QA -. events .-> OBS
    LLM -. events .-> OBS
    API -. events .-> OBS
```

## Onboarding flow

This is the order an FDE follows with a new customer. The kit makes each step quick and
repeatable.

```mermaid
flowchart TD
    A["1. Get a data sample<br/>and the customer's goals"] --> B["2. Ask the LLM assistant<br/>for a draft mapping"]
    B --> C["3. Human reviews and fixes<br/>the mapping YAML"]
    C --> D["4. Write the contract<br/>what good data means"]
    D --> E["5. Run the pipeline"]
    E --> F{"Quality gate<br/>passed?"}
    F -- "No" --> G["Read the report<br/>and rejected rows"]
    G --> H["Fix the mapping,<br/>or ask the customer to fix the source"]
    H --> E
    F -- "Yes" --> I["6. Demo to the customer<br/>scripts/demo.sh"]
    I --> J["7. Staging run with<br/>the staging overlay"]
    J --> K["8. Go-live checklist<br/>and production gate"]
    K --> L["9. Hand over the runbook"]
```

## Deployment and CI flow

```mermaid
flowchart LR
    DEV["Developer<br/>branch and pull request"] --> CI

    subgraph CI["GitHub Actions"]
        L["ruff lint<br/>and format check"] --> T["pytest<br/>with coverage"]
        T --> D1["Demo runs<br/>--strict on both customers"]
        D1 --> B["Docker build"]
        B --> S["Container smoke test<br/>/readyz then a customer run"]
    end

    S --> M["Merge to main"]
    M --> IMG["Container image"]

    IMG --> E1["dev<br/>text logs, mock LLM"]
    IMG --> E2["staging<br/>JSON logs, mock LLM"]
    IMG --> E3["prod<br/>JSON logs, real LLM,<br/>strict quality gate"]

    CFG["configs/ overlays and<br/>customers/ folders<br/>(plain files, no rebuild)"] -. mounted .-> E1
    CFG -. mounted .-> E2
    CFG -. mounted .-> E3
```

## Quickstart

You need Python 3.11 or newer.

```bash
python -m venv .venv && . .venv/bin/activate
pip install -e ".[dev]"

# 1. Run the tests
pytest

# 2. Onboard the sample customers (reports go to ./reports/<customer>)
fde-kit run acme-retail
fde-kit run globex-telecom --use-mock-api

# 3. Ask the (mock) LLM to draft a mapping for a new file
fde-kit suggest-mapping customers/acme-retail/data/customers.csv --entity customer

# 4. Start the API on http://127.0.0.1:8000  (docs at /docs)
fde-kit serve
```

With Docker:

```bash
docker compose up --build            # API on :8000 plus a fake customer API
curl localhost:8000/readyz
curl -X POST localhost:8000/customers/globex-telecom/run \
     -H 'Content-Type: application/json' -d '{"use_mock_api": false}'
FDE_ENV_FILE=deploy/env/staging.env docker compose up --build   # another environment
```

A 5 minute live demo for a customer meeting: `bash scripts/demo.sh`.

## The two sample customers

| | Acme Retail | Globex Telecom |
|---|---|---|
| Customer data | CSV from a CRM (messy: spaces, `DD/MM/YYYY` dates, bad rows) | JSON Lines with nested objects, money in cents |
| Ticket data | JSON file with its own field names (`P1` to `P4`) | Paged REST API (`critical` to `trivial`) |
| What it shows | Cleaning, quarantine, first-load gate of 40% | Nested fields, templates, retries, API links |
| Production rule | Max 2% bad rows (customer overlay) | Looser gate in staging (customer overlay) |

## How mapping works

The FDE edits YAML. No Python is needed for a new customer.

```yaml
entity: customer
fields:
  email:
    source: E-mail                 # column name in the customer's file
    transform: [strip, lower]      # clean steps, run in order
  signup_date:
    source: Joined
    transform:
      - to_date: "%d/%m/%Y"        # becomes 2023-03-14
  status:
    source: plan_status
    transform:
      - map: { live: active, paused: inactive, closed: churned }
  full_name:
    sources: [name.first, name.last]   # nested fields use dots
    template: "{0} {1}"
```

Wrong values never crash a run. They become empty and the quality check rejects the row with a
clear reason.

## Data quality and contracts

Two layers of checks:

1. **Built in:** required fields, types, allowed values, unique key. They come from the
   canonical model in `src/fde_kit/models.py`.
2. **Contract (YAML, per customer):** business rules the FDE and the customer agree on.

```yaml
entities:
  customer:
    min_rows: 5
    unique: [customer_id, email]
    rules:
      - { field: lifetime_value, min: 0 }
      - { field: country, regex: "^[A-Z]{2}$" }
    max_null_rate: { phone: 0.5 }
  ticket:
    references:
      - { field: customer_id, entity: customer }   # a ticket must point to a real customer
```

Bad rows are **quarantined** in `rejected_<entity>.jsonl` with the reasons. A run **fails** when the
share of bad rows is above `quality.max_error_rate`, or when a blocking contract check fails.
Real output for Acme (first load):

```text
| Entity   | Source           | Rows | Clean | Rejected | Error rate |
| customer | crm-customers    |   13 |     8 |        5 |        38% |
| ticket   | helpdesk-tickets |   10 |     9 |        1 |        10% |
```

## The LLM step

The LLM **suggests**, the code **checks**, a human **decides**.

- **Draft mappings:** it reads column names and sample values and proposes a mapping file.
  Fields or columns the model invents are dropped. The file is marked `DRAFT`.
- **Ticket categories:** each ticket gets one of `billing`, `technical`, `account`, `shipping`,
  `other`. A bad answer is retried once, then becomes `other`. Repeated texts are cached.
- **Pluggable:** `llm.provider: mock` (default, deterministic) or `openai` (any OpenAI-compatible
  API). The key is read only from `FDE_LLM_API_KEY`, never from a file.

## API

| Method and path | What it does |
|---|---|
| `GET /healthz`, `GET /readyz` | Liveness, and readiness (configs load, LLM provider can start) |
| `GET /metrics` | Prometheus metrics |
| `GET /customers` | Customers in this project |
| `POST /customers/{customer}/run` | Run the pipeline, returns a `run_id` and the summary |
| `GET /runs/{run_id}`, `/report`, `/report.md` | Summary, JSON report, Markdown report |
| `GET /runs/{run_id}/records/{entity}?status=clean\|rejected` | Look at rows |
| `POST /assist/suggest-mapping`, `POST /assist/classify-ticket` | The LLM helpers |

## Observability

- **Logs:** one JSON line per event, with `request_id` and `customer` on every line of a run.
- **Metrics:** runs, run time, rows by status, HTTP requests, LLM calls and their time.
- **Probes:** `/healthz` for "is the process alive", `/readyz` for "can it do work now".

## Configuration layers

Later layers win.

| Layer | File | Use |
|---|---|---|
| 1 | `configs/base.yaml` | Defaults for all |
| 2 | `configs/overlays/<env>.yaml` | dev, staging, prod differences |
| 3 | `customers/<name>/customer.yaml` | The customer's sources and rules |
| 4 | `customers/<name>/overlays/<env>.yaml` | That customer in that environment |
| 5 | `FDE_<SECTION>__<KEY>` variables | Last minute change, e.g. `FDE_LLM__PROVIDER=openai` |

Special variables: `FDE_ENV` (which environment), `FDE_LLM_API_KEY` (secret),
`FDE_<SOURCE>_URL` and `FDE_<SOURCE>_API_KEY` (point a REST source at another host).

## Project layout

```text
src/fde_kit/        the toolkit (connectors, mapping, quality, llm, assist, pipeline, api, cli)
customers/          one folder per customer: customer.yaml, mappings/, contract.yaml, data/
configs/            base config and environment overlays
deploy/env/         environment files for Docker Compose (no secrets)
docs/               runbook, go-live checklist, new customer guide
scripts/demo.sh     the live demo
tests/              pytest suite
```

## Docs for the field

- [Runbook](docs/runbook.md): demo talk track, daily operations, common problems and fixes
- [Go-live checklist](docs/go-live-checklist.md): what must be true before production
- [Add a new customer](docs/new-customer-guide.md): step by step

## Quality of this repo

- `pytest` with coverage, `ruff` lint and format check
- CI runs the tests, runs both demo customers with `--strict`, builds the Docker image, and
  smoke tests a customer run inside the container
- Python 3.11+, FastAPI, Pydantic, httpx, PyYAML

## Honest limits

This is a teaching and portfolio project. The data is fake, the mock LLM uses simple rules,
the run history is kept in memory, and there is no login on the API. A real deployment needs
authentication, a database for runs, and the customer's own security review.

## License

MIT. See [LICENSE](LICENSE).
