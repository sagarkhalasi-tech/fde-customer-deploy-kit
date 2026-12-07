# Go-live checklist

Copy this into the customer ticket. Do not go live until every box is ticked, or the owner has
signed off an exception in writing.

## Data
- [ ] Every source in `customer.yaml` has an owner on the customer side
- [ ] Mapping files were reviewed by a human (no `# DRAFT` lines left)
- [ ] The customer confirmed the meaning of every enum value (status, priority)
- [ ] Contract rules were agreed with the customer in writing
- [ ] Only the fields the platform needs are read (data minimisation)

## Quality gate
- [ ] `fde-kit --env prod run <customer> --strict` exits with code 0 on a real sample
- [ ] `max_error_rate` was lowered from the first-load value (target 2% or less)
- [ ] Rejected rows were reviewed: each reason is fixed or accepted
- [ ] No contract check shows FAIL; every WARN has an owner

## Security and privacy
- [ ] No real customer data in git, in test files or in screenshots
- [ ] Secrets (`FDE_LLM_API_KEY`, `FDE_<SOURCE>_API_KEY`) are in the secret store, not in files
- [ ] `deploy/env/prod.env` is not committed
- [ ] API is behind the customer's authentication and network rules (the kit has no login)
- [ ] The LLM provider is approved by the customer's security team, and they know what is sent (ticket subject and body, and sample values when drafting mappings)

## Platform and deployment
- [ ] Staging run passed with the staging overlay
- [ ] Image was built by CI from the commit being released, and its tag is written down
- [ ] `/readyz` returns `ready` in production
- [ ] `/metrics` is scraped and a dashboard shows runs, rejected rows and LLM errors
- [ ] Alerts exist for: run failed, error rate above gate, LLM errors, `/readyz` not ready

## Operations
- [ ] The runbook (`docs/runbook.md`) was walked through with the customer's operator
- [ ] Rollback is rehearsed: previous image tag, previous mapping files
- [ ] There is a named on-call contact on both sides for the first two weeks
- [ ] The first production run is scheduled with both teams watching

## After go-live (first week)
- [ ] Daily check of the quality report and rejected rows
- [ ] Gate lowered again if the numbers allow it
- [ ] Notes about product gaps sent to the platform team
