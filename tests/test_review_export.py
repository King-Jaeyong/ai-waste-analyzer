import csv,json,tempfile,unittest
from pathlib import Path
from analyzer import analyze,make_call,attach_output,Session,summarize,write_report
from test_analyzer import assistant,use,result

class ReviewExportTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
    def report(self,rows):
        (self.root/"x.jsonl").write_text("".join(json.dumps(r)+"\n" for r in rows),encoding="utf-8")
        return analyze([("claude",self.root)])
    def error_rows(self,changed=False):
        return [
            assistant("m1",blocks=[use("one","Bash",{"command":"synthetic first"})]),
            result("one","same synthetic error",True),
            assistant("m2",blocks=[use("two","Bash",{"command":"synthetic changed" if changed else "synthetic first"})]),
            result("two","same synthetic error",True)]
    def test_same_request_error_is_distinguished(self):
        r=self.report(self.error_rows());e=r["review_evidence"]
        self.assertEqual(len(e),1)
        self.assertTrue(e[0]["same_request_as_previous"])
        self.assertEqual(e[0]["call_index"],1)
        self.assertEqual(e[0]["previous_call_index"],0)
        self.assertEqual(r["quality"]["repeated_error_same_request_pairs"],1)
        self.assertEqual(e[0]["necessity"],"undetermined")
    def test_changed_request_is_not_labelled_blind_retry(self):
        r=self.report(self.error_rows(True));e=r["review_evidence"][0]
        self.assertFalse(e["same_request_as_previous"])
        self.assertEqual(r["quality"]["repeated_error_changed_request_pairs"],1)
        self.assertIn("changed requests",e["review_hint"])
        self.assertEqual(e["necessity"],"undetermined")
    def test_success_between_errors_breaks_consecutive_match(self):
        rows=self.error_rows()
        rows[2:2]=[assistant("middle",blocks=[use("ok","Bash",{"command":"synthetic ok"})]),result("ok","done")]
        self.assertEqual(self.report(rows)["review_evidence"],[])
    def test_large_result_produces_structural_evidence(self):
        r=self.report([assistant(blocks=[use("x","Read",{"file_path":"private.txt","offset":10,"limit":5})]),result("x","x"*40000)])
        e=r["review_evidence"][0]
        self.assertEqual(e["signals"],["large_text_output"])
        self.assertEqual(e["non_media_bytes"],40000)
        self.assertEqual(e["requested_span"],(10,14))
        self.assertEqual(e["call_kind"],"read")
    def test_multiple_flags_share_one_case_per_call(self):
        rows=[]
        for i in range(2):
            rows.extend([assistant(str(i),blocks=[use(str(i),"Read",{"file_path":"x","offset":1,"limit":10})]),result(str(i),"x"*40000)])
        r=self.report(rows)
        self.assertEqual(len(r["review_evidence"]),2)
        self.assertEqual(r["review_evidence"][1]["signals"],["large_text_output","repeated_read"])
    def test_image_only_outputs_do_not_fill_text_review_list(self):
        raw=[{"type":"image","mimeType":"image/png","data":"A"*40000}]
        r=self.report([assistant(blocks=[use("x","Read",{"file_path":"x.png"})]),result("x",raw)])
        self.assertEqual(r["review_evidence"],[])
        self.assertEqual(next(x["count"] for x in r["signals"] if x["type"]=="large_media_output"),1)
    def test_changed_read_result_does_not_create_repeat_evidence(self):
        rows=[]
        for i,text in enumerate(["one","two"]):
            rows.extend([assistant(str(i),blocks=[use(str(i),"Read",{"file_path":"x","offset":1,"limit":10})]),result(str(i),text)])
        self.assertEqual(self.report(rows)["review_evidence"],[])
    def test_no_raw_data_in_any_export(self):
        rows=[assistant(blocks=[use("x","PRIVATE-TOOL-NAME",{"command":"PRIVATE-COMMAND","path":"PRIVATE-PATH"})]),result("x","PRIVATE-RESULT"*4000)]
        r=self.report(rows);out=self.root/"out";write_report(r,out)
        self.assertEqual(len(r["review_evidence"]),1)
        for f in out.iterdir():
            content=f.read_text(encoding="utf-8")
            for secret in ["PRIVATE-TOOL-NAME","PRIVATE-COMMAND","PRIVATE-PATH","PRIVATE-RESULT"]:
                self.assertNotIn(secret,content,f.name)
    def test_csv_and_json_have_matching_case_ids(self):
        r=self.report(self.error_rows(True));out=self.root/"out";write_report(r,out)
        with (out/"review_evidence.csv").open(encoding="utf-8",newline="") as f:csv_rows=list(csv.DictReader(f))
        self.assertEqual(csv_rows[0]["evidence_id"],r["review_evidence"][0]["evidence_id"])
        self.assertEqual(json.loads(csv_rows[0]["signals"]),["repeated_error"])
    def test_html_explains_index_and_request_relation(self):
        r=self.report(self.error_rows(True));out=self.root/"out";write_report(r,out)
        page=(out/"report.html").read_text(encoding="utf-8")
        self.assertIn("Call indexes are zero-based",page)
        self.assertIn(r["review_evidence"][0]["evidence_id"],page)
        self.assertIn("changed requests",page)
    def test_ambiguous_session_files_have_no_review_evidence(self):
        rows=[assistant("one",blocks=[use("x","Read",{"file_path":"x"})]),result("x","x"*40000)]
        self.report(rows)
        (self.root/"second.jsonl").write_text(json.dumps(assistant("different"))+"\n",encoding="utf-8")
        self.assertEqual(analyze([("claude",self.root)])["review_evidence"],[])
    def test_stable_ids_and_nonaccumulating_derived_counts(self):
        one=make_call("Bash",{"command":"synthetic"},"")
        two=make_call("Bash",{"command":"synthetic"},"")
        attach_output(one,"same");attach_output(two,"same")
        one.error=two.error="same"
        s=Session("claude","synthetic",calls=[one,two])
        first=[];second=[]
        a=summarize(s,32768,first);b=summarize(s,32768,second)
        self.assertEqual(a,b);self.assertEqual(first,second)
        self.assertEqual(b["quality"]["repeated_error_same_request_pairs"],1)
    def test_sessions_and_tokens_unchanged_by_export(self):
        r=self.report(self.error_rows())
        row=r["sessions"][0];out=self.root/"out";write_report(r,out)
        saved=json.loads((out/"report.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["sessions"][0]["total_tokens"],row["total_tokens"])
        self.assertIsNone(saved["waste_ratio"])
        self.assertEqual(saved["schema_version"],4)
    def test_empty_review_list_still_writes_csv(self):
        r=self.report([assistant()]);out=self.root/"out";write_report(r,out)
        self.assertTrue((out/"review_evidence.csv").is_file())
        self.assertEqual(r["review_evidence"],[])

if __name__=="__main__":unittest.main()

