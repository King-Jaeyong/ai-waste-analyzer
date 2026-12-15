"""Bounded review decisions attached to one exact analysis; no free-form exports."""
from collections import Counter
from hashlib import sha256
import json

REASONS = {
    "normal": {"required_for_task", "necessary_verification", "separate_task"},
    "improvement_candidate": {"narrow_output_scope", "reuse_identical_result", "retry_same_failed_request"},
    "undetermined": {"unreviewed", "insufficient_context", "changed_error_request", "incomplete_log"},
}

class ReviewValidationError(ValueError):
    """Messages are fixed codes, never user data or file paths."""

def parse_review_document(text):
    def unique_keys(pairs):
        result={}
        for key,value in pairs:
            if key in result:
                raise ReviewValidationError("duplicate_json_key")
            result[key]=value
        return result
    try:
        return json.loads(text,object_pairs_hook=unique_keys)
    except (json.JSONDecodeError,RecursionError):
        raise ReviewValidationError("invalid_json") from None

def analysis_fingerprint(report):
    facts = {
        "schema_version": report["schema_version"],
        "window": report["window"],
        "thresholds": report["thresholds"],
        "files": sorted(report["selection_audit"], key=lambda r: json.dumps(r, sort_keys=True)),
        "evidence_ids": sorted(r["evidence_id"] for r in report["review_evidence"]),
    }
    raw = json.dumps(facts, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return sha256(raw.encode("utf-8")).hexdigest()

def decision_document(report):
    return {
        "review_schema_version": 1,
        "analysis_fingerprint": analysis_fingerprint(report),
        "decisions": [{
            "evidence_id": r["evidence_id"],
            "reviewed": r.get("reviewed", False),
            "status": r.get("review_status", "undetermined"),
            "reason_code": r.get("review_reason_code", "unreviewed"),
        } for r in report["review_evidence"]],
    }

def apply_reviews(report, document=None):
    fingerprint = analysis_fingerprint(report)
    by_id = {r["evidence_id"]: r for r in report["review_evidence"]}
    validated = {}
    if document is not None:
        if (not isinstance(document, dict)
            or set(document) != {"review_schema_version", "analysis_fingerprint", "decisions"}
            or type(document.get("review_schema_version")) is not int
            or document["review_schema_version"] != 1
            or not isinstance(document.get("decisions"), list)):
            raise ReviewValidationError("invalid_document")
        if document.get("analysis_fingerprint") != fingerprint:
            raise ReviewValidationError("analysis_mismatch")
        for row in document["decisions"]:
            if (not isinstance(row, dict)
                or set(row) != {"evidence_id", "reviewed", "status", "reason_code"}
                or not isinstance(row.get("evidence_id"), str)
                or type(row.get("reviewed")) is not bool
                or not isinstance(row.get("status"), str)
                or not isinstance(row.get("reason_code"), str)):
                raise ReviewValidationError("invalid_decision")
            key = row["evidence_id"]
            if key not in by_id:
                raise ReviewValidationError("unknown_evidence")
            if key in validated:
                raise ReviewValidationError("duplicate_evidence")
            status, reason = row["status"], row["reason_code"]
            if status not in REASONS or reason not in REASONS[status]:
                raise ReviewValidationError("invalid_status_or_reason")
            if (not row["reviewed"] and (status != "undetermined" or reason != "unreviewed")):
                raise ReviewValidationError("unreviewed_state_conflict")
            if row["reviewed"] and reason == "unreviewed":
                raise ReviewValidationError("reviewed_state_conflict")
            if (reason == "retry_same_failed_request"
                and by_id[key].get("same_request_as_previous") is not True):
                raise ReviewValidationError("reason_conflicts_with_evidence")
            if (reason == "changed_error_request"
                and by_id[key].get("same_request_as_previous") is not False):
                raise ReviewValidationError("reason_conflicts_with_evidence")
            validated[key] = row
    # Nothing is mutated until the entire document has been validated.
    records = []
    for original in report["review_evidence"]:
        record = dict(original)
        row = validated.get(original["evidence_id"])
        record.update({
            "reviewed": row["reviewed"] if row else False,
            "review_status": row["status"] if row else "undetermined",
            "review_reason_code": row["reason_code"] if row else "unreviewed",
        })
        records.append(record)
    counts = Counter(r["review_status"] for r in records)
    reviewed = sum(r["reviewed"] for r in records)
    result = dict(report)
    result["review_evidence"] = records
    result["analysis_fingerprint"] = fingerprint
    result["review_summary"] = {
        "total_cases": len(records), "reviewed": reviewed,
        "unreviewed": len(records) - reviewed,
        "normal": counts["normal"],
        "improvement_candidate": counts["improvement_candidate"],
        "undetermined": counts["undetermined"],
        "decisions_supplied": document is not None,
        "measured_savings_ratio": None,
    }
    return result

