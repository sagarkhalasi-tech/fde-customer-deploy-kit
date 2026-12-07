"""The docs are part of the product. These tests keep them honest."""

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
DOCS = [ROOT / "README.md", *sorted((ROOT / "docs").glob("*.md"))]


def mermaid_blocks(text: str) -> list[str]:
    return re.findall(r"```mermaid\n(.*?)```", text, flags=re.DOTALL)


def test_readme_has_three_diagrams_with_the_right_topics():
    blocks = mermaid_blocks((ROOT / "README.md").read_text())
    assert len(blocks) >= 3
    joined = "\n".join(blocks)
    assert "Connectors" in joined  # architecture
    assert "Quality gate" in joined  # onboarding flow
    assert "GitHub Actions" in joined  # deployment and CI flow
    for block in blocks:
        assert block.strip().split()[0] in {"flowchart", "graph", "sequenceDiagram"}


@pytest.mark.parametrize("doc", DOCS, ids=lambda p: p.name)
def test_relative_links_point_to_real_files(doc):
    links = re.findall(r"\]\(([^)#]+)(?:#[^)]*)?\)", doc.read_text())
    for link in links:
        if link.startswith(("http://", "https://", "mailto:")):
            continue
        assert (doc.parent / link).exists(), f"{doc.name} links to missing {link}"


def test_readme_sections_for_fde_work_and_quickstart():
    text = (ROOT / "README.md").read_text()
    for heading in (
        "## What an FDE does",
        "## Quickstart",
        "## Architecture",
        "## Onboarding flow",
    ):
        assert heading in text


def test_every_cli_command_in_the_docs_exists():
    from fde_kit.cli import build_parser

    commands = set(build_parser()._subparsers._group_actions[0].choices)  # type: ignore[union-attr]
    used = set()
    for doc in DOCS:
        used |= set(re.findall(r"fde-kit (?:--\S+ \S+ )*([a-z][a-z-]+)", doc.read_text()))
    assert (used & {"run", "serve", "customers", "suggest-mapping", "mock-api"}) <= commands
    assert {"run", "suggest-mapping", "serve", "customers"} <= used


def test_checklist_has_checkboxes_in_every_section():
    text = (ROOT / "docs" / "go-live-checklist.md").read_text()
    sections = [s for s in text.split("\n## ")[1:]]
    assert len(sections) >= 5
    assert all("- [ ]" in s for s in sections)


def test_demo_script_runs_end_to_end(tmp_path):
    env = {
        **os.environ,
        "DEMO_PAUSE": "0",
        "DEMO_OUT": str(tmp_path),
        "FDE_KIT": f"{sys.executable} -m fde_kit.cli",
    }
    result = subprocess.run(
        ["bash", str(ROOT / "scripts" / "demo.sh")],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert result.returncode == 0, result.stderr
    out = result.stdout
    assert out.count("STEP ") == 8
    assert "result: PASSED" in out
    assert "exit code: 1" in out  # the production gate stopped the strict run
    assert (tmp_path / "acme-retail" / "quality_report.md").exists()
    assert (tmp_path / "globex-telecom" / "clean_ticket.jsonl").exists()
