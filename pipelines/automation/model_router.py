"""Google-Gemini-only model routing with a persistent circuit breaker.

Fallback occurs only for temporary infrastructure failures (HTTP 502/503/504
and connection failures). Legal disagreements, unsupported claims, privacy or
authentication failures, malformed schemas and HTTP 429 quota exhaustion never
switch models. Every model attempt is a separate request digest, reservation
and usage-ledger entry.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import re
import tempfile
import urllib.error
import urllib.request
from pathlib import Path

# Phase 5B.8.2 private-pilot three-model routing.  The experimental inventory
# remains available for MacPherson's preserved Helium re-audit and for later
# experimentation, but is not part of the ordinary new-case chains.
WRITER_CHAIN = ("gemini-3.1-flash-lite", "gemini-3.5-flash-lite")
AUDITOR_CHAIN = ("gemini-3.5-flash-lite", "gemini-3.6-flash", "gemini-3.1-flash-lite")
APPROVED_WRITERS = set(WRITER_CHAIN)
APPROVED_AUDITORS = set(AUDITOR_CHAIN)
CHAIN = {"writer": WRITER_CHAIN, "auditor": AUDITOR_CHAIN}
COMPLEX_REASONING_MODEL = "gemini-3.6-flash"
EXPERIMENTAL_INVENTORY = (
    "gemini-helium",
    "gemini-4-hydrogen",
    "gemini-3.8-flash",
    "gemma-4-26b-a4b-it",
    "gemma-4-31b-it",
)
# Allowed independent auditor families for each writer/repair model family.
# The only experimental-model exception is MacPherson's preserved independent
# Helium re-audit.  It is scoped to that existing case and never authorises
# experimental auditors for any other case or any writer/repair path.
CASE_AUDITOR_EXCEPTIONS = {
    "CASE_1951_SC_MACPHERSON_APPANNA": ("gemini-helium",),
}
AUDITOR_INDEPENDENCE = {
    "gemini-3.1-flash-lite": ("gemini-3.5-flash-lite", "gemini-3.6-flash"),
    "gemini-3.5-flash-lite": ("gemini-3.1-flash-lite", "gemini-3.6-flash"),
    "gemini-3.6-flash": ("gemini-3.1-flash-lite", "gemini-3.5-flash-lite"),
}
ALIAS_GROUPS = {
    "gemini-3.1-flash-lite": {
        "gemini-3.1-flash-lite", "gemini-3.1-flash-lite-preview",
    },
    "gemini-3.5-flash-lite": {
        "gemini-3.5-flash-lite", "gemini-3.5-flash-lite-preview",
    },
    "gemini-3.6-flash": {
        "gemini-3.6-flash", "gemini-3.6-flash-preview",
    },
}
FAILURE_THRESHOLD = 3
COOLDOWN_MINUTES = 30
COOLDOWN = dt.timedelta(minutes=COOLDOWN_MINUTES)
TEMPORARY_PREFIXES = (
    "GEMINI_HTTP_502",
    "GEMINI_HTTP_503",
    "GEMINI_HTTP_504",
    "GEMINI_TRANSPORT_FAILED",
    "GEMINI_UNAVAILABLE",
)
# Verified request configuration per model. None omits the parameter; no
# top_p/top_k or thinking overrides are sent blindly.
MODEL_CONFIG = {
    "gemini-3.1-flash-lite": {"temperature": 0, "maxOutputTokens": 16384},
    "gemini-3.5-flash-lite": {"temperature": 0, "maxOutputTokens": 16384},
    "gemini-3.6-flash": {"temperature": 0, "maxOutputTokens": 16384},
    "gemini-3.8-flash": {"temperature": 0, "maxOutputTokens": 16384},
    "gemini-helium": {"temperature": 0, "maxOutputTokens": 16384},
    "gemini-4-hydrogen": {"temperature": 0, "maxOutputTokens": 16384},
}
ALL_ROUTABLE_MODELS = tuple(dict.fromkeys(
    WRITER_CHAIN + AUDITOR_CHAIN + (COMPLEX_REASONING_MODEL,) + EXPERIMENTAL_INVENTORY[:3]
))


def canonical_model_id(model: str) -> str:
    """Canonical family for independence checks, including common aliases."""
    value = str(model or "").strip()
    if not value:
        return ""
    value = value.split("models/")[-1]
    value = value.split("/")[-1]
    lowered = value.strip().lower()
    for family, aliases in ALIAS_GROUPS.items():
        if lowered in aliases:
            return family
    lowered = re.sub(r"[-_]0*1$", "", lowered)  # API version suffix, e.g. -001
    lowered = re.sub(r"-v\d+$", "", lowered)
    return lowered
CATALOGUE_URL = "https://generativelanguage.googleapis.com/v1beta"


def generation_config(model: str) -> dict:
    """Only parameters known to be supported for this model; never sampling guesses."""
    if model in MODEL_CONFIG:
        return dict(MODEL_CONFIG[model])
    # Unknown/placeholder model identifiers (synthetic tests): omit temperature
    # and sampling parameters rather than sending unsupported fields.
    return {"maxOutputTokens": 16384}


def is_temporary_failure(detail) -> bool:
    text = str(detail or "")
    return any(text == prefix or text.startswith(prefix + ":") for prefix in TEMPORARY_PREFIXES)


def _now() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


def _parse_ts(value):
    if not value:
        return None
    stamp = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=dt.UTC)
    return stamp


def require_catalogue_window():
    """Metadata refresh is a separate operation from legal case execution."""
    raise PermissionError("CATALOGUE_REFRESH_HOLD")


def verify_catalogue(models, api_key: str, folder: Path, *, opener=urllib.request.urlopen) -> dict:
    """Query the official catalogue and persist exact model verification facts."""
    require_catalogue_window()
    if not api_key:
        raise ValueError("GEMINI_API_KEY_MISSING")
    verification = {"verified_utc": _now().isoformat(timespec="seconds"), "models": {}}
    for model in models:
        entry = {"model_id": model, "available": False, "compatible": False,
                 "structured_json_supported": False, "free_tier": "not_exposed_by_api"}
        try:
            request = urllib.request.Request(
                f"{CATALOGUE_URL}/models/{model}", headers={"x-goog-api-key": api_key}
            )
            with opener(request, timeout=30) as reply:
                data = json.load(reply)
        except (urllib.error.HTTPError, OSError, ValueError):
            verification["models"][model] = entry
            continue
        methods = [method.removeprefix("models.") for method in data.get("supportedGenerationMethods", [])]
        limits_ok = (
            isinstance(data.get("inputTokenLimit"), int)
            and data["inputTokenLimit"] >= 200_000
            and isinstance(data.get("outputTokenLimit"), int)
            and data["outputTokenLimit"] >= 4_096
        )
        structured = "generateContent" in methods
        entry.update(
            available=True,
            display_name=data.get("displayName"),
            version=data.get("version"),
            methods=methods,
            input_token_limit=data.get("inputTokenLimit"),
            output_token_limit=data.get("outputTokenLimit"),
            thinking=bool(data.get("thinking")),
            temperature_supported=data.get("maxTemperature") is not None or data.get("temperature") is not None,
            structured_json_supported=structured,
            compatible=bool(
                {"generateContent", "countTokens"}.issubset(set(methods))
                and limits_ok
                and structured
            ),
        )
        verification["models"][model] = entry
    verification["free_tier_note"] = (
        "Official API does not expose billing tier. No billing account was activated; "
        "only the existing authorized key was queried."
    )
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = folder / "model-catalogue-verification.json"
    _write_private(path, verification)
    return verification


def _write_private(path: Path, payload: dict) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, indent=2, sort_keys=True, ensure_ascii=False)
            handle.write("\n")
        os.chmod(temp, 0o600)
        os.replace(temp, path)
    finally:
        try:
            os.unlink(temp)
        except OSError:
            pass


class ModelRouter:
    """Persistent Google-only failover with a three-failure, 30-minute breaker."""

    def __init__(self, folder: Path, *, now=None, chains=None):
        self.folder = Path(folder)
        self.now = now or _now
        self.chains = chains or CHAIN
        self.state_path = self.folder / "model-health.json"
        self.health = self._load(self.state_path)
        self.verification_path = self.folder / "model-catalogue-verification.json"
        self.verification = self._load(self.verification_path)

    @staticmethod
    def _load(path: Path) -> dict:
        if not path.is_file():
            return {}
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def _save_health(self):
        _write_private(self.state_path, self.health)

    def is_verified(self, model: str) -> bool:
        info = self.verification.get("models", {}).get(model)
        return bool(info and info.get("available") and info.get("compatible")
                    and info.get("structured_json_supported"))

    def _health_available(self, model: str, now) -> bool:
        info = self.health.get(model, {})
        until = _parse_ts(info.get("unavailable_until"))
        return until is None or until <= now

    def _independent_auditor(self, model: str, excluded_families: set[str]) -> bool:
        family = canonical_model_id(model)
        if family in excluded_families:
            return False
        allowed = None
        for excluded in excluded_families:
            if excluded in AUDITOR_INDEPENDENCE:
                options = set(AUDITOR_INDEPENDENCE[excluded])
                allowed = options if allowed is None else (allowed & options)
            elif excluded:
                # Unknown alias/model outside the matrix cannot audit the
                # draft it produced, but does not constrain the three-model set.
                return family != excluded
        return True if allowed is None else family in allowed

    def eligible(self, role: str, excluded_models=None):
        now = self.now()
        chain = self.chains.get(role, ())
        excluded = {canonical_model_id(item) for item in (excluded_models or []) if item}
        blocks = []
        for model in chain:
            if role == "writer" and model not in APPROVED_WRITERS:
                continue
            if role == "auditor" and model not in APPROVED_AUDITORS:
                continue
            if not self.is_verified(model):
                continue
            if not self._health_available(model, now):
                continue
            if role == "auditor" and not self._independent_auditor(model, excluded):
                continue
            blocks.append(model)
        return blocks

    def record_success(self, model: str):
        info = self.health.setdefault(model, {})
        info.update(consecutive_failures=0, unavailable_until=None,
                    last_success=self.now().isoformat(timespec="seconds"))
        self._save_health()

    def _model_entry(self, model: str) -> dict:
        return self.health.setdefault(model, {})

    def record_failure(self, model: str, detail: str = ""):
        now = self.now()
        entry = self._model_entry(model)
        failures = int(entry.get("consecutive_failures") or 0) + 1
        entry["consecutive_failures"] = failures
        entry["last_failure"] = now.isoformat(timespec="seconds")
        entry["last_error"] = str(detail)[:160]
        if failures >= FAILURE_THRESHOLD:
            entry["unavailable_until"] = (now + COOLDOWN).isoformat(timespec="seconds")
        self._save_health()
        return entry

    def seed_failures(self, model: str, count: int, last_failure: dt.datetime):
        entry = self._model_entry(model)
        entry["consecutive_failures"] = count
        entry["last_failure"] = last_failure.astimezone(dt.UTC).isoformat(timespec="seconds")
        entry["last_error"] = "Prior consecutive HTTP 503 failures (evidence-audit.jsonl + usage.sqlite)"
        if count >= FAILURE_THRESHOLD:
            entry["unavailable_until"] = (last_failure.astimezone(dt.UTC) + COOLDOWN).isoformat(timespec="seconds")
        self._save_health()

    def next_model(self, role: str, tried: set[str] | None = None,
                   writer_model: str | None = None, excluded_models=None,
                   preferred_model: str | None = None, case_id: str | None = None):
        """Select the next model; auditors are dynamically independent.

        ``writer_model`` plus ``excluded_models`` cover every model that
        generated or repaired the current draft, including aliases.  A
        ``preferred_model`` (for example MacPherson's preserved Helium
        auditor) is considered first only if it is verified, healthy, not
        excluded by identity/alias, and not already tried.  Preference never
        overrides independence or an adverse verdict.
        """
        tried = tried or set()
        tried_families = {canonical_model_id(item) for item in tried}
        if role == "auditor":
            excluded = set(excluded_models or [])
            if writer_model:
                excluded.add(writer_model)
            excluded_families = {canonical_model_id(item) for item in excluded if item}
            if preferred_model:
                family = canonical_model_id(preferred_model)
                allowed_preferred = (
                    preferred_model in APPROVED_AUDITORS
                    or preferred_model in CASE_AUDITOR_EXCEPTIONS.get(str(case_id or ""), ())
                )
                if allowed_preferred:
                    if preferred_model in APPROVED_AUDITORS:
                        independent = self._independent_auditor(preferred_model, excluded_families)
                    else:
                        # Narrow existing-case exception: still enforce identity
                        # and alias independence against every writer/repair model.
                        independent = family not in excluded_families
                    if (
                        preferred_model not in tried
                        and family not in tried_families
                        and family not in excluded_families
                        and self.is_verified(preferred_model)
                        and self._health_available(preferred_model, self.now())
                        and independent
                    ):
                        return preferred_model
            candidates = []
            for model in self.eligible("auditor", excluded_models=excluded):
                if model in tried or canonical_model_id(model) in tried_families:
                    continue
                candidates.append(model)
            return candidates[0] if candidates else None
        candidates = [model for model in self.eligible(role) if model not in tried]
        return candidates[0] if candidates else None

    def status(self):
        return {
            "eligible_writer": self.eligible("writer"),
            "eligible_auditor": self.eligible("auditor"),
            "health": self.health,
        }