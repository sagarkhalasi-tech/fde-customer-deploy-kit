"""Turn validation results into a report the customer can read (JSON + Markdown)."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from fde_kit.quality import ValidationResult, issue_summary

MAX_ISSUES_SHOWN = 25


@dataclass
class QualityReport:
    customer: str
    max_error_rate: float
    results: list[ValidationResult] = field(default_factory=list)

    @property
    def worst_error_rate(self) -> float:
        return max((r.error_rate for r in self.results), default=0.0)

    @property
    def passed(self) -> bool:
        gate_ok = self.worst_error_rate <= self.max_error_rate
        return gate_ok and all(r.checks_passed for r in self.results)

    def reasons(self) -> list[str]:
        """Plain reasons why the report failed (empty list when it passed)."""
        reasons = []
        for r in self.results:
            if r.error_rate > self.max_error_rate:
                reasons.append(
                    f"{r.entity} ({r.source}): error rate {r.error_rate:.0%} "
                    f"is above the limit {self.max_error_rate:.0%}"
                )
            reasons += [
                f"{r.entity}: contract check '{c.name}' failed ({c.detail})"
                for c in r.checks
                if not c.passed and c.blocking
            ]
        return reasons

    def to_dict(self) -> dict[str, Any]:
        return {
            "customer": self.customer,
            "passed": self.passed,
            "max_error_rate": self.max_error_rate,
            "worst_error_rate": round(self.worst_error_rate, 4),
            "reasons": self.reasons(),
            "entities": [
                {
                    "entity": r.entity,
                    "source": r.source,
                    "rows": r.total,
                    "clean": len(r.clean),
                    "rejected": len(r.rejected),
                    "error_rate": round(r.error_rate, 4),
                    "checks": [
                        {"name": c.name, "passed": c.passed, "detail": c.detail} for c in r.checks
                    ],
                    "issue_summary": issue_summary(r.issues),
                    "issues": [i.to_dict() for i in r.issues],
                }
                for r in self.results
            ],
        }

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), indent=2)

    def to_markdown(self) -> str:
        status = "PASSED" if self.passed else "FAILED"
        lines = [
            f"# Data quality report: {self.customer}",
            "",
            f"**Status: {status}** (allowed error rate: {self.max_error_rate:.0%})",
            "",
            "| Entity | Source | Rows | Clean | Rejected | Error rate |",
            "|---|---|---:|---:|---:|---:|",
        ]
        for r in self.results:
            lines.append(
                f"| {r.entity} | {r.source or '-'} | {r.total} | {len(r.clean)} | "
                f"{len(r.rejected)} | {r.error_rate:.0%} |"
            )
        if self.reasons():
            lines += ["", "## Why it failed", ""] + [f"- {reason}" for reason in self.reasons()]
        checks = [(r.entity, c) for r in self.results for c in r.checks]
        if checks:
            lines += ["", "## Contract checks", "", "| Entity | Check | Result | Detail |"]
            lines.append("|---|---|---|---|")
            for entity, c in checks:
                result = "PASS" if c.passed else ("FAIL" if c.blocking else "WARN")
                lines.append(f"| {entity} | {c.name} | {result} | {c.detail} |")
        issues = [i for r in self.results for i in r.issues]
        if issues:
            lines += ["", "## Problems found", "", "| Entity | Row | Field | Rule | Message |"]
            lines.append("|---|---:|---|---|---|")
            for i in issues[:MAX_ISSUES_SHOWN]:
                lines.append(
                    f"| {i.entity} | {i.row or '-'} | {i.field or '-'} | {i.rule} | {i.message} |"
                )
            if len(issues) > MAX_ISSUES_SHOWN:
                lines.append(
                    f"\n...and {len(issues) - MAX_ISSUES_SHOWN} more (see the JSON report)."
                )
        return "\n".join(lines) + "\n"

    def write(self, directory: str | Path) -> tuple[Path, Path]:
        out = Path(directory)
        out.mkdir(parents=True, exist_ok=True)
        json_path, md_path = out / "quality_report.json", out / "quality_report.md"
        json_path.write_text(self.to_json(), encoding="utf-8")
        md_path.write_text(self.to_markdown(), encoding="utf-8")
        return json_path, md_path
