"""One live legal case per reviewed window, shared by the worker and CLI.

The persistent marker survives every outcome including abrupt process exit.
This module intentionally provides no automatic reset or approval mechanism.
"""
import contextlib
import contextvars
import json
import os
from pipelines import host_io
from pathlib import Path
import re
import secrets
import time

_current = contextvars.ContextVar("lexgraph_pilot", default=None)


def marker(folder):
    folder = Path(folder).resolve()
    config = folder / "quota-config.json"
    if config.is_symlink():
        raise ValueError("PILOT_INVALID_CONFIG")
    if config.exists():
        group = json.loads(config.read_bytes()).get("shared_ledger") or {}
        if group.get("enabled"):
            path = Path(group.get("lock_path") or "").expanduser()
            if not path.is_absolute() or not path.name or path.is_symlink():
                raise ValueError("PILOT_SHARED_LOCK_REQUIRED")
            return path.resolve().with_name(path.name + ".legal-pilot.hold")
    return folder / "legal-pilot.hold"


@contextlib.contextmanager
def single_case(folder, case_id, origin):
    if not isinstance(case_id, str) or not re.fullmatch(r"CASE_[A-Z0-9_]+", case_id):
        raise ValueError("PILOT_CASE_REQUIRED")
    if origin not in ("worker", "cli") or _current.get() is not None:
        raise ValueError("PILOT_SCOPE_CONFLICT")
    folder = Path(folder).resolve()
    path = marker(folder)
    if (folder / "STOP").exists():
        raise ValueError("PILOT_STOPPED")
    record = dict(case_id=case_id, origin=origin, started_ns=time.time_ns(),
                  pid=os.getpid(), run_id=secrets.token_hex(16), review_required=True)
    body = json.dumps(record, sort_keys=True).encode()
    try:
        host_io.publish_hold(path, body)
    except FileExistsError as exc:
        raise ValueError("PILOT_REVIEW_HOLD") from exc
    # An asyncio task may have copied the context before the owner exited.
    # Invalidate the shared lifetime as well as restoring the parent context.
    active = [True]
    token = _current.set((folder, case_id, path, body, os.getpid(), active))
    try:
        yield
    finally:
        active[0] = False
        _current.reset(token)


def require_current(folder, case_id):
    scope = _current.get()
    folder = Path(folder).resolve()
    if not scope or not scope[5][0] or scope[:2] != (folder, case_id) or scope[4] != os.getpid():
        raise ValueError("PILOT_CASE_SCOPE_REQUIRED")
    path = marker(folder)
    if (path != scope[2] or path.is_symlink() or not path.is_file()
            or path.read_bytes() != scope[3] or (folder / "STOP").exists()):
        raise ValueError("PILOT_HOLD_CHANGED_OR_STOPPED")

def require_input(folder, data):
    """Validate the case before consulting a provider or reserving an attempt."""
    source = data.get("source") if isinstance(data, dict) else None
    cid = source.get("case_id") if isinstance(source, dict) else None
    if not isinstance(cid, str) or not re.fullmatch(r"CASE_[A-Z0-9_]+", cid):
        raise ValueError("PILOT_CASE_REQUIRED")
    require_current(folder, cid)
    return cid
