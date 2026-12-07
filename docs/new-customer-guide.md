# Add a new customer

About one hour for a simple customer. Use `acme-retail` as the example to copy from.

## 1. Create the folder

```text
customers/<name>/
  customer.yaml        sources and quality gate
  contract.yaml        what good data means
  mappings/            one YAML file per source
  data/                sample files (fake or masked only)
  overlays/<env>.yaml  optional: different rules in staging or prod
```

## 2. Get a sample and draft a mapping

```bash
fde-kit suggest-mapping customers/<name>/data/export.csv --entity customer > customers/<name>/mappings/customers.yaml
```

Use a masked sample. With a real LLM provider, column names and up to 5 values per column are sent.

The file starts with `# DRAFT`. Read every line.

- Fix date formats (`to_date: "%d/%m/%Y"`). The draft guesses ISO dates.
- Add `map` steps for status or priority words.
- Look at the `# TODO` line: it lists required fields with no match.

## 3. Describe the sources

```yaml
sources:
  - name: crm-customers
    kind: csv                    # csv, json or rest
    entity: customer             # customer or ticket
    path: data/customers.csv
    mapping: mappings/customers.yaml
quality:
  contract: contract.yaml
  max_error_rate: 0.4            # wide for the first load, tighten later
```

For a REST source use `kind: rest`, `url:` and optionally `page_size:`. The API must answer with
`{"data": [...], "next_page": 2}` (set `records_key` if the list has another name).
Secrets never go in YAML. Use `FDE_<SOURCE>_API_KEY`.

## 4. Write the contract

Start small: `min_rows`, `unique`, one or two `rules`, and a `references` link for tickets.
Add rules when the customer confirms them.

## 5. Run and iterate

```bash
fde-kit run <name>
```

Open `reports/<name>/quality_report.md` and `rejected_*.jsonl`. For each problem decide:
fix the mapping, loosen a rule the customer agrees with, or ask the customer to fix the source.

## 6. Tighten before go-live

Lower `max_error_rate` in `overlays/prod.yaml`, then follow `docs/go-live-checklist.md`.
