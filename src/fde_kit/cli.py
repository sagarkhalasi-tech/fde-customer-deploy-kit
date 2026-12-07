"""Command line entry point for the kit."""

from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Sequence
from pathlib import Path

from fde_kit import __version__
from fde_kit.models import KitError
from fde_kit.observability import configure_logging


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="fde-kit",
        description="Onboard an enterprise customer onto a data/AI platform.",
    )
    parser.add_argument("--version", action="version", version=f"fde-kit {__version__}")
    parser.add_argument("--root", default=".", help="project folder with customers/ and configs/")
    parser.add_argument(
        "--env",
        default=os.environ.get("FDE_ENV", "dev"),
        help="dev, staging or prod (default: $FDE_ENV or dev)",
    )
    sub = parser.add_subparsers(dest="command")

    sub.add_parser("customers", help="list the customers in this project")

    run = sub.add_parser("run", help="run the onboarding pipeline for one customer")
    run.add_argument("customer")
    run.add_argument("--out", help="folder for reports (default: reports/<customer>)")
    run.add_argument("--use-mock-api", action="store_true", help="serve REST sources in-process")
    run.add_argument("--no-classify", action="store_true", help="skip LLM ticket classification")
    run.add_argument("--strict", action="store_true", help="exit with code 1 if the run failed")

    suggest = sub.add_parser("suggest-mapping", help="ask the LLM to draft a mapping file")
    suggest.add_argument("file", help="a CSV, JSON or JSONL sample from the customer")
    suggest.add_argument("--entity", default="customer", choices=["customer", "ticket"])
    suggest.add_argument("--records-key", help="key that holds the list in a JSON file")

    serve = sub.add_parser("serve", help="start the FastAPI service")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8000)

    mock = sub.add_parser("mock-api", help="serve a customer's sample REST API")
    mock.add_argument("customer")
    mock.add_argument("--port", type=int, default=8099)
    mock.add_argument("--host", default="127.0.0.1")
    return parser


def _cmd_customers(args: argparse.Namespace) -> int:
    folder = Path(args.root) / "customers"
    names = sorted(p.name for p in folder.iterdir() if p.is_dir()) if folder.is_dir() else []
    print("\n".join(names) if names else "no customers found")
    return 0


def _cmd_run(args: argparse.Namespace) -> int:
    from fde_kit.config import load_settings
    from fde_kit.mock_api import mock_client_for
    from fde_kit.pipeline import run_pipeline

    settings = load_settings(args.customer, args.env, root=Path(args.root))
    configure_logging(settings.logging.level, settings.logging.format)
    client = mock_client_for(settings.base_dir / "data") if args.use_mock_api else None
    run = run_pipeline(settings, http_client=client, classify=False if args.no_classify else None)
    out = run.write(args.out or Path("reports") / args.customer)

    summary = run.summary()
    print(f"customer: {summary['customer']}  env: {summary['env']}")
    for s in run.sources:
        note = f"  ERROR: {s.error}" if s.error else ""
        counts = f"rows={s.rows:<4} clean={s.clean:<4} rejected={s.rejected}"
        print(f"  {s.name:<22} {s.entity:<9} {counts}{note}")
    print(f"result: {'PASSED' if run.passed else 'FAILED'}")
    for reason in summary["reasons"]:
        print(f"  - {reason}")
    print(f"reports written to {out}")
    return 1 if args.strict and not run.passed else 0


def _cmd_suggest(args: argparse.Namespace) -> int:
    from fde_kit.assist import suggest_mappings, suggestions_to_yaml
    from fde_kit.config import load_base_settings
    from fde_kit.connectors import CsvConnector, JsonConnector, read_all
    from fde_kit.llm import build_provider

    path = Path(args.file)
    if path.suffix == ".csv":
        rows = read_all(CsvConnector(path))
    else:
        rows = read_all(JsonConnector(path, records_key=args.records_key))
    provider = build_provider(load_base_settings(args.env, root=Path(args.root)).llm)
    suggestions = suggest_mappings(provider, args.entity, rows[:20])
    for s in suggestions:
        print(f"# {s.target:<15} <- {s.source:<18} confidence {s.confidence:.2f}", file=sys.stderr)
    print(suggestions_to_yaml(args.entity, suggestions))
    return 0


def _cmd_serve(args: argparse.Namespace) -> int:
    import uvicorn

    from fde_kit.api import create_app
    from fde_kit.config import load_base_settings

    logging_settings = load_base_settings(args.env, root=Path(args.root)).logging
    configure_logging(logging_settings.level, logging_settings.format)
    uvicorn.run(create_app(args.root, args.env), host=args.host, port=args.port)
    return 0


def _cmd_mock_api(args: argparse.Namespace) -> int:
    import uvicorn

    from fde_kit.mock_api import create_mock_api, load_tickets

    path = Path(args.root) / "customers" / args.customer / "data" / "api_tickets.json"
    uvicorn.run(create_mock_api(load_tickets(path)), host=args.host, port=args.port)
    return 0


COMMANDS = {
    "customers": _cmd_customers,
    "run": _cmd_run,
    "suggest-mapping": _cmd_suggest,
    "serve": _cmd_serve,
    "mock-api": _cmd_mock_api,
}


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not args.command:
        parser.print_help()
        return 0
    try:
        return COMMANDS[args.command](args)
    except (KitError, FileNotFoundError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
