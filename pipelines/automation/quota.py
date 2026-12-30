"""Configurable Google Gemini quota manager for the private automation pipeline.

Supports requests/minute, input-tokens/minute, requests/day, per-model and
shared project ceilings, provider reset schedules, an expenditure ceiling and
adaptive concurrency settings.

An optional ``shared_ledger`` block makes several ledgers (for example the
production legal-pilot ledger and the benchmark ledger) part of one atomic
shared-budget group.  A file lock serialises every reservation in the group and
usage is summed across all member ledgers, so an isolated ledger can never be
mistaken for additional provider capacity.
"""

from __future__ import annotations

import datetime as dt
import fcntl
import hashlib
import json
import math
import os
import sqlite3
import tempfile
from contextlib import contextmanager
from pathlib import Path
from zoneinfo import ZoneInfo

DEFAULT_CONFIG = {
    "provider": "google_gemini",
    "currency": "INR",
    "expenditure_ceiling": 0,
    "paid_fallback_allowed": False,
    "target_fraction": 0.8,
    "reset": {"day_offset_minutes": 0, "hour": 0},
    "shared": {
        "requests_per_day": 8,
        "requests_per_minute": 8,
        "input_tokens_per_minute": 500_000,
        "confirmed": False,
    },
    "shared_project": {
        "requests_per_day": None,
        "requests_per_minute": None,
        "input_tokens_per_minute": None,
        "confirmed": False,
        "note": "Unconfirmed shared project limits; model quotas are not assumed additive.",
    },
    "credential_binding": {
        "enforce": False,
        "fingerprint_sha256": None,
        "fallback_ceiling": 8,
        "env_file": None,
        "status": "UNBOUND",
    },
    "shared_ledger": {
        "enabled": False,
        "ledger_paths": [],
        "lock_path": None,
        "note": "When enabled, all listed ledgers share one atomic budget and are never additive.",
    },
    "provider_reset": {
        "timezone": "America/Los_Angeles",
        "hour": 0,
        "note": "Google AI Studio RPD resets at midnight Pacific time, independent of internal UTC accounting.",
    },
    "models": {},
    "concurrency": {"start": 2, "max": 4, "adaptive": True},
    "note": (
        "Ceiling held at 8/day until Google AI Studio per-project quota is "
        "confirmed and a higher ceiling is explicitly approved."
    ),
}


def _deep_merge(base: dict, update: dict) -> dict:
    result = json.loads(json.dumps(base))
    for key, value in (update or {}).items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = _deep_merge(result[key], value)
        else:
            result[key] = value
    return result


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


def _used_on(events, calls, day):
    # A legacy reservation can be present only in calls while a later attempt
    # exists only in events. Count their union, once per physical key.
    return len({k for rows in (events, calls) for k, item in rows.items() if item.get("day") == day})


