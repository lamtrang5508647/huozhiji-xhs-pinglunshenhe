"""Build and safely apply host-model semantic text decisions.

The model may select only a comment already present in verified observations.
It cannot create evidence or override image, amount, access, or reply-parent rules.
"""
from __future__ import annotations

from collections import defaultdict
import hashlib
import json
import re
import unicodedata
from decimal import Decimal, InvalidOperation
from typing import Any

from ._engine.audit_pass import compare_audit_rows, rows_to_review
from ._engine.review_comments import (
    _observed_body,
    normalize_text,
    platform_key,
    prepare_observation,
    target_key,
)


def _unwrap(value: Any, key: str) -> list[dict[str, Any]]:
    if isinstance(value, dict):
        value = value.get(key, [])
    if not isinstance(value, list) or any(not isinstance(item, dict) for item in value):
        raise ValueError(f"{key}_must_be_an_array_of_objects")
    return value


def candidate_ref(platform: str, post_key: str, comment: dict[str, Any]) -> str:
    """Stable opaque handle for an observed comment, scoped to one post."""
    raw_id = comment.get("comment_id")
    payload = {
        "platform": platform,
        "target_key": post_key,
        "comment_id": "" if raw_id is None else str(raw_id).strip(),
        "text": normalize_text(_observed_body(comment)),
    }
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _usable_comments(observations: list[dict[str, Any]]):
    by_target: dict[tuple[str, str], dict[str, dict[str, str]]] = defaultdict(dict)
    capture_counts: dict[tuple[str, str], dict[str, int]] = defaultdict(lambda: {"usable": 0, "complete": 0})
    for raw in observations:
        prepared = prepare_observation(raw)
        if str(prepared.get("capture_status", "error")).casefold() != "ok":
            continue
        key = (platform_key(prepared), target_key(prepared))
        if not key[0] or not key[1]:
            continue
        capture_counts[key]["usable"] += 1
        if prepared.get("capture_complete") is True:
            capture_counts[key]["complete"] += 1
        for comment in prepared.get("comments", []):
            if not isinstance(comment, dict) or comment.get("deleted") is True:
                continue
            body = _observed_body(comment)
            text = str(body or "").strip()
            if not text:
                continue
            reference = candidate_ref(key[0], key[1], comment)
            by_target[key].setdefault(reference, {"candidate_ref": reference, "text": text})
    return by_target, capture_counts


def build_semantic_review_queue(expected: Any, observations: Any, *, require_reply_parent: bool = False,
                                _baseline_report: dict[str, Any] | None = None) -> dict[str, Any]:
    """Return only failed text tasks and comments captured under their assigned posts."""
    rows = _unwrap(expected, "rows")
    captures = _unwrap(observations, "observations")
    if not rows:
        raise ValueError("expected_rows_empty")
    if require_reply_parent:
        return {"schema_version": "1.0", "targets": [], "summary": {"tasks": 0, "targets": 0}}

    baseline = (_baseline_report if _baseline_report is not None else
                compare_audit_rows(rows, captures, require_reply_parent=False))
    active_ids = {row.get("case_id") for row in rows_to_review(rows)}
    source_by_case = {row.get("case_id"): row for row in rows}
    comments_by_target, capture_counts = _usable_comments(captures)
    tasks_by_target: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)

    for result in baseline["results"]:
        case_id = result.get("case_id")
        if case_id not in active_ids or result.get("triage") != "失败":
            continue
        if "comment_text_not_found" not in result.get("reason_codes", []):
            continue
        row = source_by_case.get(case_id, {})
        expected_text = str(row.get("comment_text") or "").strip()
        if not expected_text or str(row.get("text_match", "exact")).casefold() != "exact":
            continue
        key = (platform_key(row), target_key(row))
        if not comments_by_target.get(key):
            continue
        tasks_by_target[key].append({
            "case_id": case_id,
            "expected_text": expected_text,
            "comment_type": row.get("comment_type"),
        })

    targets = []
    for key, tasks in tasks_by_target.items():
        stats = capture_counts.get(key, {"usable": 0, "complete": 0})
        opaque_target_ref = hashlib.sha256((key[0] + "\0" + key[1]).encode("utf-8")).hexdigest()[:20]
        targets.append({
            "target_ref": opaque_target_ref,
            "capture_count": stats["usable"],
            "complete_capture_count": stats["complete"],
            "tasks": tasks,
            "comments": list(comments_by_target[key].values()),
        })
    return {
        "schema_version": "1.0",
        "purpose": "Compare only the requested text with comments already visible in the assigned post.",
        "targets": targets,
        "summary": {"tasks": sum(len(item["tasks"]) for item in targets), "targets": len(targets)},
    }


