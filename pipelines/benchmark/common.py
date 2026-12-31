"""Shared helpers for the isolated Phase 5B.8A benchmark.

Standard-library only. The Google API key is read from the process environment
and is never written to files, logs or reports. Tests inject a transport.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import http.client
import json
import math
import os
from pipelines import host_io
import ssl
import tempfile
import time
from pathlib import Path

HOST = "generativelanguage.googleapis.com"
API_VERSION = "v1beta"
USER_AGENT = "lexgraph-india-phase5b8a-benchmark/1"
DEFAULT_OUT = Path.home() / ".lexgraph-evidence" / "benchmark"
MAX_RESPONSE_BYTES = 4 * 1024 * 1024


def utc_now() -> str:
    return dt.datetime.now(dt.UTC).isoformat(timespec="seconds")


def require_benchmark_window():
    """Live benchmarks are paused pending a dedicated execution policy.

    No environment setting, credential, test key, or custom callback grants a
    window. Offline fixture tests replace this function in their own process.
    """
    raise PermissionError("BENCHMARK_LIVE_HOLD")


def get_api_key() -> str:
    require_benchmark_window()
    for name in ("GEMINI_API_KEY", "GOOGLE_API_KEY"):
        value = (os.environ.get(name) or "").strip()
        if value:
            return value
    raise ValueError("GEMINI_API_KEY_MISSING")


def write_private(path: Path, payload: dict | list) -> None:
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


def write_text_private(path: Path, text: str) -> None:
    """Write standalone text (HTML/Markdown/CSV) atomically, never JSON-quoted."""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.chmod(temp, 0o600)
        os.replace(temp, path)
    finally:
        try:
            os.unlink(temp)
        except OSError:
            pass


def append_private(path: Path, entry: dict) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    line = json.dumps(entry, ensure_ascii=False, sort_keys=True) + "\n"
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    try:
        host_io.private_fd(fd, path)
        os.write(fd, line.encode("utf-8"))
    finally:
        os.close(fd)


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_json(payload) -> str:
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return sha256_hex(canonical.encode("utf-8"))


def estimate_tokens(text: str) -> int:
    """Conservative input estimate used only for pre-dispatch reservation."""
    return max(1, math.ceil(len(text.encode("utf-8")) / 3))


def api_request(method: str, path: str, key: str, payload=None, *, timeout=120,
                connect=None):
    """One HTTP request with no proxy, no redirects and no hidden retries."""
    require_benchmark_window()
    body = None
    headers = {"x-goog-api-key": key, "User-Agent": USER_AGENT}
    if payload is not None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    started = time.monotonic()
    conn = None
    try:
        if connect is not None:
            conn = connect(timeout)
        else:
            conn = http.client.HTTPSConnection(
                HOST, timeout=timeout, context=ssl.create_default_context()
            )
        conn.request(method, f"/{API_VERSION}/{path.lstrip('/')}", body, headers)
        reply = conn.getresponse()
        status = reply.status
        response_headers = {k.casefold(): v for k, v in reply.getheaders()}
        raw = reply.read(MAX_RESPONSE_BYTES + 1)
        if len(raw) > MAX_RESPONSE_BYTES:
            raise ValueError("RESPONSE_TOO_LARGE")
    finally:
        if conn is not None:
            try:
                conn.close()
            except OSError:
                pass
    return {
        "status": status,
        "headers": response_headers,
        "body": raw,
        "latency_ms": int((time.monotonic() - started) * 1000),
    }


def read_key_from_env_file(path: Path) -> str:
    """Convenience for tests only: read GOOGLE_API_KEY without printing it."""
    require_benchmark_window()
    if not path.is_file():
        raise ValueError("KEY_FILE_MISSING")
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.startswith("GOOGLE_API_KEY="):
            value = line.split("=", 1)[1].strip()
            if value:
                return value
    raise ValueError("GEMINI_API_KEY_MISSING")


def to_gemini_schema(schema):
    """Convert the fixture JSON Schema subset to the Gemini responseSchema form."""
    if not isinstance(schema, dict):
        return schema
    out = {}
    kind = schema.get("type")
    if isinstance(kind, str):
        out["type"] = kind.upper()
    for key in ("enabled", "nullable", "description", "enum", "required",
                "minItems", "maxItems", "minimum", "maximum", "pattern"):
        if key in schema:
            out[key] = schema[key]
    if "properties" in schema:
        out["properties"] = {
            name: to_gemini_schema(value) for name, value in schema["properties"].items()
        }
    if "items" in schema:
        out["items"] = to_gemini_schema(schema["items"])
    return out


def validate_schema(value, schema, path="$"):
    """Validate the JSON-Schema subset used by the benchmark fixtures."""
    errors = []
    kind = str(schema.get("type") or "").lower()
    if kind == "object":
        if not isinstance(value, dict):
            return [f"{path}: expected object"]
        properties = schema.get("properties") or {}
        for name in schema.get("required") or []:
            if name not in value:
                errors.append(f"{path}: missing required property {name}")
        for name, item in value.items():
            if name not in properties:
                if schema.get("additionalProperties") is False:
                    errors.append(f"{path}: unexpected property {name}")
                continue
            errors.extend(validate_schema(item, properties[name], f"{path}.{name}"))
    elif kind == "array":
        if not isinstance(value, list):
            return [f"{path}: expected array"]
        if "minItems" in schema and len(value) < schema["minItems"]:
            errors.append(f"{path}: fewer than {schema['minItems']} items")
        if "maxItems" in schema and len(value) > schema["maxItems"]:
            errors.append(f"{path}: more than {schema['maxItems']} items")
        item_schema = schema.get("items")
        if isinstance(item_schema, dict):
            for index, item in enumerate(value):
                errors.extend(validate_schema(item, item_schema, f"{path}[{index}]"))
    elif kind == "string":
        if not isinstance(value, str):
            errors.append(f"{path}: expected string")
        elif "enum" in schema and value not in schema["enum"]:
            errors.append(f"{path}: value not in enum")
    elif kind == "integer":
        if type(value) is not int:
            errors.append(f"{path}: expected integer")
    elif kind == "number":
        if not isinstance(value, (int, float)) or isinstance(value, bool):
            errors.append(f"{path}: expected number")
    elif kind == "boolean":
        if type(value) is not bool:
            errors.append(f"{path}: expected boolean")
    elif kind == "null":
        if value is not None:
            errors.append(f"{path}: expected null")
    return errors


def normalize_text(text: str) -> str:
    return " ".join(str(text or "").lower().replace("₹", "rs.").split())


def words(text: str) -> str:
    return " ".join("".join(ch if ch.isalnum() else " " for ch in normalize_text(text)).split())
