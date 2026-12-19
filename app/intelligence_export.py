"""
app/intelligence_export.py  -  V2.31b Section 20: secure filtered exports.

NO EXPORT EXISTED AT BASELINE. There was no CSV, JSON or XLSX endpoint
anywhere in the project, which is also why there was no formula-injection
protection to review (V2_31_BASELINE_AUDIT.md section 7). Everything here
is new, so every control is applied from the start rather than retrofitted.

CSV FORMULA INJECTION (Section 20 / 45). A spreadsheet treats a cell
beginning with `=`, `+`, `-`, `@`, or a leading tab/carriage return as a
formula. A customer question is attacker-controlled text that lands in a
cell, so `=cmd|'/c calc'!A1` typed into the chat widget would become a
live formula the moment an operator opens the export in Excel. Every cell
is therefore prefixed with a single quote when it starts with one of
those characters. The prefix is applied to the VALUE, never to the
header, and is visible in the cell - deliberately: a silently stripped
character would change the data an operator is reading.

ROW LIMITS (Section 44: "Reasonable export limits"). Exports are capped
and the response says when it truncated. An export that silently stops at
10 000 rows is worse than one that refuses.

WHAT IS NEVER EXPORTED. The export builds rows from the same already-
sanitised analytics records the API returns: question and answer text is
PII-redacted at write time, identities are salted hashes. This module
additionally refuses to serialise any field whose name matches
`_FORBIDDEN_FIELDS` as a defence in depth, so a future caller cannot
widen an export into a credential or identity leak by passing a wider
column list.
"""
from __future__ import annotations

import csv
import io
import json
from typing import Any
from collections.abc import Iterable, Sequence

#: Characters a spreadsheet may interpret as the start of a formula.
_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")

#: The quote that neutralises them.
_ESCAPE_PREFIX = "'"

#: Never serialised, whatever a caller asks for. Defence in depth: these
#: names do not appear in the analytics records today, and this makes a
#: future accident fail closed.
_FORBIDDEN_FIELDS: frozenset[str] = frozenset(
    {
        "ip",
        "client_key",
        "raw_client_id",
        "client_id",
        "authorization",
        "x_admin_token",
        "admin_token",
        "cookie",
        "cookies",
        "token",
        "secret",
        "api_key",
        "openai_api_key",
        "analytics_salt",
        "password",
        "system_prompt",
        "prompt",
        "reasoning",
        "headers",
        "conversation_history",
    }
)

MAX_EXPORT_ROWS = 50_000

FORMAT_CSV = "csv"
FORMAT_JSON = "json"
FORMAT_XLSX = "xlsx"
EXPORT_FORMATS: tuple[str, ...] = (FORMAT_CSV, FORMAT_JSON, FORMAT_XLSX)


class ExportError(ValueError):
    """Rejected export request - surfaced as HTTP 400."""


def sanitize_cell(value: Any) -> str:
    """One cell, safe to open in a spreadsheet.

    Returns the empty string for None (not the literal "None", which
    would read as data). Collapses embedded newlines in text so one
    multi-line answer cannot shift every later column in a naive reader."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, (list, tuple, dict)):
        text = json.dumps(value, ensure_ascii=False, sort_keys=True)
    else:
        text = str(value)
    # Decide on the ORIGINAL first character, before newline collapsing.
    # Collapsing first would turn a leading "\r" or "\t" into a space and
    # then conclude the cell is harmless - which happens to be true for
    # those two, but only by accident. Deciding on the raw value keeps the
    # rule exactly what it says it is: a cell that STARTED with a
    # formula-triggering character is quoted, full stop.
    dangerous = text[:1] in _FORMULA_PREFIXES
    text = text.replace("\r\n", " ").replace("\n", " ").replace("\r", " ")
    if dangerous:
        return _ESCAPE_PREFIX + text
    return text


def _assert_columns_allowed(columns: Sequence[str]) -> None:
    offending = sorted({c for c in columns if c.lower() in _FORBIDDEN_FIELDS})
    if offending:
        raise ExportError(f"refusing to export restricted field(s): {', '.join(offending)}")


def _bounded_rows(rows: Iterable[dict], limit: int) -> tuple[list[dict], bool]:
    collected: list[dict] = []
    truncated = False
    for row in rows:
        if len(collected) >= limit:
            truncated = True
            break
        collected.append(row)
    return collected, truncated


def to_csv(rows: Iterable[dict], columns: Sequence[str], *, limit: int = MAX_EXPORT_ROWS) -> tuple[str, bool]:
    """RFC4180 CSV with every value sanitised. Returns `(text, truncated)`."""
    _assert_columns_allowed(columns)
    bounded, truncated = _bounded_rows(rows, limit)
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n", quoting=csv.QUOTE_MINIMAL)
    writer.writerow(list(columns))
    for row in bounded:
        writer.writerow([sanitize_cell(row.get(column)) for column in columns])
    return buffer.getvalue(), truncated


def to_json(rows: Iterable[dict], columns: Sequence[str], *, limit: int = MAX_EXPORT_ROWS) -> tuple[list[dict], bool]:
    """Column-projected rows. JSON is not formula-interpreted, so values
    are NOT quote-prefixed here - doing so would corrupt a machine
    consumer's data to defend against a risk JSON does not have."""
    _assert_columns_allowed(columns)
    bounded, truncated = _bounded_rows(rows, limit)
    return [{column: row.get(column) for column in columns} for row in bounded], truncated


