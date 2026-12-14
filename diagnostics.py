"""Structural evidence helpers. No transcript code is evaluated or executed."""
from __future__ import annotations
from hashlib import sha256
import json
import re

METADATA_KEYS = {
    "atis-latch": {"type", "atis", "sessionId"},
    "last-prompt": {"type", "lastPrompt", "leafUuid", "sessionId"},
    "mode": {"type", "mode", "sessionId"},
    "cost-state": {"type", "sessionId", "totalCostUSD", "totalAPIDuration",
        "totalAPIDurationWithoutRetries", "totalToolDuration", "totalLinesAdded",
        "totalLinesRemoved", "totalDuration", "startTime", "modelUsage",
        "hasUnknownModelCost"},
}
METADATA_REQUIRED = {
    "atis-latch": {"type", "sessionId", "atis"},
    "last-prompt": {"type", "sessionId", "leafUuid"},
    "mode": {"type", "sessionId", "mode"},
    "cost-state": METADATA_KEYS["cost-state"],
}

def known_untimed_metadata(row):
    kind = row.get("type")
    if not isinstance(kind, str) or kind not in METADATA_KEYS:
        return False
    keys = set(row)
    return (isinstance(row.get("sessionId"), str) and bool(row["sessionId"])
        and METADATA_REQUIRED[kind] <= keys <= METADATA_KEYS[kind])

def serialized(value):
    return value if isinstance(value, str) else json.dumps(
        value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))

def output_facts(value):
    """Keep serialized UTF-8 bytes separate from media; never infer token cost."""
    raw = serialized(value)
    decoded = value
    if isinstance(value, str) and value.lstrip().startswith(("{", "[")):
        try:
            decoded = json.loads(value)
        except ValueError:
            pass
    media_bytes = 0
    image_blocks = 0
    text_parts = []
    image_types = {"image", "image_url", "input_image", "output_image"}

    def visit(node, media_context=False):
        nonlocal media_bytes, image_blocks
        if isinstance(node, dict):
            kind = node.get("type")
            typed_image = isinstance(kind, str) and kind in image_types
            mime = node.get("mimeType", node.get("mime_type", ""))
            is_image = typed_image or (
                isinstance(mime, str) and mime.startswith("image/"))
            if typed_image:
                image_blocks += 1
            context = media_context or is_image
            if kind == "text" and isinstance(node.get("text"), str):
                text_parts.append(node["text"])
            for key, item in node.items():
                if (isinstance(item, str)
                    and (key in ("data", "url", "image_url"))
                    and (context or key == "image_url")
                    and (context or item.startswith("data:image/"))):
                    # Size of this string's JSON body, excluding its quote pair.
                    media_bytes += len(json.dumps(item, ensure_ascii=False).encode("utf-8")) - 2
                elif isinstance(item, (dict, list)):
                    visit(item, context and key in ("source", "image_url"))
        elif isinstance(node, list):
            for item in node:
                visit(item, media_context)

    visit(decoded)
    if isinstance(decoded, str):
        text_parts.append(decoded)
    text = "\n".join(text_parts)
    numbers = [int(n) for n in re.findall(r"(?m)^\s*(\d+)(?:\u2192|\t)", text)]
    span = None
    if numbers and numbers[0] >= 1 and all(b == a + 1 for a, b in zip(numbers, numbers[1:])):
        span = (numbers[0], numbers[-1])
    total = len(raw.encode("utf-8"))
    # Unusual escaping may make the source representation smaller; fail closed.
    media_bytes = min(total, media_bytes)
    return {"serialized_bytes": total, "media_string_bytes": media_bytes,
        "non_media_bytes": total - media_bytes, "image_blocks": image_blocks,
        "output_hash": sha256(raw.encode("utf-8")).hexdigest(), "line_span": span}

def read_request(name, args):
    # offset/limit semantics are known only for the native Claude Read tool.
    span = None
    if name.lower() == "read":
        offset = args.get("offset", 1)
        limit = args.get("limit")
        if type(offset) is int and offset >= 1 and type(limit) is int and limit > 0:
            span = (offset, offset + limit - 1)
    options = {k: v for k, v in args.items()
        if k not in ("file_path", "path", "offset", "limit")}
    selector = sha256(serialized([name.lower(), options]).encode("utf-8")).hexdigest()
    return span, selector

class ReadTracker:
    def __init__(self):
        self.history = {}

    def observe(self, call):
        if call.kind == "write" and call.target:
            self.history.pop(call.target, None)
            return None
        if call.kind != "read" or not call.target:
            if call.kind not in ("status", "search"):
                self.history.clear()
            return None
        if call.error is not None:
            return "failed_read"
        history = self.history.setdefault(call.target, [])
        current_span = call.returned_span or call.requested_span
        verdict = None
        # Look through earlier ranges so A -> B -> A can be recognized.
        for previous in reversed(history):
            previous_span = previous.returned_span or previous.requested_span
            same_selector = previous.read_selector == call.read_selector
            same_range = current_span is not None and current_span == previous_span
            same_unknown_request = (current_span is None and previous_span is None
                and call.fingerprint == previous.fingerprint)
            if (same_selector and call.output_hash is not None
                and call.output_hash == previous.output_hash
                and (same_range or same_unknown_request)):
                verdict = "repeated"
                break
        if verdict is None and history:
            previous = history[-1]
            previous_span = previous.returned_span or previous.requested_span
            if previous.read_selector != call.read_selector:
                verdict = "unverifiable"
            elif current_span is not None and previous_span is not None:
                lo = max(current_span[0], previous_span[0])
                hi = min(current_span[1], previous_span[1])
                if lo > hi:
                    verdict = "distinct_range"
                elif (hi - lo == 0 and current_span[0] >= previous_span[1]
                        and current_span[1] > previous_span[1]):
                    verdict = "boundary_continuation"
                elif current_span == previous_span and (
                        call.output_hash is not None and previous.output_hash is not None
                        and call.output_hash != previous.output_hash):
                    verdict = "changed_result"
                else:
                    verdict = "overlapping_range"
            else:
                verdict = "unverifiable"
        history.append(call)
        return verdict

