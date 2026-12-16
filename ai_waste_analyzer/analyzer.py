"""Offline session-log diagnostics. Signals are not measured token savings."""
from __future__ import annotations
import argparse
from collections import Counter, defaultdict
from contextlib import ExitStack
from dataclasses import dataclass, field
from datetime import datetime
import csv
import hashlib
import html
import json
from pathlib import Path
import re
import sys
from . import __version__
from .diagnostics import known_untimed_metadata, output_facts, read_request, ReadTracker
from .evidence import review_record
from .review import apply_reviews, decision_document, parse_review_document, ReviewValidationError

C_FIELDS=("input_tokens","output_tokens","cache_read_input_tokens","cache_creation_input_tokens")
X_FIELDS=("input_tokens","output_tokens","cached_input_tokens","cache_write_input_tokens","reasoning_output_tokens","total_tokens")
SIGNALS={
    "session_overlap":"confirmed observation; duplicate work unproven",
    "repeated_read":"confirmed same-range/request and identical result; necessity unknown",
    "large_output":"confirmed serialized output size including media; not tokens",
    "large_text_output":"confirmed non-media serialized size; necessity unknown",
    "large_media_output":"large serialized output containing media; necessity unknown",
    "repeated_error":"confirmed matching consecutive error output; requests may differ; necessity unknown",
    "repeated_status":"confirmed identical status command; necessity unknown",
    "context_growth":"confirmed observed input growth; waste unknown",
    "low_cache_fraction":"confirmed observed low cache fraction; waste unknown",
    "sidechain_usage":"confirmed usage if identifiable; waste unknown",
    "repeated_image_read":"confirmed identical image read request and result; necessity unknown",
    "recovery_loop":"undetermined; needs task identity and external logs",
    "post_completion":"undetermined; needs explicit acceptance criteria",
    "scriptable_judgment":"undetermined; needs task semantics"
}
def h(value):
    return hashlib.sha256(str(value).encode("utf-8",errors="replace")).hexdigest()
def obj(value):
    return value if isinstance(value,dict) else {}
def packed(value):
    return json.dumps(value,sort_keys=True,ensure_ascii=False,separators=(",",":"))
def size(value):
    return len(value.encode("utf-8")) if isinstance(value,str) else len(packed(value).encode("utf-8"))
def tokens(u,keys):
    vals=tuple(u.get(k,0) for k in keys)
    if not all(type(v) is int and v>=0 for v in vals): return None
    if not all(k in u for k in keys[:2]): return None
    return vals
def model(v):
    return v if isinstance(v,str) and re.fullmatch(r"(?:claude|gpt|o[134]|codex)[a-zA-Z0-9._-]{0,60}",v) else "unknown"
def moment(v):
    try:
        x=datetime.fromisoformat(str(v).replace("Z","+00:00"))
        return x.timestamp() if x.tzinfo else None
    except (ValueError,OverflowError,OSError): return None
def parse_args(v):
    if isinstance(v,dict): return v
    if isinstance(v,str):
        try:return obj(json.loads(v))
        except ValueError:pass
    return {}
def status_command(v):
    # Deliberately narrow: no pipe, compound command, shell substitution or redirect.
    return bool(isinstance(v,str) and re.fullmatch(r"(?:git status(?: --short| --porcelain)?|pwd|uptime|df -h|free -m|ps aux|systemctl (?:status|is-active) [A-Za-z0-9_.@-]+)\s*",v.strip()))
def path_key(cwd,v):
    if not isinstance(v,str) or not v:return None
    v=v.replace("\\","/")
    if not v.startswith("/") and not re.match(r"^[A-Za-z]:/",v): v=cwd.rstrip("/")+"/"+v
    return h(v)
@dataclass
class Session:
    provider:str
    sid:str
    project:str="unknown"
    models:set=field(default_factory=set)
    start:float|None=None
    end:float|None=None
    usage:list=field(default_factory=list)
    calls:list=field(default_factory=list)
    quality:Counter=field(default_factory=Counter)
    sidechain:bool=False
    def time(self,v):
        t=moment(v)
        if t is not None:
            self.start=t if self.start is None else min(t,self.start)
            self.end=t if self.end is None else max(t,self.end)
    def location(self,cwd):
        if isinstance(cwd,str) and cwd:
            self.project=h(cwd.replace("\\","/").rstrip("/"))