def xlsx_availability() -> dict:
    """Section 20 asks for XLSX "where practical". It is not practical
    here: writing a real .xlsx needs a third-party writer (openpyxl /
    xlsxwriter), and this project pins a deliberately small dependency
    set (fastapi, uvicorn, openai, pydantic, tenacity). Adding a
    spreadsheet library to a customer-facing API service for an export
    format CSV already covers is not a trade this release makes.

    Reported honestly as unavailable with the reason, rather than
    emitting a CSV with an .xlsx extension - which is what most
    "XLSX support" of this kind actually is, and which breaks for any
    consumer that trusts the extension."""
    return {
        "available": False,
        "reason": (
            "XLSX requires a spreadsheet writer dependency (openpyxl/xlsxwriter) that this "
            "service does not carry. CSV and JSON exports cover the same data and are "
            "spreadsheet-safe (formula injection is neutralised)."
        ),
        "alternatives": [FORMAT_CSV, FORMAT_JSON],
    }


#: Column sets per report (Section 20). Explicit allowlists, so adding a
#: field to an analytics record never silently widens an export.
REPORT_COLUMNS: dict[str, tuple[str, ...]] = {
    "conversations": (
        "ts", "ts_display", "interaction_id", "language", "traffic_origin", "intent",
        "primary_intent", "subject", "question", "answer", "answer_availability",
        "recommended_product_count", "is_no_result", "no_result_reason", "workflow_id",
        "latency_ms", "status_code", "app_version", "catalog_version",
    ),
    "no_results": (
        "normalized", "example_question", "question_count", "distinct_clients",
        "languages", "last_seen_display", "classification",
    ),
    "product_demand": (
        "normalized", "example_question", "question_count", "distinct_clients",
        "languages", "last_seen_display", "classification", "catalog_evidence",
    ),
    "product_engagement": (
        "product_sku", "impressions", "clicks", "cart_attempts", "cart_confirmed",
        "observed_click_rate", "observed_click_rate_denominator", "total_touches",
    ),
    "languages": (
        "language", "questions", "sessions", "no_results", "no_result_rate",
        "no_result_rate_denominator", "confirmed_customer_questions", "instrumented",
    ),
    "intents": ("intent", "count", "share"),
    "quality_reviews": (
        "ts", "interaction_id", "classification", "severity", "review_status",
        "problem_description", "recommended_correction", "affected_version",
        "regression_candidate", "reviewer_id",
    ),
    "alerts": (
        "code", "severity", "title", "customer_impact", "recommended_investigation",
        "suggested_priority", "sample_size", "frequency", "affected_version",
    ),
}


def resolve_columns(report: str) -> tuple[str, ...]:
    columns = REPORT_COLUMNS.get(report)
    if not columns:
        raise ExportError(
            f"unknown report {report!r}; expected one of {', '.join(sorted(REPORT_COLUMNS))}"
        )
    return columns
