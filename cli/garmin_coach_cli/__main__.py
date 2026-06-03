"""gcoach entrypoint — argparse dispatch with an extensible command registry.

Global flags:
    --json / --no-json   machine-readable output (default: JSON on)
    --account NAME       token-store account (default: "default")
    --retries N          bounded connection retries (default: 2)

SP1 subcommands: login, status, whoami, logout. Later sub-phases register
additional command groups via garmin_coach_cli.commands.REGISTRARS.
"""

from __future__ import annotations

import argparse
import sys
from typing import Any

from . import __version__, errors
from .jsonio import emit, error_envelope


def _add_global_flags(p: argparse.ArgumentParser) -> None:
    """Attach the global flags (--json/--no-json/--account/--retries).

    These live on a shared parent parser passed via parents=[common] to BOTH the
    top-level parser AND every subparser, so they parse whether they appear
    before OR after the subcommand:  `gcoach --account X status` and
    `gcoach status --account X` are equivalent (SP1 review S1 fix).
    """
    p.add_argument(
        "--json",
        dest="json",
        action="store_true",
        default=True,
        help="Emit JSON (default)",
    )
    p.add_argument(
        "--no-json",
        dest="json",
        action="store_false",
        help="Emit human-readable text instead of JSON",
    )
    p.add_argument(
        "--account",
        default="default",
        help="Token-store account name (default: default)",
    )
    p.add_argument(
        "--retries",
        type=int,
        default=2,
        help="Bounded connection retries (default: 2; auth/rate-limit never retried)",
    )


def build_parser() -> tuple[argparse.ArgumentParser, dict[str, Any]]:
    # Shared parent carrying the global flags; add_help=False so it doesn't
    # collide with each subparser's own -h.
    common = argparse.ArgumentParser(add_help=False)
    _add_global_flags(common)

    parser = argparse.ArgumentParser(
        prog="gcoach",
        description="Non-interactive Garmin Connect data-access CLI for coaching skills.",
        parents=[common],
    )
    parser.add_argument("--version", action="version", version=f"gcoach {__version__}")

    subparsers = parser.add_subparsers(dest="command", metavar="<command>")

    # Build the handler map from the command registry. Each registrar receives
    # the shared parent so it can pass parents=[common] to its subparsers.
    from . import commands

    handlers: dict[str, Any] = {}
    for register in commands.REGISTRARS:
        handlers.update(register(subparsers, common))

    return parser, handlers


def main(argv: list[str] | None = None) -> int:
    parser, handlers = build_parser()
    args = parser.parse_args(argv)

    if not args.command:
        parser.print_help()
        return errors.EXIT_BAD_INPUT

    handler = handlers.get(args.command)
    if handler is None:  # pragma: no cover - argparse guards this
        parser.error(f"unknown command: {args.command}")
        return errors.EXIT_BAD_INPUT

    account = getattr(args, "account", "default")
    try:
        envelope = handler(args)
    except errors.GcoachError as exc:
        emit(
            error_envelope(args.command, account, exc.error_kind, exc.message, exc.retry_after),
            as_json=args.json,
        )
        return exc.exit_code
    except KeyboardInterrupt:  # pragma: no cover
        return 130
    except Exception as exc:  # noqa: BLE001 - last-resort guard
        mapped = errors.map_library_exception(exc)
        emit(
            error_envelope(args.command, account, mapped.error_kind, mapped.message, mapped.retry_after),
            as_json=args.json,
        )
        return mapped.exit_code

    emit(envelope, as_json=args.json)
    return errors.EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
