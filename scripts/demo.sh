#!/usr/bin/env bash
# A 5 minute live demo for a customer meeting. It uses only fake data and the mock LLM.
#   bash scripts/demo.sh            # waits for ENTER between steps
#   DEMO_PAUSE=0 bash scripts/demo.sh   # no waiting (used by the tests)
set -euo pipefail

FDE_KIT="${FDE_KIT:-fde-kit}"
OUT="${DEMO_OUT:-reports/demo}"
PAUSE="${DEMO_PAUSE:-1}"

step() {
  echo
  echo "=============================================================="
  echo "STEP $1: $2"
  echo "=============================================================="
  if [ "$PAUSE" = "1" ]; then read -r -p "(press ENTER to run) " _; fi
}

step 1 "Which customers do we have?"
$FDE_KIT customers

step 2 "A new CSV arrives. Ask the LLM assistant to draft a mapping (a human reviews it)."
$FDE_KIT suggest-mapping customers/acme-retail/data/customers.csv --entity customer

step 3 "Run the pipeline for Acme Retail (messy CSV + JSON files)."
$FDE_KIT run acme-retail --out "$OUT/acme-retail"

step 4 "What did the data quality report find?"
sed -n '1,22p' "$OUT/acme-retail/quality_report.md"

step 5 "Rows that failed are kept apart, with the reason. Nothing is lost."
head -n 2 "$OUT/acme-retail/rejected_customer.jsonl"

step 6 "Run Globex Telecom (nested JSON + a REST API)."
$FDE_KIT run globex-telecom --use-mock-api --out "$OUT/globex-telecom"

step 7 "Show the tickets that the LLM step categorised."
head -n 3 "$OUT/globex-telecom/clean_ticket.jsonl"

step 8 "Production gate: Acme must have almost no bad rows. Same data, prod rules."
set +e
FDE_LLM__ENABLED=false $FDE_KIT --env prod run acme-retail --strict --out "$OUT/acme-prod"
code=$?
set -e
echo "exit code: $code  (1 means the gate stopped go-live, as it should)"

echo
echo "Demo finished. Reports are in $OUT"
