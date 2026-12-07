# Runbook

For the FDE and for the customer's operator. Commands use the CLI. The same actions exist in the API.

## 1. Customer demo (about 10 minutes)

Run `bash scripts/demo.sh`. It waits for ENTER between steps.

| Step | Say | Show |
|---|---|---|
| 1 | "Each customer is one folder of plain files." | `fde-kit customers` |
| 2 | "A new export arrives. The assistant drafts the mapping, a person reviews it." | draft YAML, `# DRAFT` line |
| 3 | "One command reads, maps, checks and reports." | `run acme-retail` |
| 4 | "We prove the quality, not just move the data." | Markdown report, contract table |
| 5 | "Bad rows are kept apart with the reason. Nothing is lost." | `rejected_customer.jsonl` |
| 6 | "Another customer: nested JSON and a REST API. Same tool." | `run globex-telecom` |
| 7 | "The LLM step adds a category to each ticket." | `clean_ticket.jsonl` |
| 8 | "Production rules are stricter. The gate stops a bad go-live." | exit code 1 |

Likely questions:

- *Does data go to an LLM?* Only if `llm.provider` is `openai`. Then two things are sent: the
  subject and body of each ticket (to pick a category), and column names with up to 5 sample
  values per column (when drafting a mapping). Use masked samples for drafts. The mock provider
  keeps everything local.
- *What if the LLM is wrong?* Answers are checked against allowed values, retried once, then
  become `other`. Mapping drafts are never used without a human review.
- *Can we add a field?* Add it to `src/fde_kit/models.py`, then to the mapping YAML.

## 2. Daily operation

| Task | Command or call |
|---|---|
| Is the service alive and ready? | `GET /healthz`, `GET /readyz` |
| Run a customer | `fde-kit --env prod run <customer> --strict` or `POST /customers/<customer>/run` |
| Read the report | `reports/<customer>/quality_report.md` or `GET /runs/<id>/report.md` |
| See rejected rows | `reports/<customer>/rejected_*.jsonl` or `GET /runs/<id>/records/<entity>?status=rejected` |
| Look at metrics | `GET /metrics` |
| Find one request in the logs | search the JSON logs for its `request_id` |

Exit codes of `fde-kit`: `0` ok, `1` run failed the gate (with `--strict`), `2` setup error
(missing file, bad config).

## 3. Common problems

| What you see | Likely cause | What to do |
|---|---|---|
| `/readyz` is `not_ready`, check `llm` | `llm.provider` is `openai` but `FDE_LLM_API_KEY` is not set | Set the key in the secret store, restart |
| `/readyz` check `config:<name>` fails | YAML typo in a customer file | Read the `detail`, fix the file |
| `giving up on ... after 4 tries` | Customer API is down or slow | Check their status; retries are automatic (3 times, growing waits); run again later |
| `returned HTTP 401 (not retried)` | Wrong or missing API key | Check `FDE_<SOURCE>_API_KEY` |
| `error rate N% is above the limit` | More bad rows than the gate allows | Read the report, fix mapping or source; never raise the gate just to pass |
| `contract check 'reference:...' failed` | Tickets point to customers that do not exist | Ask the customer for the missing customers, or check the id mapping |
| `to_date failed` in issues | Date format differs from the mapping | Update `to_date` formats in the mapping YAML |
| Many tickets in category `other` | LLM down or unsure | Check `fde_llm_calls_total{outcome="error"}`; run with the mock provider as a stopgap |

## 4. Change and rollback

- **Mapping or contract change:** edit the YAML in `customers/<name>/`, run in staging, then prod.
  The folder is mounted into the container, so no rebuild is needed.
- **Release:** merge to `main` after CI is green, deploy the new image tag to staging, then prod.
- **Rollback:** deploy the previous image tag, and `git revert` the config change. Re-run the
  customer with `--strict` to confirm.

## 5. Incident notes (template)

```text
When:            (time and time zone)
Customer:
What happened:
Impact:          (rows or runs affected)
Detected by:     (alert, customer, manual check)
Fix:
Follow-up:       (what will stop this happening again)
```