@dataclass
class Call:
    kind:str
    target:str|None
    fingerprint:str
    is_image:bool=False
    is_status:bool=False
    length:int|None=None
    error:str|None=None
    requested_span:tuple|None=None
    returned_span:tuple|None=None
    read_selector:str|None=None
    output_hash:str|None=None
    media_bytes:int=0
    non_media_bytes:int|None=None
    image_blocks:int=0
    line_read:bool=False

def make_call(name,args,cwd):
    name=name if isinstance(name,str) else ""
    a=parse_args(args)
    target=a.get("file_path") or a.get("path")
    category="other"
    if name.lower() in ("read","read_file"):category="read"
    elif name.lower() in ("write","edit","multiedit","write_file","edit_block","notebookedit"):category="write"
    # Unknown commands might write files; invalidate prior read evidence.
    elif name.lower() in ("bash","exec_command","shell_command","terminal","apply_patch","exec"):category="unknown_mutation"
    elif name.lower() in ("grep","glob","websearch","webfetch","search"):category="search"
    # Codex exec_command uses cmd; Claude Bash uses command.
    # Only known shell tools can provide evidence of a status-only call.
    shell_tool=name.lower() in ("bash","exec_command","shell_command","terminal")
    cmd=a.get("command",a.get("cmd"))
    is_status=shell_tool and status_command(cmd)
    if is_status:category="status"
    call=Call(category,path_key(cwd,target),h(packed([name,args])),isinstance(target,str) and target.lower().endswith((".png",".jpg",".jpeg",".webp",".gif")),is_status)
    if category=="read":
        call.requested_span,call.read_selector=read_request(name,a)
        call.line_read=name.lower()=="read"
    return call

def attach_output(call,raw):
    facts=output_facts(raw)
    call.length=facts["serialized_bytes"]
    call.media_bytes=facts["media_string_bytes"]
    call.non_media_bytes=facts["non_media_bytes"]
    call.image_blocks=facts["image_blocks"]
    call.output_hash=facts["output_hash"]
    if call.line_read:
        call.returned_span=facts["line_span"]


def lines(path,quality):
    with path.open(encoding="utf-8",errors="replace") as f:
        for line in f:
            try:
                x=json.loads(line)
                if isinstance(x,dict):yield x
                else:quality["invalid_rows"]+=1
            except ValueError:quality["invalid_rows"]+=1

def claude(path,quality):
    sessions={}; pending={}; seen_calls=set(); usage={}
    for x in lines(path,quality):
        sid=x.get("sessionId")
        if not isinstance(sid,str):continue
        agent=x.get("agentId") if x.get("isSidechain") else None
        key=(sid,agent or ("unknown-sidechain:"+h(path.name) if x.get("isSidechain") else "root"))
        s=sessions.setdefault(key,Session("claude",h(packed(key))))
        s.sidechain=bool(x.get("isSidechain"))
        cwd=x.get("cwd") or ""
        s.location(cwd);s.time(x.get("timestamp"))
        m=obj(x.get("message"))
        if "model" in m:s.models.add(model(m["model"]))
        u=m.get("usage")
        if isinstance(u,dict):
            v=tokens(u,C_FIELDS); mid=m.get("id")
            if v is None or not mid:s.quality["unusable_usage"]+=1
            else:
                uk=(key,mid)
                if uk in usage:
                    old=usage[uk]
                    if old!=v:s.quality["conflicting_usage_rows"]+=1
                    else:s.quality["duplicate_usage_rows"]+=1
                    # Componentwise maximum is NOT used. Conflicting rows are excluded.
                    if old!=v:usage[uk]=None
                else:usage[uk]=v
        content=m.get("content")
        for b in content if isinstance(content,list) else []:
            if not isinstance(b,dict):continue
            if b.get("type")=="tool_use" and b.get("id"):
                ck=(key,b["id"])
                if ck in seen_calls:continue
                seen_calls.add(ck); call=make_call(b.get("name"),b.get("input"),str(cwd));s.calls.append(call);pending[ck]=call
            elif b.get("type")=="tool_result":
                call=pending.get((key,b.get("tool_use_id")))
                if call:
                    raw=b.get("content","");attach_output(call,raw)
                    if b.get("is_error") is True:call.error=h(packed(raw))
    for (key,mid),v in usage.items():
        if v is not None:sessions[key].usage.append((h(mid),v))
        else:sessions[key].quality["excluded_conflicting_messages"]+=1
    return list(sessions.values())

