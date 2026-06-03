"""Profile / Locale / Units subcommands (S02).

Subcommands:
    profile name       -> get_full_name (display name)
    profile units      -> get_unit_system + measurement/temperature prefs
    profile user       -> get_user_profile (raw; carries numeric profile id)
    profile settings   -> get_userprofile_settings (raw; tz/locale/formats)
    profile build [--save]
                       -> assemble the canonical Athlete Profile (§7.1) and,
                          with --save, merge-write memory/garmin/athlete_profile.json

Unit conventions: see knowledge/garmin/units.md. The athlete's own display name
is allowed in the profile object (it's their own profile); we never store tokens.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .. import client_factory, memstore
from ..jsonio import success_envelope

ATHLETE_PROFILE_FILE = "athlete_profile.json"


# ------------------------------- helpers --------------------------------- #


def _client(args: Any) -> Any:
    return client_factory.login_with_tokens(args.account, retries=args.retries)


def _resolve_timezone(settings: dict[str, Any], user_profile: dict[str, Any]) -> str | None:
    """Timezone lives in userprofile_settings.timeZone (verified live)."""
    tz = settings.get("timeZone")
    if tz:
        return tz
    # Fallback: some payloads carry it under userData.
    ud = (user_profile or {}).get("userData") or {}
    return ud.get("timeZone")


def _resolve_profile_id(user_profile: dict[str, Any]) -> Any:
    """Numeric Garmin profile id (used for gear ops) lives at user_profile.id."""
    if not isinstance(user_profile, dict):
        return None
    return user_profile.get("id")


def _derive_temperature_unit(settings: dict[str, Any]) -> str:
    """Temperature unit.

    Garmin's profile payloads (get_userprofile_settings / get_user_profile)
    carry NO distinct temperature-preference field — verified against the live
    account 2026-06 (only measurementSystem, *Format, golf*Unit and
    hydrationMeasurementUnit exist). So we DERIVE it from the measurement
    system: metric -> Celsius, statute/imperial -> Fahrenheit. Callers mark this
    value as `temperature_unit_derived: True`. If Garmin ever exposes a real
    temperature field, prefer it here before falling back to this derivation.
    """
    return "C" if settings.get("measurementSystem") == "metric" else "F"


def _format_key(fmt: Any) -> Any:
    """userprofile_settings format fields are dicts with a formatKey, or scalars."""
    if isinstance(fmt, dict):
        return fmt.get("formatKey")
    return fmt


# ------------------------------- handlers -------------------------------- #


def cmd_profile_name(args: Any) -> dict[str, Any]:
    client = _client(args)
    name = client.get_full_name()
    warnings = [] if name else ["display name unavailable from Garmin profile"]
    return success_envelope(
        "profile name",
        args.account,
        {"display_name": name},
        warnings=warnings,
        partial=not bool(name),
    )


def cmd_profile_units(args: Any) -> dict[str, Any]:
    client = _client(args)
    unit_system = client.get_unit_system()
    settings = client.get_userprofile_settings() or {}
    data = {
        "unit_system": unit_system,
        "measurement_system": settings.get("measurementSystem"),
        "preferred_locale": settings.get("preferredLocale"),
        "time_format": _format_key(settings.get("timeFormat")),
        "date_format": _format_key(settings.get("dateFormat")),
        "number_format": settings.get("numberFormat"),
        "power_format": _format_key(settings.get("powerFormat")),
        "heart_rate_format": _format_key(settings.get("heartRateFormat")),
        # FALLBACK: Garmin's get_userprofile_settings / get_user_profile payloads
        # carry NO distinct temperature-unit field (verified live 2026-06: keys
        # are measurementSystem, *Format, golf*Unit, hydrationMeasurementUnit —
        # nothing temperature-specific). We therefore DERIVE it from the
        # measurement system (metric -> C, else F). If a future Garmin payload
        # exposes a real temperature preference, read it here instead.
        "temperature_unit": _derive_temperature_unit(settings),
        "temperature_unit_derived": True,
    }
    warnings = []
    if not unit_system and not settings.get("measurementSystem"):
        warnings.append("unit system unavailable from Garmin profile")
    return success_envelope(
        "profile units", args.account, data, warnings=warnings, partial=bool(warnings)
    )


def cmd_profile_user(args: Any) -> dict[str, Any]:
    client = _client(args)
    user_profile = client.get_user_profile() or {}
    return success_envelope(
        "profile user",
        args.account,
        {"profile_id": _resolve_profile_id(user_profile), "user_profile": user_profile},
    )


def cmd_profile_settings(args: Any) -> dict[str, Any]:
    client = _client(args)
    settings = client.get_userprofile_settings() or {}
    return success_envelope("profile settings", args.account, {"settings": settings})


def cmd_profile_build(args: Any) -> dict[str, Any]:
    """Assemble the canonical Athlete Profile (§7.1) from the profile endpoints."""
    client = _client(args)

    # Each fetch is best-effort: a missing endpoint degrades, not aborts.
    warnings: list[str] = []
    availability: dict[str, str] = {}

    def _try(metric: str, fn: Any, default: Any = None) -> Any:
        try:
            val = fn()
        except Exception as exc:  # noqa: BLE001 - degrade gracefully (S32)
            warnings.append(f"{metric} unavailable: {type(exc).__name__}")
            availability[metric] = "unavailable"
            return default
        availability[metric] = "available" if val not in (None, {}, []) else "unavailable"
        if val in (None, {}, []):
            warnings.append(f"{metric} unavailable from Garmin profile")
        return val

    display_name = _try("display_name", client.get_full_name)
    unit_system = _try("unit_system", client.get_unit_system)
    settings = _try("settings", client.get_userprofile_settings, default={}) or {}
    user_profile = _try("user_profile", client.get_user_profile, default={}) or {}

    timezone = _resolve_timezone(settings, user_profile)
    availability["timezone"] = "available" if timezone else "unavailable"
    if not timezone:
        warnings.append("timezone unavailable from Garmin profile")

    profile_id = _resolve_profile_id(user_profile)
    availability["profile_id"] = "available" if profile_id is not None else "unavailable"

    measurement_prefs = {
        "measurement_system": settings.get("measurementSystem"),
        "time_format": _format_key(settings.get("timeFormat")),
        "date_format": _format_key(settings.get("dateFormat")),
        "number_format": settings.get("numberFormat"),
        "power_format": _format_key(settings.get("powerFormat")),
        "heart_rate_format": _format_key(settings.get("heartRateFormat")),
        # See _derive_temperature_unit: Garmin exposes no distinct temperature
        # field, so this is DERIVED from the measurement system (fallback).
        "temperature_unit": _derive_temperature_unit(settings),
        "temperature_unit_derived": True,
    }

    # gear-ops display name (the GUID-style displayName from settings) is distinct
    # from the human display name (get_full_name).
    gear_display_name = settings.get("displayName")

    athlete_profile = {
        "garmin_profile_id": profile_id,
        "display_name": display_name,
        "gear_display_name": gear_display_name,
        "unit_system": unit_system or settings.get("measurementSystem"),
        "timezone": timezone,
        "locale": settings.get("preferredLocale"),
        "measurement_prefs": measurement_prefs,
    }

    # confidence reflects data completeness of the identity-critical fields.
    critical = [profile_id, athlete_profile["unit_system"], timezone]
    present = sum(1 for c in critical if c not in (None, "", {}))
    confidence = "high" if present == 3 else "medium" if present >= 2 else "low"

    header = memstore.common_header("garmin-profile", confidence, availability)
    profile_obj = {**header, "athlete_profile": athlete_profile}

    saved_path: str | None = None
    if getattr(args, "save", False):
        path = memstore.memory_path(ATHLETE_PROFILE_FILE)
        merged = memstore.merge_and_write(path, profile_obj)
        profile_obj = merged
        saved_path = str(path)

    data = {
        "athlete_profile": profile_obj["athlete_profile"],
        "confidence": confidence,
        "data_availability": availability,
        "saved": saved_path is not None,
        "saved_path": saved_path,
    }
    return success_envelope(
        "profile build",
        args.account,
        data,
        params={"save": bool(getattr(args, "save", False))},
        warnings=warnings,
        partial=bool(warnings),
    )


# ------------------------------ registration ----------------------------- #


def register(subparsers: Any, common: Any = None) -> dict[str, Any]:
    parents = [common] if common is not None else []
    handlers: dict[str, Any] = {}

    p = subparsers.add_parser(
        "profile",
        help="Athlete profile: name, units, timezone, locale, measurement prefs (S02)",
        parents=parents,
    )
    sub = p.add_subparsers(dest="subcommand", metavar="<subcommand>")

    p_name = sub.add_parser("name", help="Display name (get_full_name)", parents=parents)
    p_name.set_defaults(_handler=cmd_profile_name)

    p_units = sub.add_parser(
        "units", help="Unit system + measurement/temperature prefs", parents=parents
    )
    p_units.set_defaults(_handler=cmd_profile_units)

    p_user = sub.add_parser(
        "user", help="Raw user profile (carries numeric profile id)", parents=parents
    )
    p_user.set_defaults(_handler=cmd_profile_user)

    p_settings = sub.add_parser(
        "settings", help="Raw userprofile settings (tz/locale/formats)", parents=parents
    )
    p_settings.set_defaults(_handler=cmd_profile_settings)

    p_build = sub.add_parser(
        "build",
        help="Assemble the canonical Athlete Profile (§7.1); --save persists it",
        parents=parents,
    )
    p_build.add_argument(
        "--save",
        action="store_true",
        help="Merge-write memory/garmin/athlete_profile.json (read-existing-then-merge)",
    )
    p_build.set_defaults(_handler=cmd_profile_build)

    handlers["profile"] = _dispatch_profile
    return handlers


def _dispatch_profile(args: Any) -> dict[str, Any]:
    from .. import errors

    handler = getattr(args, "_handler", None)
    if handler is None:
        raise errors.BadInputError(
            "profile requires a subcommand: name | units | user | settings | build"
        )
    return handler(args)
