"""Privacy-preserving per-call evidence for review, never automatic waste attribution."""
from hashlib import sha256

def review_record(session, index, call, flags, previous=None):
    flags = sorted(set(flags))
    relation = None
    previous_index = None
    if "repeated_error" in flags and previous is not None:
        relation = call.fingerprint == previous.fingerprint
        previous_index = index - 1
    if "repeated_error" in flags:
        hint = ("Review whether the unchanged failed request needed another attempt."
            if relation else
            "Compare the changed requests; matching errors do not establish a blind retry.")
    elif "repeated_read" in flags:
        hint = "Review whether the identical result could have been reused."
    else:
        hint = "Review a narrower output range or local summary; retain necessary detail."
    key = "\0".join((session.provider, session.sid, str(index), ",".join(flags)))
    return {
        "evidence_id": sha256(key.encode("utf-8")).hexdigest()[:20],
        "provider": session.provider,
        "session_hash": session.sid,
        "call_index": index,
        "signals": flags,
        "call_kind": call.kind,
        "serialized_bytes": call.length,
        "non_media_bytes": call.non_media_bytes,
        "media_string_bytes": call.media_bytes,
        "requested_span": call.requested_span,
        "returned_span": call.returned_span,
        "previous_call_index": previous_index,
        "same_request_as_previous": relation,
        "necessity": "undetermined",
        "review_hint": hint,
    }