def codex(path,quality):
    s=Session("codex",h(path.name));cwd="";pending={};previous=None
    for x in lines(path,quality):
        p=obj(x.get("payload"));typ=p.get("type");s.time(x.get("timestamp"))
        if x.get("type")=="session_meta":
            if p.get("id") or p.get("session_id"):s.sid=h(p.get("id") or p.get("session_id"))
            cwd=p.get("cwd") or cwd;s.location(cwd)
        elif x.get("type")=="turn_context":
            cwd=p.get("cwd") or cwd;s.location(cwd)
            s.models.add(model(p.get("model")))
        if typ=="token_count":
            info=obj(p.get("info"));u=obj(info.get("total_token_usage"))
            v=tokens(u,X_FIELDS)
            if v is None or v[5]!=v[0]+v[1] or v[2]>v[0] or v[4]>v[1]:
                s.quality["unusable_usage"]+=1;continue
            if previous is not None and any(a<b for a,b in zip(v,previous)):
                s.quality["counter_reset"]+=1
            if v==previous:s.quality["duplicate_usage_rows"]+=1
            else:s.usage.append((str(len(s.usage)),v))
            previous=v
        elif typ in ("function_call","custom_tool_call"):
            cid=p.get("call_id")
            if not cid or cid in pending:continue
            call=make_call(p.get("name"),p.get("arguments",p.get("input")),str(cwd));pending[cid]=call;s.calls.append(call)
        elif typ in ("function_call_output","custom_tool_call_output"):
            call=pending.get(p.get("call_id"))
            if call:attach_output(call,p.get("output",""))
            # Codex tool output has no uniform error flag in the observed schema.
    return [s]

