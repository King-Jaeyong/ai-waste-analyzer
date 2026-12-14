import json
import tempfile
import unittest
from pathlib import Path
from analyzer import analyze,write_report

C={"input_tokens":10,"output_tokens":5,"cache_read_input_tokens":20,"cache_creation_input_tokens":2}
def assistant(mid="m1",usage=C,blocks=None,ts="2026-01-01T00:00:00Z",sid="session",side=False):
    return {"type":"assistant","sessionId":sid,"isSidechain":side,"cwd":"/synthetic/project","timestamp":ts,"message":{"id":mid,"model":"claude-example","usage":usage,"content":blocks or []}}
def use(id,name,inp):
    return {"type":"tool_use","id":id,"name":name,"input":inp}
def result(id,value,error=False):
    return {"type":"user","sessionId":"session","cwd":"/synthetic/project","message":{"content":[{"type":"tool_result","tool_use_id":id,"content":value,"is_error":error}]}}
def xtokens(inp,out,cache):
    return {"input_tokens":inp,"output_tokens":out,"cached_input_tokens":cache,"cache_write_input_tokens":0,"reasoning_output_tokens":0,"total_tokens":inp+out}
def event(t,p):
    return {"type":t,"timestamp":"2026-01-01T00:00:00Z","payload":p}
