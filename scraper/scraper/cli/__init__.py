"""CLI-подкоманды scraper (ООП-сплит F.3)."""
from __future__ import annotations

import argparse

from .crawl_cmds import register_crawl_commands
from .discovery_cmds import register_discovery_commands
from .maintenance_cmds import register_maintenance_commands
from .sveden_cmds import register_sveden_commands
from .tg_cmds import DIALOG_TYPE_ORDER, _render_dialog_table, register_tg_commands


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="scraper", description="Сбор знаний МАИ")
    sub = parser.add_subparsers(dest="command", required=True)
    register_crawl_commands(sub)
    register_sveden_commands(sub)
    register_discovery_commands(sub)
    register_tg_commands(sub)
    register_maintenance_commands(sub)
    return parser


__all__ = [
    "DIALOG_TYPE_ORDER",
    "_render_dialog_table",
    "build_parser",
]
