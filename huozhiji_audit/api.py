"""Side-effect-free conversion/comparison and explicit local workbook export."""
from __future__ import annotations

from pathlib import Path
from typing import Any

from ._engine import review_comments, table_to_expected
from ._engine.audit_pass import compare_audit_rows, current_recheck_captures
from ._engine.audit_validation import validate_results
from ._engine.screenshot_evidence import attach_screenshots
from .semantic_adjudication import build_semantic_review_queue, resolve_semantic_decisions


def convert_table(source: str | Path, *, mapping: dict[str, str] | None = None,
                  amount_rules: dict[str, str] | None = None, sheet: str | None = None) -> dict[str, Any]:
    """Read XLSX (all product sheets by default), CSV, TSV or JSON requirements."""
    path = Path(source)
    is_xlsx = path.suffix.lower() == ".xlsx"
    if is_xlsx:
        if sheet == "审核汇总":
            raise ValueError("expected_rows_empty")
        rows = table_to_expected.convert_xlsx_sheets(path, mapping or {}, amount_rules,
                                                     skip_summary=True, sheet_name=sheet)
    else:
        data = table_to_expected.read_rows(path, None)
        rows = table_to_expected.convert(data, mapping or {}, path.name, None, amount_rules)
    if not rows:
        raise ValueError("expected_rows_empty")
    ids = [row.get("case_id") for row in rows]
    if len(set(ids)) != len(ids) or not all(ids):
        raise ValueError("expected_case_ids_missing_or_duplicate")
    return {"rows": rows}


def review(expected: list[dict] | dict, observations: list[dict] | dict, *,
           require_reply_parent: bool = False,
           semantic_decisions: dict | None = None) -> dict[str, Any]:
    """Check presence on the assigned post. Direct reply attribution is optional."""
    rows = review_comments.unwrap_rows(expected, "rows")
    captures = review_comments.unwrap_rows(observations, "observations")
    if not rows:
        raise ValueError("expected_rows_empty")
    baseline = (compare_audit_rows(rows, captures, require_reply_parent=require_reply_parent)
                if semantic_decisions is not None else None)
    semantic_matches = (resolve_semantic_decisions(rows, captures, semantic_decisions,
                                                   require_reply_parent=require_reply_parent,
                                                   _baseline_report=baseline)
                        if semantic_decisions is not None else None)
    report = compare_audit_rows(rows, captures, require_reply_parent=require_reply_parent,
                                semantic_matches=semantic_matches)
    total = validate_results(rows, report["results"])
    report["schema_version"] = "1.0"
    report["summary"]["approved_amount"] = format(total, ".2f")
    assisted = sum("semantic_adjudication" in result for result in report["results"])
    if assisted:
        report["summary"]["semantic_adjudication_count"] = assisted
    return report


def semantic_review_queue(expected: list[dict] | dict, observations: list[dict] | dict, *,
                          require_reply_parent: bool = False) -> dict[str, Any]:
    """Build a privacy-minimized, same-post queue for the host model's text-only second look."""
    return build_semantic_review_queue(expected, observations, require_reply_parent=require_reply_parent)


def audit_workbook(source: str | Path, observations: list[dict] | dict, output: str | Path,
                   *, mapping: dict[str, str] | None = None,
                   amount_rules: dict[str, str] | None = None,
                   require_reply_parent: bool = False, evidence_base: str | Path | None = None,
                   semantic_decisions: dict | None = None) -> dict[str, Any]:
    """Convert + compare supplied observations + export; not a live platform capture."""
    from ._engine.build_audited_workbook import build_workbook

    expected = convert_table(source, mapping=mapping, amount_rules=amount_rules)
    report = review(expected, observations, require_reply_parent=require_reply_parent,
                    semantic_decisions=semantic_decisions)
    captures = review_comments.unwrap_rows(observations, "observations")
    if report["summary"]["audit_pass"]["mode"] == "success_recheck":
        captures = list(current_recheck_captures(captures))
    base = evidence_base or Path(output).resolve().parent
    attach_screenshots(report, captures, base)
    report["workbook"] = build_workbook(Path(source), expected["rows"], report["results"], Path(output), screenshot_base=base)
    return report
