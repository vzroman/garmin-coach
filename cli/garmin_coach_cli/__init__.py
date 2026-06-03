"""garmin_coach_cli — non-interactive Garmin Connect data-access CLI (`gcoach`).

Phase 1 surface: auth/session (login, status, whoami, logout). The command
registry in `__main__` is built to be extended by later sub-phases (profile,
harvest, readiness, load, baseline, activity, goals, raw) without touching the
dispatch core.
"""

__version__ = "0.1.0"
