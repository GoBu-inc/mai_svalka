"""CLI scraper: фасад парсера и точка входа `python -m scraper` (сплит F.3)."""
from __future__ import annotations

from .cli import DIALOG_TYPE_ORDER, _render_dialog_table, build_parser
from .cli.crawl_cmds import cmd_run
from .logging_setup import get_logger, setup_logging

logger = get_logger("cli")


def main(argv: list[str] | None = None) -> int:
    setup_logging()
    args = build_parser().parse_args(argv)
    return int(args.func(args) or 0)


__all__ = [
    "DIALOG_TYPE_ORDER",
    "_render_dialog_table",
    "build_parser",
    "cmd_run",
    "main",
]

if __name__ == "__main__":
    raise SystemExit(main())
