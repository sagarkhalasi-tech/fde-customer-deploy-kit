"""Command line entry point for the kit."""

from __future__ import annotations

import argparse
from collections.abc import Sequence

from fde_kit import __version__


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="fde-kit",
        description="Onboard an enterprise customer onto a data/AI platform.",
    )
    parser.add_argument("--version", action="version", version=f"fde-kit {__version__}")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    parser.parse_args(argv)
    parser.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