_CHINESE_DIGITS = {char: value for char, value in zip("零〇一二两三四五六七八九", (0, 0, 1, 2, 2, 3, 4, 5, 6, 7, 8, 9))}
_CHINESE_UNITS = {"十": 10, "百": 100, "千": 1000}
_QUANTITY = re.compile(
    r"(?P<number>半|[零〇一二两三四五六七八九十百千万]+|\d+(?:\.\d+)?)(?:\s*)"
    r"(?P<unit>个月|小时|分钟|厘米|毫米|公斤|千克|毫克|毫升|克|斤|元|块|天|日|周|年|月|岁|"
    r"盒|瓶|次|条|个|杯|粒|袋|支|片|%|kg|cm|mm|mg|ml|m|g)",
    re.IGNORECASE,
)
_UNIT_SCALE = {
    "cm": (Decimal("10"), "毫米"), "厘米": (Decimal("10"), "毫米"),
    "mm": (Decimal("1"), "毫米"), "毫米": (Decimal("1"), "毫米"),
    "m": (Decimal("1000"), "毫米"), "米": (Decimal("1000"), "毫米"),
    "kg": (Decimal("1000"), "克"), "公斤": (Decimal("1000"), "克"),
    "千克": (Decimal("1000"), "克"), "斤": (Decimal("500"), "克"),
    "g": (Decimal("1"), "克"), "克": (Decimal("1"), "克"),
    "mg": (Decimal("0.001"), "克"), "毫克": (Decimal("0.001"), "克"),
    "ml": (Decimal("1"), "毫升"), "毫升": (Decimal("1"), "毫升"),
    "元": (Decimal("1"), "元"), "块": (Decimal("1"), "元"),
    "年": (Decimal("12"), "月"), "月": (Decimal("1"), "月"), "个月": (Decimal("1"), "月"),
    "周": (Decimal("7"), "天"), "天": (Decimal("1"), "天"), "日": (Decimal("1"), "天"),
    "小时": (Decimal("60"), "分钟"), "分钟": (Decimal("1"), "分钟"),
}


def _chinese_number(value: str) -> Decimal:
    if value == "半":
        return Decimal("0.5")
    if value.isdecimal():
        return Decimal(value)
    if all(char in _CHINESE_DIGITS for char in value):
        return Decimal("".join(str(_CHINESE_DIGITS[char]) for char in value))
    total = section = number = 0
    for char in value:
        if char in _CHINESE_DIGITS:
            number = _CHINESE_DIGITS[char]
        elif char in _CHINESE_UNITS:
            section += (number or 1) * _CHINESE_UNITS[char]
            number = 0
        elif char == "万":
            section += number
            total = (total + section) * 10000
            section = number = 0
    return Decimal(total + section + number)


def _critical_signature(value: Any) -> tuple[Any, ...]:
    text = unicodedata.normalize("NFKC", str(value or "")).casefold()
    quantities = []
    remaining = list(text)
    for match in _QUANTITY.finditer(text):
        raw_number, raw_unit = match.group("number"), match.group("unit").casefold()
        try:
            number = _chinese_number(raw_number)
        except (InvalidOperation, ValueError):
            quantities.append((raw_number, raw_unit))
        else:
            scale, unit = _UNIT_SCALE.get(raw_unit, (Decimal("1"), raw_unit))
            normalized_number = format((number * scale).normalize(), "f")
            quantities.append((normalized_number, unit))
        for index in range(match.start(), match.end()):
            remaining[index] = " "
    remaining_text = "".join(remaining)
    standalone_numbers = tuple(re.findall(r"\d+(?:\.\d+)?", remaining_text))
    ascii_tokens = tuple(re.findall(r"[a-z]+", remaining_text))
    negation_counts = tuple(text.count(char) for char in "不没无未非别勿")
    return tuple(quantities), standalone_numbers, ascii_tokens, negation_counts