def summarize(s,large_bytes,evidence=None):
    counts=Counter(); tracker=ReadTracker(); previous_status=None; previous_error=None; previous_call=None
    # Unknown tool schemas make duplicate-read and mutation signals incomplete.
    # Report the coverage gap instead of treating those calls as safe reads.
    s.quality["unclassified_tool_calls"] = sum(c.kind == "other" for c in s.calls)
    s.quality["unknown_mutation_calls"] = sum(c.kind == "unknown_mutation" for c in s.calls)
    # Summarization can be called repeatedly without accumulating derived counts.
    for key in list(s.quality):
        if key.startswith(('read_','repeated_error_')):del s.quality[key]
    for call_index,c in enumerate(s.calls):
        flags=[]
        verdict=tracker.observe(c)
        if verdict:
            s.quality["read_"+verdict+"_calls"]+=1
        if verdict=="repeated":
            flags.append("repeated_read")
            counts["repeated_read"]+=1
            if c.is_image:counts["repeated_image_read"]+=1
        if c.length is not None and c.length>=large_bytes:
            counts["large_output"]+=1
            if c.media_bytes or c.image_blocks:counts["large_media_output"]+=1
        if c.non_media_bytes is not None and c.non_media_bytes>=large_bytes:
            flags.append("large_text_output")
            counts["large_text_output"]+=1
        if c.is_status and c.fingerprint==previous_status:counts["repeated_status"]+=1
        previous_status=c.fingerprint if c.is_status else None
        if c.error and c.error==previous_error:
            flags.append("repeated_error")
            counts["repeated_error"]+=1
            relation="same_request" if previous_call and c.fingerprint==previous_call.fingerprint else "changed_request"
            s.quality["repeated_error_"+relation+"_pairs"]+=1
        if flags and evidence is not None:
            evidence.append(review_record(s,call_index,c,flags,previous_call))
        previous_error=c.error
        previous_call=c
    if s.provider=="claude":
        v=[row for _,row in s.usage]
        sums=[sum(row[i] for row in v) for i in range(4)]
        fresh,out,read,write=sums; total=sum(sums)
        if not v: fresh=out=read=write=total=None
        if len(v)>=10 and not s.quality.get("excluded_conflicting_messages"):
            n=max(1,len(v)//4)
            a=sum(x[0]+x[2]+x[3] for x in v[:n])/n
            b=sum(x[0]+x[2]+x[3] for x in v[-n:])/n
            if a>0 and b>=a*1.5:counts["context_growth"]+=1
        if s.sidechain and total:counts["sidechain_usage"]+=1
        reasoning=None
    else:
        v=s.usage[-1][1] if s.usage and not s.quality["counter_reset"] else None
        if v is None:fresh=out=read=write=total=reasoning=None
        else:
            # cached input is a subset; cache-write field is reported separately.
            inp,out,read,write,reasoning,total=v;fresh=inp-read
    if fresh is not None and read+fresh>0:
        denom=fresh+read+(write if s.provider=="claude" else 0)
        if read/denom<0.25:counts["low_cache_fraction"]+=1
    return {"provider":s.provider,"session_hash":s.sid,"project_hash":s.project,"model":next(iter(s.models)) if len(s.models)==1 else "mixed_or_unknown","sidechain":s.sidechain,"start":s.start,"end":s.end,"calls":len(s.calls),"fresh_input":fresh,"output":out,"cache_read":read,"cache_write":write,"reasoning_output_subset":reasoning,"total_tokens":total,"quality":dict(s.quality),"signals":dict(counts),"output_breakdown":{
        "serialized_bytes":sum(c.length or 0 for c in s.calls),
        "media_string_bytes":sum(c.media_bytes for c in s.calls),
        "non_media_bytes":sum(c.non_media_bytes or 0 for c in s.calls),
        "image_blocks":sum(c.image_blocks for c in s.calls)}}

def snapshot_in_window(path,since,until,quality,window_mode="strict"):
    # Whole-transcript selection avoids subtracting or allocating cumulative
    # counters across a boundary without a trustworthy baseline.
    if window_mode not in ("strict","activity"):
        raise ValueError("Unknown window mode")
    observed=False
    parse_quality=Counter()
    for x in lines(path,parse_quality):
        t=moment(x.get("timestamp"))
        if t is None and window_mode=="activity" and known_untimed_metadata(x):
            quality["window_ignored_metadata_rows"]+=1;continue
        if t is None:
            quality["window_unverifiable_files"]+=1;return False
        observed=True
        if (since is not None and t<since) or (until is not None and t>=until):
            quality["outside_window_files"]+=1;return False
    if parse_quality["invalid_rows"]:
        quality["window_invalid_rows"]+=parse_quality["invalid_rows"]
        quality["window_unverifiable_files"]+=1
        return False
    if not observed:
        quality["window_unverifiable_files"]+=1
    return observed

def analyze(roots,large_bytes=32768,since=None,until=None,window_mode="strict"):
    if since is not None and until is not None and since>=until:
        raise ValueError("since must precede until")
    if window_mode not in ("strict","activity"):
        raise ValueError("Unknown window mode")
    quality=Counter();sessions={};selection_audit=[]
    seen_files=set()
    for provider,root in roots:
        parser=claude if provider=="claude" else codex
        for path in sorted(Path(root).rglob("*.jsonl")):
            if path.is_symlink() or not path.is_file():continue
            digest=hashlib.sha256()
            with path.open("rb") as f:
                for chunk in iter(lambda:f.read(1024*1024),b""):digest.update(chunk)
            fk=(provider,digest.hexdigest())
            audit={"provider":provider,"file_hash":fk[1],"status":"selected"}
            selection_audit.append(audit)
            if since is not None or until is not None:
                file_quality=Counter()
                accepted=snapshot_in_window(path,since,until,file_quality,window_mode)
                quality.update(file_quality)
                audit["ignored_metadata_rows"]=file_quality.get("window_ignored_metadata_rows",0)
                if not accepted:
                    audit["status"]="outside_window" if file_quality.get("outside_window_files") else "unverifiable"
                    continue
            if fk in seen_files:
                quality["identical_files_skipped"]+=1;audit["status"]="identical_duplicate";continue
            seen_files.add(fk);quality["files_parsed"]+=1
            for s in parser(path,quality):
                key=(provider,s.sid)
                if key in sessions:
                    # Partial/forked transcripts with same ID are ambiguous.
                    # Prefer no usage over potentially double-counted totals.
                    existing=sessions[key];existing.quality["ambiguous_session_files"]+=1
                    existing.usage.clear();existing.calls.clear()
                    existing.quality["counter_reset"]+=int(provider=="codex")
                else:sessions[key]=s
    review_evidence=[]
    rows=[summarize(s,large_bytes,review_evidence) for s in sessions.values()]
    for key in ("unclassified_tool_calls", "unknown_mutation_calls"):
        quality[key]=sum(row["quality"].get(key,0) for row in rows)
    for key in {k for row in rows for k in row["quality"] if k.startswith(("read_","repeated_error_"))}:
        quality[key]=sum(row["quality"].get(key,0) for row in rows)
    grouped=defaultdict(list)
    for row in rows:
        if row["start"] is not None and row["end"] is not None and not row["sidechain"] and row["project_hash"]!="unknown":
            grouped[row["project_hash"]].append(row)
    overlap=0
    for group in grouped.values():
        group.sort(key=lambda r:r["start"]);active=[]
        for r in group:
            active=[x for x in active if x["end"]>r["start"]]
            overlap+=len(active);active.append(r)
    signal_counts=Counter({"session_overlap":overlap})
    for r in rows:signal_counts.update(r["signals"])
    signals=[{"type":k,"count":signal_counts.get(k,0) if k not in ("recovery_loop","post_completion","scriptable_judgment") else None,"classification":v,"wasted_tokens":None} for k,v in SIGNALS.items()]
    signals.sort(key=lambda r:(r["count"] is not None,r["count"] or 0),reverse=True)
    aggregates=[]
    for fieldname in ("provider","project_hash","model"):
        groups=defaultdict(list)
        for r in rows:groups[r[fieldname]].append(r)
        for key,group in sorted(groups.items()):
            aggregates.append({"dimension":fieldname,"key":key,"sessions":len(group),"observed_tokens":sum(r["total_tokens"] or 0 for r in group),"unknown_or_partial_sessions":sum(r["total_tokens"] is None or bool(r["quality"].get("excluded_conflicting_messages") or r["quality"].get("ambiguous_session_files") or r["quality"].get("unusable_usage")) for r in group)})
    return apply_reviews({"schema_version":4,"review_evidence":review_evidence,"window":{"since_inclusive":since,"until_exclusive":until,"selection":"whole_transcripts","mode":window_mode},"selection_audit":selection_audit,"quality":dict(quality),"thresholds":{"large_output_bytes":large_bytes,"low_cache_fraction":0.25,"context_growth_ratio":1.5},"session_count":len(rows),"sessions":rows,"aggregates":aggregates,"signals":signals,"top_signals":signals[:10],"waste_ratio":None,"phase_gate":"undetermined","notes":["Signal frequency is not wasted token volume.","Claude cache read/write tokens are separate from fresh input. Codex cached input and reasoning output are subsets; do not add them twice.","Mixed model sessions are not split. Ambiguous session files are excluded from usage. Cross-device project aliases are not inferred.","Overlap is temporal only; no claim of duplicate tasks. Output lengths are serialized UTF-8 bytes, not tokens.", "Large serialized outputs can contain media; large_text_output excludes recognized media strings but includes structural overhead. Never convert image bytes to token cost.", "Strict and activity window modes are different populations. Untimed unknown or activity rows are excluded in both."]})

def write_report(report,destination):
    p = Path(destination)
    p.mkdir(mode=0o700, parents=True, exist_ok=False)
    with ExitStack() as rollback:
        rollback.callback(p.rmdir)

        def open_output(filename):
            path = p / filename
            stream = path.open("x", encoding="utf-8", newline="")
            rollback.callback(path.unlink)
            return stream

        def write_text(filename, content):
            with open_output(filename) as stream:
                stream.write(content)

        write_text("report.json", json.dumps(report, indent=2))
        write_text("review_decisions.json", json.dumps(decision_document(report), indent=2))
        for filename,key in [("sessions.csv","sessions"),("signals.csv","signals"),("aggregates.csv","aggregates"),("review_evidence.csv","review_evidence")]:
            data=report[key]
            with open_output(filename) as f:
                if data:
                    writer=csv.DictWriter(f,fieldnames=list(data[0]));writer.writeheader()
                    for row in data:writer.writerow({k:packed(v) if isinstance(v,(dict,list)) else v for k,v in row.items()})
        rows="".join("<tr><td>"+html.escape(r["type"])+"</td><td>"+html.escape(str(r["count"]))+"</td><td>"+html.escape(r["classification"])+"</td></tr>" for r in report["signals"])
        evidence_rows="".join("<tr><td>"+html.escape(r["evidence_id"])+"</td><td>"+html.escape(r["provider"]+" / "+r["session_hash"][:12])+"</td><td>"+str(r["call_index"])+"</td><td>"+html.escape(", ".join(r["signals"]))+"</td><td>"+html.escape(str(r["non_media_bytes"]))+"</td><td>"+html.escape(str(r["same_request_as_previous"]))+"</td><td>"+html.escape(r["review_hint"])+"</td><td>"+str(r["reviewed"])+"</td><td>"+html.escape(r["review_status"])+"</td><td>"+html.escape(r["review_reason_code"])+"</td></tr>" for r in report.get("review_evidence",[]))
        review_summary=report["review_summary"]
        review_html='<h2>Review status</h2><p>Reviewed: '+str(review_summary["reviewed"])+' / '+str(review_summary["total_cases"])+'. Unreviewed: '+str(review_summary["unreviewed"])+'. Normal: '+str(review_summary["normal"])+'. Improvement candidates: '+str(review_summary["improvement_candidate"])+'. Undetermined: '+str(review_summary["undetermined"])+'. These are reviewer labels, not measured waste or savings.</p>'
        evidence_html='<h2>Review evidence</h2><p>Call indexes are zero-based. Necessity and savings remain undetermined. These records omit raw commands, prompts, original paths and results. Matching error output can come from changed requests.</p><table><thead><tr><th>Case</th><th>Provider / session hash</th><th>Call</th><th>Signals</th><th>Non-media bytes</th><th>Same error request</th><th>Review hint</th><th>Reviewed</th><th>Status</th><th>Reason code</th></tr></thead><tbody>'+evidence_rows+'</tbody></table>'
        write_text("report.html", '<!doctype html><meta charset="utf-8"><title>AI Waste Analyzer</title><h1>Offline diagnostic signals</h1><p>Window mode: ' + html.escape(report['window']['mode']) + '; selected sessions: ' + str(report['session_count']) + '.</p><p>Waste ratio: undetermined. Signal counts are not token savings.</p><p>large_output includes serialized media. large_text_output measures non-media serialization, including structural overhead. Media and text flags may overlap.</p><table><thead><tr><th>Signal</th><th>Count</th><th>Interpretation</th></tr></thead><tbody>'+rows+'</tbody></table>'+review_html+evidence_html)
        rollback.pop_all()

def main(argv=None):
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--version", action="version", version=__version__)
    p.add_argument("--demo", action="store_true", help="analyze the bundled synthetic snapshot")
    p.add_argument("--claude",action="append",default=[])
    p.add_argument("--codex",action="append",default=[])
    p.add_argument("--output",required=True)
    p.add_argument("--large-output-bytes",type=int,help="output threshold in bytes (default: 32768; demo: 256)")
    p.add_argument("--review-decisions",help="validated local JSON decisions for this exact analysis")
    p.add_argument("--window-mode",choices=("strict","activity"),default="strict",
        help="strict requires timestamps on every row; activity exempts only known untimed metadata")
    p.add_argument("--since",help="inclusive timezone-aware ISO timestamp")
    p.add_argument("--until",help="exclusive timezone-aware ISO timestamp")
    args=p.parse_args(argv)
    since=moment(args.since) if args.since else None
    until=moment(args.until) if args.until else None
    if (args.since and since is None) or (args.until and until is None) or (since is not None and until is not None and since>=until):
        p.error("valid timezone-aware bounds required; since must precede until")
    roots=[(name,path) for name in ("claude","codex") for path in getattr(args,name)]
    if args.demo:
        if roots:
            p.error("--demo cannot be combined with --claude or --codex")
        roots = [("claude", Path(__file__).parent / "demo")]
    if not roots or any(not Path(path).is_dir() for _, path in roots):
        p.error("at least one valid snapshot directory or --demo is required")
    threshold = args.large_output_bytes
    if threshold is None:
        threshold = 256 if args.demo else 32768
    if threshold <= 0:
        p.error("--large-output-bytes must be positive")
    destination = Path(args.output)
    if destination.exists() or destination.is_symlink():
        p.error("--output must be a new directory")
    try:
        report = analyze(roots, threshold, since, until, args.window_mode)
        if args.review_decisions:
            document=parse_review_document(Path(args.review_decisions).read_text(encoding="utf-8-sig"))
            report=apply_reviews(report,document)
        write_report(report, destination)
    except ReviewValidationError as exc:
        print("Review decisions rejected: "+str(exc),file=sys.stderr);return 1
    except (OSError,ValueError,TypeError) as exc:
        print("Analysis failed: "+type(exc).__name__,file=sys.stderr);return 1
    print(json.dumps({"sessions":report["session_count"],"quality":report["quality"],"phase_gate":report["phase_gate"]}))
    return 0
if __name__=="__main__":sys.exit(main())