class Tests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup);self.root=Path(self.temp.name)
    def put(self,name,rows):
        (self.root/name).write_text("".join(json.dumps(r)+"\n" for r in rows),encoding="utf-8")
    def run_analysis(self,provider="claude"):
        return analyze([(provider,self.root)],32)
    def test_duplicate(self):
        a=assistant();self.put("a.jsonl",[a,a])
        r=self.run_analysis()["sessions"][0];self.assertEqual(r["total_tokens"],37);self.assertEqual(r["quality"]["duplicate_usage_rows"],1)
    def test_conflict(self):
        self.put("a.jsonl",[assistant(),assistant(usage={**C,"output_tokens":8}),assistant("m2")])
        r=self.run_analysis()["sessions"][0];self.assertEqual(r["total_tokens"],37);self.assertEqual(r["quality"]["excluded_conflicting_messages"],1)
    def test_codex_cumulative(self):
        a=event("event_msg",{"type":"token_count","info":{"total_token_usage":xtokens(100,20,50)}})
        b=event("event_msg",{"type":"token_count","info":{"total_token_usage":xtokens(200,40,80)}})
        self.put("a.jsonl",[a,a,b])
        r=self.run_analysis("codex")["sessions"][0];self.assertEqual(r["total_tokens"],240);self.assertEqual(r["fresh_input"],120)
    def test_reset(self):
        self.put("a.jsonl",[event("event_msg",{"type":"token_count","info":{"total_token_usage":xtokens(i,20,0)}}) for i in [100,50]])
        self.assertIsNone(self.run_analysis("codex")["sessions"][0]["total_tokens"])
    def test_reads_and_write(self):
        rows=[assistant("a",blocks=[use("1","Read",{"file_path":"example.png"})]),assistant("b",blocks=[use("2","Read",{"file_path":"example.png"})]),assistant("c",blocks=[use("3","Edit",{"file_path":"example.png"})]),assistant("d",blocks=[use("4","Read",{"file_path":"example.png"})])]
        rows=[rows[0],result("1","same synthetic image"),rows[1],result("2","same synthetic image"),rows[2],rows[3],result("4","same synthetic image")]
        self.put("a.jsonl",rows);r=self.run_analysis()["sessions"][0]["signals"];self.assertEqual(r["repeated_read"],1);self.assertEqual(r["repeated_image_read"],1)
    def test_unknown_mutation(self):
        self.put("a.jsonl",[assistant("a",blocks=[use("1","Read",{"file_path":"x"})]),assistant("b",blocks=[use("2","Bash",{"command":"some command"})]),assistant("c",blocks=[use("3","Read",{"file_path":"x"})])])
        row=self.run_analysis()["sessions"][0]
        self.assertNotIn("repeated_read",row["signals"])
        self.assertEqual(row["quality"]["unknown_mutation_calls"],1)
    def test_unclassified_tool_coverage(self):
        self.put("a.jsonl",[assistant(blocks=[use("1","UnrecognizedTool",{"file_path":"x"})])])
        row=self.run_analysis()["sessions"][0]
        self.assertEqual(row["quality"]["unclassified_tool_calls"],1)
        self.assertNotIn("repeated_read",row["signals"])
    def test_error_and_status(self):
        rows=[]
        for i in range(2):
            rows.extend([assistant(str(i),blocks=[use(str(i),"Bash",{"command":"git status"})]),result(str(i),"private synthetic error output"*3,True)])
        self.put("a.jsonl",rows);r=self.run_analysis()["sessions"][0]["signals"];self.assertEqual(r["repeated_status"],1);self.assertEqual(r["repeated_error"],1);self.assertEqual(r["large_output"],2)
    def test_exec_orchestration_is_mutation_barrier(self):
        rows=[event("response_item",{"type":"function_call","name":name,"call_id":str(i),"arguments":args}) for i,(name,args) in enumerate([("read_file",{"path":"x"}),("exec","await tools.exec_command({cmd: synthetic})"),("read_file",{"path":"x"})])]
        self.put("a.jsonl",rows)
        row=self.run_analysis("codex")["sessions"][0]
        self.assertNotIn("repeated_read",row["signals"])
        self.assertEqual(row["quality"]["unknown_mutation_calls"],1)
        self.assertEqual(row["quality"]["unclassified_tool_calls"],0)
    def test_codex_cmd_status(self):
        rows=[event("response_item",{"type":"function_call","name":"exec_command","call_id":str(i),"arguments":json.dumps({"cmd":"git status --short"})}) for i in range(2)]
        self.put("a.jsonl",rows)
        row=self.run_analysis("codex")["sessions"][0]
        self.assertEqual(row["signals"]["repeated_status"],1)
        self.assertEqual(row["quality"]["unknown_mutation_calls"],0)
    def test_status_argument_cannot_disguise_unknown_tool(self):
        self.put("a.jsonl",[assistant("a",blocks=[use("1","Read",{"file_path":"x"})]),assistant("b",blocks=[use("2","UnknownTool",{"command":"git status"})]),assistant("c",blocks=[use("3","Read",{"file_path":"x"})])])
        row=self.run_analysis()["sessions"][0]
        self.assertNotIn("repeated_read",row["signals"])
        self.assertEqual(row["quality"]["unclassified_tool_calls"],1)
    def test_compound_codex_command_invalidates_read(self):
        rows=[event("response_item",{"type":"function_call","name":name,"call_id":str(i),"arguments":json.dumps(args)}) for i,(name,args) in enumerate([("read_file",{"path":"x"}),("exec_command",{"cmd":"git status; write-something"}),("read_file",{"path":"x"})])]
        self.put("a.jsonl",rows)
        row=self.run_analysis("codex")["sessions"][0]
        self.assertNotIn("repeated_read",row["signals"])
        self.assertEqual(row["quality"]["unknown_mutation_calls"],1)
    def test_report_no_raw(self):
        self.put("a.jsonl",[assistant(blocks=[use("id","Read",{"file_path":"PRIVATE-SYNTHETIC.txt"})]),result("id","PRIVATE-SYNTHETIC")]);r=self.run_analysis()
        out=self.root/"report";write_report(r,out)
        for p in out.iterdir():self.assertNotIn("PRIVATE-SYNTHETIC",p.read_text())
        self.assertIsNone(r["waste_ratio"])
    def test_identical_files(self):
        for name in ["a.jsonl","b.jsonl"]:self.put(name,[assistant()])
        r=self.run_analysis();self.assertEqual(r["session_count"],1);self.assertEqual(r["quality"]["identical_files_skipped"],1)
    def test_ambiguous_files(self):
        self.put("a.jsonl",[assistant("a")]);self.put("b.jsonl",[assistant("b")])
        r=self.run_analysis()["sessions"][0];self.assertIsNone(r["total_tokens"]);self.assertEqual(r["quality"]["ambiguous_session_files"],1)
    def test_overlap_not_waste(self):
        self.put("a.jsonl",[assistant("a",sid="one"),assistant("b",sid="one",ts="2026-01-01T01:00:00Z"),assistant("c",sid="two"),assistant("d",sid="two",ts="2026-01-01T01:00:00Z")])
        r=self.run_analysis();self.assertEqual(next(x["count"] for x in r["signals"] if x["type"]=="session_overlap"),1);self.assertIsNone(r["waste_ratio"])
    def test_no_usage(self):
        self.put("a.jsonl",[{"type":"user","sessionId":"a"}]);self.assertIsNone(self.run_analysis()["sessions"][0]["total_tokens"])
