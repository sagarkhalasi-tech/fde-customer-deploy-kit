"""A deterministic stand-in for a real LLM.

It receives the SAME prompts a real model would, and answers with the SAME JSON shape.
It uses simple keyword and name rules, so demos and tests give identical results every time,
with no network and no API key.
"""

from __future__ import annotations

import json
import re
from typing import Any

from fde_kit.llm.base import LLMError

# ---- ticket classification rules (regex, prefix match on word start) ----
CATEGORY_RULES: dict[str, list[str]] = {
    "billing": [r"\brefund", r"\binvoice", r"\bcharge", r"\bbill", r"\bpayment", r"\bprice"],
    "shipping": [r"\bdeliver", r"\bpackage", r"\btracking", r"\bship", r"\bparcel", r"\bcourier"],
    "account": [
        r"\bpassword",
        r"\blog ?in\b",
        r"\bpin\b",
        r"\bprofile",
        r"\breset",
        r"\bemail address",
    ],
    "technical": [
        r"\bcrash",
        r"\berror",
        r"\bslow",
        r"\btimeout",
        r"\brouter",
        r"\bsignal",
        r"\bdisconnect",
        r"\bbug",
        r"\bapp\b",
        r"not working",
    ],
}

# ---- field name hints for mapping suggestions ----
FIELD_HINTS: dict[str, list[str]] = {
    "customer_id": [
        "custid",
        "customerid",
        "customerref",
        "customer_ref",
        "customer id",
        "clientid",
        "client id",
        "id",
    ],
    "full_name": ["fullname", "full name", "name", "customername"],
    "email": ["email", "e-mail", "mail"],
    "phone": ["phone", "mobile", "tel", "telephone", "msisdn"],
    "country": ["country", "geo", "nation", "countrycode"],
    "signup_date": ["joined", "since", "signup", "registered", "signupdate"],
    "status": ["status", "state", "accountstate", "planstatus"],
    "lifetime_value": ["spend", "ltv", "lifetimevalue", "revenue", "totalspend"],
    "ticket_id": ["ticketno", "ticketid", "ticket", "id"],
    "subject": ["title", "summary", "subject"],
    "body": ["message", "details", "body", "description"],
    "created_at": ["opened", "created", "createdat", "date"],
    "priority": ["severity", "urgency", "priority"],
}
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[A-Za-z]{2,}$")


def _squash(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", text.lower())


class MockLLM:
    name = "mock-llm"

    def complete(self, system: str, prompt: str) -> str:
        task, payload = self._read(prompt)
        if task == "classify_ticket":
            return json.dumps(self._classify(payload))
        if task == "suggest_mapping":
            return json.dumps(self._suggest(payload))
        raise LLMError(f"mock LLM does not know the task '{task}'")

    @staticmethod
    def _read(prompt: str) -> tuple[str, dict[str, Any]]:
        match = re.search(r"TASK:\s*(\w+)\s*\nINPUT:\s*(\{.*\})", prompt, re.DOTALL)
        if not match:
            raise LLMError("mock LLM could not find TASK and INPUT in the prompt")
        return match.group(1), json.loads(match.group(2))

    # ---- tasks ----
    @staticmethod
    def _classify(payload: dict[str, Any]) -> dict[str, Any]:
        text = f"{payload.get('subject', '')} {payload.get('body', '')}".lower()
        scores = {
            category: sum(1 for rule in rules if re.search(rule, text))
            for category, rules in CATEGORY_RULES.items()
        }
        best = max(scores.values())
        if best == 0:
            return {"category": "other", "confidence": 0.5}
        category = next(c for c, score in scores.items() if score == best)  # first wins a tie
        return {"category": category, "confidence": round(min(0.6 + 0.15 * best, 0.95), 2)}

    @staticmethod
    def _suggest(payload: dict[str, Any]) -> dict[str, Any]:
        columns: dict[str, list[str]] = payload["columns"]
        targets: list[str] = [f["name"] for f in payload["canonical_fields"]]
        candidates: list[tuple[float, str, str, str]] = []
        for target in targets:
            for column, samples in columns.items():
                leaf = _squash(column.split(".")[-1])
                score, reason = 0.0, ""
                hints = [_squash(h) for h in FIELD_HINTS.get(target, [])]
                if leaf in hints:
                    score = 0.95 if leaf == hints[0] else 0.9 - 0.02 * hints.index(leaf)
                    reason = f"column name '{column}' matches the usual name for {target}"
                elif any(h in leaf and len(h) > 3 for h in hints):
                    score, reason = 0.6, f"column name '{column}' looks like {target}"
                if target == "email" and samples and all(EMAIL_RE.match(s) for s in samples if s):
                    score, reason = max(score, 0.85), "sample values look like email addresses"
                if score:
                    candidates.append((score, target, column, reason))
        used_targets: set[str] = set()
        used_columns: set[str] = set()
        picked = []
        for score, target, column, reason in sorted(candidates, key=lambda c: (-c[0], c[1], c[2])):
            if target in used_targets or column in used_columns:
                continue
            used_targets.add(target)
            used_columns.add(column)
            picked.append(
                {
                    "target": target,
                    "source": column,
                    "confidence": round(score, 2),
                    "reason": reason,
                }
            )
        return {"suggestions": picked}
