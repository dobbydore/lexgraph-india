"""Render a self-contained local exception dashboard without embedding judgment bodies."""

import json
from pathlib import Path


def render(report):
    text = json.dumps(report, ensure_ascii=True, separators=(",", ":")).replace(
        "<", r"\u003c"
    )
    return (
        Path(__file__)
        .with_name("report.html")
        .read_text(encoding="utf-8")
        .replace("/*SNAPSHOT*/", text, 1)
    )