def resolve_semantic_decisions(expected: Any, observations: Any, decisions: Any, *,
                               require_reply_parent: bool = False,
                               _baseline_report: dict[str, Any] | None = None) -> dict[str, dict[str, Any]]:
    """Validate model matches against the baseline and the same-post visible evidence."""
    rows = _unwrap(expected, "rows")
    captures = _unwrap(observations, "observations")
    if not isinstance(decisions, dict) or not isinstance(decisions.get("decisions"), list):
        raise ValueError("semantic_decisions_must_contain_decisions_array")
    model = str(decisions.get("model", "")).strip()
    entries = decisions["decisions"]
    if any(not isinstance(item, dict) for item in entries):
        raise ValueError("semantic_decision_entry_must_be_object")

    baseline = (_baseline_report if _baseline_report is not None else
                compare_audit_rows(rows, captures, require_reply_parent=require_reply_parent))
    queue = build_semantic_review_queue(rows, captures, require_reply_parent=require_reply_parent,
                                        _baseline_report=baseline)
    eligible_candidates: dict[str, dict[str, dict[str, str]]] = {}
    for target in queue["targets"]:
        candidates = {comment["candidate_ref"]: comment for comment in target["comments"]}
        for task in target["tasks"]:
            eligible_candidates[task["case_id"]] = candidates
    results_by_case = {item.get("case_id"): item for item in baseline["results"]}
    rows_by_case = {item.get("case_id"): item for item in rows}

    seen_cases = set()
    accepted: dict[str, dict[str, Any]] = {}
    for item in entries:
        case_id = item.get("case_id")
        if not isinstance(case_id, str) or case_id not in rows_by_case:
            raise ValueError("semantic_case_id_unknown")
        if case_id in seen_cases:
            raise ValueError("semantic_case_id_duplicated")
        seen_cases.add(case_id)
        action = item.get("decision")
        if action not in {"match", "no_match", "uncertain"}:
            raise ValueError("semantic_decision_invalid")
        if action != "match":
            continue
        if require_reply_parent:
            raise ValueError("semantic_match_cannot_override_reply_parent_requirement")
        if case_id not in eligible_candidates:
            raise ValueError("semantic_case_not_in_review_queue")
        if str(item.get("confidence", "")).casefold() != "high":
            raise ValueError("semantic_match_requires_high_confidence")
        if not model:
            raise ValueError("semantic_model_name_required")
        reason = str(item.get("reason", "")).strip()
        if not reason or len(reason) > 240:
            raise ValueError("semantic_match_reason_required_or_too_long")
        reference = item.get("candidate_ref")
        if not isinstance(reference, str) or not re.fullmatch(r"[0-9a-f]{64}", reference):
            raise ValueError("semantic_candidate_ref_invalid")

        row = rows_by_case[case_id]
        candidate = eligible_candidates[case_id].get(reference)
        if candidate is None:
            raise ValueError("semantic_candidate_not_visible_on_assigned_post")
        expected_text = str(row.get("comment_text") or "").strip()
        actual_text = str(candidate.get("text") or "").strip()
        if not expected_text or not actual_text:
            raise ValueError("semantic_text_missing")
        if _critical_signature(expected_text) != _critical_signature(actual_text):
            raise ValueError("semantic_critical_tokens_mismatch")
        product = normalize_text(row.get("product_name", ""))
        if product and product in normalize_text(expected_text) and product not in normalize_text(actual_text):
            raise ValueError("semantic_product_name_mismatch")
        result = results_by_case.get(case_id, {})
        if result.get("triage") != "失败" or "comment_text_not_found" not in result.get("reason_codes", []):
            raise ValueError("semantic_decision_cannot_override_non_text_failure")

        accepted[case_id] = {
            "candidate_ref": reference,
            "matched_text": normalize_text(actual_text),
            "model": model,
            "confidence": "high",
            "reason": reason,
        }
    return accepted