class QuotaManager:
    def __init__(self, folder, *, day_limit_override=None, config_path=None,
                 create=True, now=None):
        self.folder = Path(folder)
        self.path = self.folder / "usage.sqlite"
        self.config_path = Path(config_path) if config_path else self.folder / "quota-config.json"
        self.now = now or (lambda: dt.datetime.now(dt.UTC))
        self.day_limit_override = day_limit_override
        stored = {}
        if self.config_path.is_file():
            try:
                stored = json.loads(self.config_path.read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                raise ValueError("INVALID_QUOTA_CONFIG") from exc
            if not isinstance(stored, dict):
                raise ValueError("INVALID_QUOTA_CONFIG")
        self.config = _deep_merge(DEFAULT_CONFIG, stored)
        fraction = float(self.config["target_fraction"])
        if not 0 < fraction <= 1:
            raise ValueError("INVALID_QUOTA_TARGET")
        if create and not self.config_path.exists():
            self.folder.mkdir(mode=0o700, parents=True, exist_ok=True)
            _write_private(self.config_path, self.config)
        if self.path.is_file():
            self._backfill_legacy_calls()

    # -- configuration helpers --------------------------------------------

    def day_key(self, moment=None) -> str:
        moment = moment or self.now()
        reset = self.config.get("reset", {})
        shifted = moment.astimezone(dt.UTC) + dt.timedelta(
            minutes=int(reset.get("day_offset_minutes", 0)),
            hours=-int(reset.get("hour", 0)),
        )
        return shifted.date().isoformat()

    def provider_day_key(self, moment=None) -> str:
        moment = moment or self.now()
        reset = self.config.get("provider_reset", {})
        timezone = reset.get("timezone") or "UTC"
        local = moment.astimezone(ZoneInfo(timezone))
        local = local - dt.timedelta(hours=int(reset.get("hour", 0)))
        return local.date().isoformat()

    def target_multiplier(self, confirmed: bool) -> float:
        if not confirmed:
            return 1.0
        return float(self.config.get("target_fraction", 0.8)) or 0.8

    def effective_limit(self, limit, confirmed=False):
        if limit is None:
            return None
        if float(limit) <= 0:
            return 0
        value = float(limit) * self.target_multiplier(confirmed)
        return max(1, math.floor(value))

    def credential_status(self) -> dict:
        """Compare the effective credential with the private bound fingerprint.

        Returns only a state/source label, never key material or the full hash.
        """
        binding = self.config.get("credential_binding") or {}
        expected = str(binding.get("fingerprint_sha256") or "").strip().casefold()
        if not expected:
            return {"state": "UNBOUND"}
        env_fps = {}
        for name in ("GEMINI_API_KEY", "GOOGLE_API_KEY"):
            value = (os.environ.get(name) or "").strip()
            if value:
                env_fps[name] = hashlib.sha256(value.encode("utf-8")).hexdigest()
        if len(set(env_fps.values())) > 1:
            return {"state": "ENV_CONFLICT", "source": ",".join(sorted(env_fps))}
        fingerprint = next(iter(env_fps.values()), None)
        source = ",".join(sorted(env_fps)) if env_fps else None
        if fingerprint is None:
            env_file = binding.get("env_file")
            if env_file:
                path = Path(env_file).expanduser()
                if path.is_file():
                    for line in path.read_text(encoding="utf-8").splitlines():
                        if line.startswith(("GEMINI_API_KEY=", "GOOGLE_API_KEY=")):
                            value = line.split("=", 1)[1].strip().strip('"').strip("'")
                            if value:
                                fingerprint = hashlib.sha256(value.encode("utf-8")).hexdigest()
                                source = f"env_file:{path.name}"
                                break
        if fingerprint is None:
            return {"state": "NO_CREDENTIAL"}
        return {"state": "MATCH" if fingerprint == expected else "MISMATCH", "source": source}

    def shared_limit(self, key: str):
        configured = int(self.config["shared"][key])
        if key == "requests_per_day" and self.day_limit_override is not None:
            value = min(int(self.day_limit_override),
                        self.effective_limit(configured, bool(self.config["shared"].get("confirmed"))))
        else:
            value = self.effective_limit(configured, bool(self.config["shared"].get("confirmed")))
        binding = self.config.get("credential_binding") or {}
        if key == "requests_per_day" and binding.get("enforce"):
            status = self.credential_status()
            if status.get("state") != "MATCH":
                value = min(value, int(binding.get("fallback_ceiling", 8)))
        return value

    def model_limit(self, model: str, key: str):
        entry = (self.config.get("models") or {}).get(model) or {}
        if key not in entry or entry[key] is None:
            return None
        return self.effective_limit(entry[key], bool(entry.get("confirmed", False)))

    # -- shared-ledger coordination ---------------------------------------

    def shared_ledger_enabled(self) -> bool:
        block = self.config.get("shared_ledger") or {}
        return bool(block.get("enabled"))

    def ledger_paths(self) -> list[Path]:
        block = self.config.get("shared_ledger") or {}
        paths = []
        if self.shared_ledger_enabled():
            for item in block.get("ledger_paths") or []:
                candidate = Path(item).expanduser()
                if candidate not in paths:
                    paths.append(candidate)
        if self.path not in paths:
            paths.insert(0, self.path)
        return paths

    @contextmanager
    def _shared_lock(self):
        if not self.shared_ledger_enabled():
            yield
            return
        block = self.config.get("shared_ledger") or {}
        lock_path = Path(block.get("lock_path") or (self.folder / "quota-shared.lock")).expanduser()
        lock_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
        try:
            os.fchmod(fd, 0o600)
            fcntl.flock(fd, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)

    # -- database ----------------------------------------------------------

    def _connect(self, path: Path | None = None):
        target = Path(path) if path is not None else self.path
        target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        db = sqlite3.connect(target, timeout=30)
        db.execute("PRAGMA busy_timeout=30000")
        return db

    @staticmethod
    def _ensure(db):
        db.execute(
            "CREATE TABLE IF NOT EXISTS calls (key TEXT PRIMARY KEY, day TEXT, role TEXT)"
        )
        db.execute(
            "CREATE TABLE IF NOT EXISTS quota_events ("
            "key TEXT PRIMARY KEY, ts REAL, day TEXT, provider_day TEXT, role TEXT, "
            "model TEXT, tokens INTEGER, cost_inr REAL NOT NULL DEFAULT 0, "
            "logical_key TEXT, attempt INTEGER)"
        )
        columns = {row[1] for row in db.execute("PRAGMA table_info(quota_events)")}
        if "cost_inr" not in columns:
            db.execute(
                "ALTER TABLE quota_events ADD COLUMN cost_inr REAL NOT NULL DEFAULT 0"
            )
        if "provider_day" not in columns:
            db.execute(
                "ALTER TABLE quota_events ADD COLUMN provider_day TEXT"
            )
        if "logical_key" not in columns:
            db.execute("ALTER TABLE quota_events ADD COLUMN logical_key TEXT")
        if "attempt" not in columns:
            db.execute("ALTER TABLE quota_events ADD COLUMN attempt INTEGER")
        db.execute(
            "CREATE TABLE IF NOT EXISTS quota_meta (key TEXT PRIMARY KEY, value TEXT)"
        )
        db.execute("CREATE INDEX IF NOT EXISTS quota_events_ts ON quota_events(ts)")
        db.execute("CREATE INDEX IF NOT EXISTS quota_events_day ON quota_events(day)")

    def _backfill_legacy_calls(self):
        """Carry pre-quota-event reservations into quota_events without resetting them."""
        tasks_dir = self.folder / "tasks"
        if not tasks_dir.is_dir():
            return
        db = self._connect()
        try:
            self._ensure(db)
            missing = db.execute(
                "SELECT c.key, c.day, c.role FROM calls c "
                "LEFT JOIN quota_events q ON q.key = c.key WHERE q.key IS NULL"
            ).fetchall()
            changed = False
            for key, day, role in missing:
                path = tasks_dir / f"{key}.json"
                if not path.is_file():
                    continue
                try:
                    task = json.loads(path.read_text(encoding="utf-8"))
                    moment = dt.datetime.fromtimestamp(path.stat().st_mtime, tz=dt.UTC)
                    provider_day = self.provider_day_key(moment)
                    model = task.get("model") or role
                    tokens = max(1, len(json.dumps(task.get("input", {}), ensure_ascii=False)) // 4)
                    db.execute(
                        "INSERT OR IGNORE INTO quota_events"
                        "(key, ts, day, provider_day, role, model, tokens, cost_inr) "
                        "VALUES (?,?,?,?,?,?,?,0)",
                        (key, moment.timestamp(), day, provider_day, role, model, tokens),
                    )
                    changed = True
                except (OSError, ValueError, TypeError):
                    continue
            if changed:
                db.commit()
        finally:
            db.close()

    def _aggregate(self, db_self, moment=None):
        """Read every member ledger and merge by unique reservation key.

        Duplicate copies of the same key across ledgers are counted once (max
        recorded tokens); distinct reservations are always summed.  The caller
        must hold the shared file lock for a consistent snapshot.
        """
        moment = moment or self.now()
        events = {}
        calls = {}
        spend = 0.0
        ledger_details = []
        for path in self.ledger_paths():
            if path == self.path:
                db = db_self
                close = False
            elif path.is_file():
                db = self._connect(path)
                close = True
            else:
                ledger_details.append({"path": str(path), "exists": False, "events": 0,
                                       "calls": 0, "missing_events": 0})
                continue
            try:
                self._ensure(db)
                event_rows = db.execute(
                    "SELECT key, ts, day, provider_day, role, model, tokens, cost_inr, "
                    "logical_key, attempt FROM quota_events"
                ).fetchall()
                call_rows = db.execute("SELECT key, day, role FROM calls").fetchall()
                missing = 0
                local_keys = {row[0] for row in event_rows}
                for key, day, role in call_rows:
                    calls.setdefault(key, {"day": day, "role": role})
                    if key not in local_keys:
                        missing += 1
                for key, ts, day, provider_day, role, model, tokens, cost, logical_key, attempt in event_rows:
                    existing = events.get(key)
                    if existing is None:
                        events[key] = {
                            "key": key, "ts": ts or 0.0, "day": day,
                            "provider_day": provider_day, "role": role,
                            "model": model, "tokens": int(tokens or 0),
                            "cost_inr": float(cost or 0.0),
                            "logical_key": logical_key or key,
                            "attempt": int(attempt or 1),
                        }
                    else:
                        existing["tokens"] = max(existing["tokens"], int(tokens or 0))
                        existing["cost_inr"] = max(existing["cost_inr"], float(cost or 0.0))
                        if not existing.get("model"):
                            existing["model"] = model
                        if not existing.get("provider_day"):
                            existing["provider_day"] = provider_day
                ledger_details.append({
                    "path": str(path), "exists": True, "events": len(event_rows),
                    "calls": len(call_rows), "missing_events": missing,
                })
            finally:
                if close:
                    db.close()
        spend = sum(item.get("cost_inr") or 0.0 for item in events.values())
        return {"events": events, "calls": calls, "spend": spend,
                "ledgers": ledger_details, "moment": moment}

    def was_reserved(self, key, role=None):
        if not self.path.is_file() and not self.shared_ledger_enabled():
            return False
        db = self._connect()
        try:
            self._ensure(db)
            data = self._aggregate(db, self.now())
            event = next(
                (item for item in data["events"].values()
                 if item.get("key") == key or item.get("logical_key") == key),
                None,
            )
            call = data["calls"].get(key)
            if event is None and call is None:
                return False
            if role is None:
                return True
            return ((event and event.get("role") == role)
                    or (call and call.get("role") == role))
        finally:
            db.close()

    def _spend(self, db):
        row = db.execute(
            "SELECT coalesce(sum(cost_inr), 0) FROM quota_events"
        ).fetchone()
        return float(row[0]) if row else 0.0

    def reserve(self, key, role, model=None, tokens=0, est_cost_inr=0.0, now=None,
                logical_key=None, attempt=1):
        model = model or role
        moment = now or self.now()
        day = self.day_key(moment)
        provider_day = self.provider_day_key(moment)
        ts = moment.timestamp()
        tokens = int(tokens or 0)
        if tokens < 0 or not math.isfinite(float(est_cost_inr)) or float(est_cost_inr) < 0:
            raise ValueError("INVALID_RESERVATION_COST")
        with self._shared_lock():
            db = self._connect()
            try:
                self._ensure(db)
                db.execute("BEGIN IMMEDIATE")
                data = self._aggregate(db, moment)
                events = data["events"]
                calls = data["calls"]
                if key in events or key in calls:
                    db.commit()
                    return "RESERVED"
                shared = self.config["shared"]
                shared_day = self.shared_limit("requests_per_day")
                used_day = _used_on(events, calls, day)
                if used_day >= shared_day:
                    db.commit()
                    return "DAILY_LIMIT"
                model_day = self.model_limit(model, "requests_per_day")
                if model_day is not None:
                    count = sum(
                        1 for item in events.values()
                        if item.get("provider_day") == provider_day
                        and item.get("model") == model
                    )
                    if count >= model_day:
                        db.commit()
                        return "MODEL_DAILY_LIMIT"
                project = self.config.get("shared_project") or {}
                project_confirmed = bool(project.get("confirmed"))
                project_day_limit = project.get("requests_per_day")
                if project_day_limit is not None:
                    effective = self.effective_limit(project_day_limit, project_confirmed)
                    count = sum(
                        1 for item in events.values()
                        if item.get("provider_day") == provider_day
                    )
                    if count >= effective:
                        db.commit()
                        return "PROJECT_DAILY_LIMIT"
                window = ts - 60.0
                recent = [item for item in events.values() if (item.get("ts") or 0) >= window]
                shared_rpm = self.shared_limit("requests_per_minute")
                if len(recent) >= shared_rpm:
                    db.commit()
                    return "RATE_LIMIT_RPM"
                project_rpm = project.get("requests_per_minute")
                if project_rpm is not None:
                    effective = self.effective_limit(project_rpm, project_confirmed)
                    if len(recent) >= effective:
                        db.commit()
                        return "PROJECT_RATE_LIMIT_RPM"
                model_rpm = self.model_limit(model, "requests_per_minute")
                if model_rpm is not None:
                    count = sum(1 for item in recent if item.get("model") == model)
                    if count >= model_rpm:
                        db.commit()
                        return "MODEL_RATE_LIMIT_RPM"
                blocked = self._input_limit(recent, model, tokens)
                if blocked:
                    db.commit()
                    return blocked
                ceiling = float(self.config.get("expenditure_ceiling", 0) or 0)
                spent = data["spend"]
                if est_cost_inr > 0 and spent + est_cost_inr > ceiling:
                    db.commit()
                    return "EXPENDITURE_LIMIT"
                db.execute("INSERT INTO calls VALUES (?,?,?)", (key, day, role))
                db.execute(
                    "INSERT INTO quota_events(key, ts, day, provider_day, role, model, tokens, "
                    "cost_inr, logical_key, attempt) VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (key, ts, day, provider_day, role, model, tokens,
                     float(est_cost_inr or 0.0), logical_key or key, int(attempt or 1)),
                )
                db.commit()
                return "NEW"
            except Exception:
                db.rollback()
                raise
            finally:
                db.close()

    def _input_limit(self, others, model, tokens):
        total = tokens + sum(row["tokens"] for row in others)
        if total > self.shared_limit("input_tokens_per_minute"):
            return "INPUT_TOKEN_LIMIT"
        project = self.config.get("shared_project") or {}
        limit = project.get("input_tokens_per_minute")
        if limit is not None and total > self.effective_limit(limit, bool(project.get("confirmed"))):
            return "PROJECT_INPUT_TOKEN_LIMIT"
        limit = self.model_limit(model, "input_tokens_per_minute")
        if limit is not None and tokens + sum(
                row["tokens"] for row in others if row["model"] == model) > limit:
            return "MODEL_INPUT_TOKEN_LIMIT"
        return None

    def check_counted_input(self, key, model, counted):
        """Recheck each physical attempt after countTokens, before generateContent.

        Keep a denied reservation. Never reuse or refund it on an ambiguous restart.
        """
        if type(counted) is not int or counted <= 0:
            return "INPUT_COUNT_UNAVAILABLE"
        with self._shared_lock():
            db = self._connect()
            try:
                self._ensure(db)
                db.execute("BEGIN IMMEDIATE")
                moment = self.now()
                row = db.execute(
                    "SELECT model,ts,day,provider_day FROM quota_events WHERE key=?", (key,)
                ).fetchone()
                if (not row or row[0] != model or not 0 <= moment.timestamp() - row[1] < 60
                        or row[2] != self.day_key(moment) or row[3] != self.provider_day_key(moment)):
                    return "STALE_OR_MISSING_RESERVATION"
                events = self._aggregate(db, moment)["events"]
                others = [e for k, e in events.items()
                          if k != key and e["ts"] >= moment.timestamp() - 60]
                blocked = self._input_limit(others, model, max(counted, events[key]["tokens"]))
                if blocked:
                    return blocked
                db.execute("UPDATE quota_events SET tokens=max(tokens,?) WHERE key=?", (counted, key))
                db.commit()
            finally:
                db.close()

    def record_tokens(self, key, prompt_tokens, candidate_tokens=0, cost_inr=0.0):
        # The rolling TPM guard records a conservative input high-water mark.
        # Exact prompt, candidate and thought counts live in the usage log.
        with self._shared_lock():
            db = self._connect()
            try:
                self._ensure(db)
                db.execute("BEGIN IMMEDIATE")
                updated = db.execute(
                    "UPDATE quota_events SET tokens = max(tokens, ?), "
                    "cost_inr = CASE WHEN ? > 0 THEN ? ELSE cost_inr END WHERE key = ?",
                    (int(prompt_tokens or 0), float(cost_inr or 0), float(cost_inr or 0), key),
                )
                if updated.rowcount != 1:
                    raise ValueError("MISSING_PHYSICAL_RESERVATION")
                db.commit()
            finally:
                db.close()

    def shared_usage(self, now=None):
        """Return merged usage across the shared ledger group (read-only snapshot)."""
        moment = now or self.now()
        day = self.day_key(moment)
        provider_day = self.provider_day_key(moment)
        db = self._connect()
        try:
            self._ensure(db)
            data = self._aggregate(db, moment)
        finally:
            db.close()
        events = data["events"]
        days = {}
        for rows in (events, data["calls"]):
            for physical, item in rows.items():
                if item.get("day"):
                    days.setdefault(item["day"], set()).add(physical)
        by_day = {key: len(keys) for key, keys in days.items()}
        by_provider_day = {}
        by_model_provider_day = {}
        for item in events.values():
            key = (item.get("provider_day"), item.get("model"))
            by_provider_day[item.get("provider_day")] = by_provider_day.get(item.get("provider_day"), 0) + 1
            by_model_provider_day[key] = by_model_provider_day.get(key, 0) + 1
        return {
            "day": day,
            "provider_day": provider_day,
            "used_today": by_day.get(day, 0),
            "used_provider_day": sum(1 for item in events.values() if item.get("provider_day") == provider_day),
            "used_today_by_utc_day": {k: v for k, v in sorted(by_day.items()) if k},
            "used_by_provider_day": {k: v for k, v in sorted(by_provider_day.items()) if k},
            "used_by_model_provider_day": {
                f"{model}@{pday}": count
                for (pday, model), count in sorted(by_model_provider_day.items(), key=lambda x: (str(x[0][0]), str(x[0][1])))
            },
            "spend_inr": data["spend"],
            "ledgers": data["ledgers"],
            "shared_ledger_enabled": self.shared_ledger_enabled(),
        }

    def remaining(self, now=None):
        moment = now or self.now()
        day = self.day_key(moment)
        provider_day = self.provider_day_key(moment)
        window = moment.timestamp() - 60.0
        db = self._connect()
        try:
            self._ensure(db)
            data = self._aggregate(db, moment)
        finally:
            db.close()
        events = data["events"]
        recent = [item for item in events.values() if (item.get("ts") or 0) >= window]
        used_day = _used_on(events, data["calls"], day)
        used_rpm = len(recent)
        used_tpm = sum(int(item.get("tokens") or 0) for item in recent)
        spend = data["spend"]
        return {
            "day": day,
            "provider_day": provider_day,
            "provider_reset": dict(self.config.get("provider_reset", {})),
            "requests_remaining_today": max(0, self.shared_limit("requests_per_day") - used_day),
            "requests_used_today": used_day,
            "requests_remaining_this_minute": max(
                0, self.shared_limit("requests_per_minute") - used_rpm
            ),
            "input_tokens_remaining_this_minute": max(
                0, self.shared_limit("input_tokens_per_minute") - used_tpm
            ),
            "spend_inr": spend,
            "shared_ledger_enabled": self.shared_ledger_enabled(),
            "shared_ledger_paths": [str(p) for p in self.ledger_paths()],
        }

    def reset_schedule(self) -> dict:
        return dict(self.config.get("reset", {}))
