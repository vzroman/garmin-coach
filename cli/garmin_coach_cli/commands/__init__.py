"""Command registry. Sub-phases register their subcommands here.

Each command module exposes:
    register(subparsers, common=None) -> dict[str, Callable]
        Adds its argparse subparser(s) (passing parents=[common] so the global
        flags parse before OR after the subcommand) and RETURNS a mapping of
        {command_name: dispatch_handler}. __main__.build_parser() merges these
        maps into the top-level handler table.
and a handler `def cmd_<name>(args) -> dict` returning a JSON envelope.

The registry is a simple list of register_fns so SP2+ can append
profile/harvest/readiness/load/baseline/activity/goals/raw without editing
the dispatch core.
"""

from __future__ import annotations

from . import (
    activity,
    alerts,
    audit,
    auth,
    baseline,
    body,
    checkin,
    consent,
    devices,
    gear,
    goals,
    harvest,
    health,
    load,
    multisport,
    plan,
    profile,
    progress,
    race,
    raw,
    readiness,
    recovery,
    workout,
)

# Ordered list of command-group registrars. Append new groups here.
REGISTRARS = [
    auth.register,
    profile.register,
    harvest.register,
    readiness.register,
    load.register,
    recovery.register,
    health.register,
    body.register,
    race.register,
    progress.register,
    activity.register,
    multisport.register,
    devices.register,
    gear.register,
    goals.register,
    baseline.register,
    workout.register,
    plan.register,
    checkin.register,
    alerts.register,
    consent.register,
    audit.register,
    raw.register,
]
