import contextlib,copy,io,json,tempfile,unittest
from pathlib import Path
from analyzer import analyze,main,write_report
from review import apply_reviews,analysis_fingerprint,decision_document,parse_review_document,ReviewValidationError
from test_analyzer import assistant,use,result

class ReviewLedgerTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.root=Path(self.tmp.name)
    def report(self,changed=False):
        rows=[
            assistant("read",blocks=[use("read","Read",{"file_path":"x"})]),result("read","x"*40000),
            assistant("first",blocks=[use("first","Bash",{"command":"synthetic first"})]),result("first","synthetic error",True),
            assistant("second",blocks=[use("second","Bash",{"command":"synthetic changed" if changed else "synthetic first"})]),result("second","synthetic error",True)]
        (self.root/"x.jsonl").write_text("".join(json.dumps(r)+"\n" for r in rows),encoding="utf-8")
        return analyze([("claude",self.root)])
    def reviewed(self,report,status="improvement_candidate",reason="retry_same_failed_request"):
        doc=decision_document(report)
        for d,e in zip(doc["decisions"],report["review_evidence"]):
            if "repeated_error" in e["signals"]:
                d.update(reviewed=True,status=status,reason_code=reason)
        return doc
    def test_default_unreviewed_is_not_normal(self):
        r=self.report();s=r["review_summary"]
        self.assertEqual(s["total_cases"],2)
        self.assertEqual(s["reviewed"],0)
        self.assertEqual(s["normal"],0)
        self.assertEqual(s["undetermined"],2)
        self.assertEqual(s["unreviewed"],2)
    def test_label_round_trip_preserves_core_and_no_savings(self):
        r=self.report();doc=self.reviewed(r)
        doc["decisions"][0].update(reviewed=True,status="normal",reason_code="required_for_task")
        marked=apply_reviews(r,doc)
        self.assertEqual(marked["review_summary"]["normal"],1)
        self.assertEqual(marked["review_summary"]["reviewed"],2)
        out=self.root/"out";write_report(marked,out)
        saved=json.loads((out/"report.json").read_text(encoding="utf-8"))
        reused=apply_reviews(saved,parse_review_document((out/"review_decisions.json").read_text(encoding="utf-8")))
        self.assertEqual(reused["review_summary"],marked["review_summary"])
        self.assertEqual(reused["sessions"],r["sessions"])
        self.assertEqual(reused["signals"],r["signals"])
        self.assertIsNone(reused["waste_ratio"])
        self.assertEqual(reused["phase_gate"],"undetermined")
        self.assertIsNone(reused["review_summary"]["measured_savings_ratio"])
        self.assertTrue(all(e["necessity"]=="undetermined" for e in reused["review_evidence"]))
    def test_changed_window_rejects_old_decisions(self):
        r=self.report();doc=self.reviewed(r);changed=copy.deepcopy(r);changed["window"]["mode"]="activity"
        with self.assertRaisesRegex(ReviewValidationError,"analysis_mismatch"):apply_reviews(changed,doc)
    def test_changed_threshold_rejects_old_decisions(self):
        r=self.report();doc=self.reviewed(r);changed=copy.deepcopy(r);changed["thresholds"]["large_output_bytes"]=1
        with self.assertRaisesRegex(ReviewValidationError,"analysis_mismatch"):apply_reviews(changed,doc)
    def test_changed_snapshot_rejects_old_decisions(self):
        r=self.report();doc=self.reviewed(r);changed=copy.deepcopy(r);changed["selection_audit"][0]["file_hash"]="different"
        with self.assertRaisesRegex(ReviewValidationError,"analysis_mismatch"):apply_reviews(changed,doc)
    def test_unknown_and_duplicate_ids_rejected_atomically(self):
        for mode in ("unknown","duplicate"):
            r=self.report();before=copy.deepcopy(r);doc=self.reviewed(r)
            if mode=="unknown":doc["decisions"][0]["evidence_id"]="PRIVATE-UNKNOWN-ID"
            else:doc["decisions"].append(dict(doc["decisions"][0]))
            with self.assertRaises(ReviewValidationError) as ctx:apply_reviews(r,doc)
            self.assertNotIn("PRIVATE-UNKNOWN-ID",str(ctx.exception))
            self.assertEqual(r,before)
    def test_invalid_states_types_and_extra_fields_rejected(self):
        changes=[
            {"status":"waste"},{"status":"normal","reason_code":"retry_same_failed_request"},
            {"reviewed":"true"},{"reviewed":False,"status":"normal","reason_code":"required_for_task"},
            {"reviewed":True,"status":"undetermined","reason_code":"unreviewed"},
            {"notes":"PRIVATE-COMMENT"}]
        for change in changes:
            r=self.report();doc=self.reviewed(r);doc["decisions"][-1].update(change)
            with self.subTest(change=change),self.assertRaises(ReviewValidationError):apply_reviews(r,doc)
        doc=decision_document(self.report());doc["review_schema_version"]=True
        with self.assertRaises(ReviewValidationError):apply_reviews(self.report(),doc)
    def test_free_form_top_level_data_is_rejected(self):
        r=self.report();doc=self.reviewed(r);doc["notes"]="PRIVATE"
        with self.assertRaisesRegex(ReviewValidationError,"invalid_document"):apply_reviews(r,doc)
    def test_reason_cannot_claim_same_request_after_change(self):
        r=self.report(True)
        with self.assertRaisesRegex(ReviewValidationError,"reason_conflicts_with_evidence"):apply_reviews(r,self.reviewed(r))
        ok=apply_reviews(r,self.reviewed(r,"undetermined","changed_error_request"))
        self.assertEqual(ok["review_summary"]["reviewed"],1)
        self.assertEqual(ok["review_summary"]["improvement_candidate"],0)
    def test_changed_request_reason_requires_changed_error_evidence(self):
        r=self.report()
        with self.assertRaisesRegex(ReviewValidationError,"reason_conflicts_with_evidence"):
            apply_reviews(r,self.reviewed(r,"undetermined","changed_error_request"))
    def test_partial_decisions_leave_other_cases_unreviewed(self):
        r=self.report();doc=self.reviewed(r);doc["decisions"]=[d for d in doc["decisions"] if d["reviewed"]]
        s=apply_reviews(r,doc)["review_summary"]
        self.assertEqual((s["reviewed"],s["unreviewed"],s["improvement_candidate"]),(1,1,1))
    def test_reviewed_unknown_is_distinct_from_unreviewed(self):
        r=self.report();s=apply_reviews(r,self.reviewed(r,"undetermined","insufficient_context"))["review_summary"]
        self.assertEqual((s["reviewed"],s["unreviewed"],s["undetermined"]),(1,1,2))
    def test_duplicate_json_keys_and_invalid_json_are_rejected(self):
        for text in ['{"review_schema_version":1,"review_schema_version":1}', '{"decisions":[{"status":"normal","status":"undetermined"}]}']:
            with self.assertRaisesRegex(ReviewValidationError,"duplicate_json_key"):parse_review_document(text)
        with self.assertRaisesRegex(ReviewValidationError,"invalid_json"):parse_review_document("{bad")
    def test_cli_rejects_bad_decisions_before_output_creation(self):
        self.report();doc=decision_document(self.report());doc["analysis_fingerprint"]="wrong"
        path=self.root/"bad.json";path.write_text(json.dumps(doc));out=self.root/"not-created"
        stderr=io.StringIO()
        with contextlib.redirect_stderr(stderr):
            code=main(["--claude",str(self.root),"--output",str(out),"--review-decisions",str(path)])
        self.assertEqual(code,1);self.assertFalse(out.exists())
        self.assertEqual(stderr.getvalue().strip(),"Review decisions rejected: analysis_mismatch")
    def test_cli_applies_valid_review_and_emits_editable_copy(self):
        r=self.report();path=self.root/"reviews.json";path.write_text(json.dumps(self.reviewed(r)));out=self.root/"out"
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(main(["--claude",str(self.root),"--output",str(out),"--review-decisions",str(path)]),0)
        saved=json.loads((out/"report.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["review_summary"]["improvement_candidate"],1)
        self.assertTrue(any(d["reviewed"] for d in json.loads((out/"review_decisions.json").read_text(encoding="utf-8"))["decisions"]))
        self.assertIn("These are reviewer labels", (out/"report.html").read_text(encoding="utf-8"))
    def test_applied_reviews_are_idempotent_and_do_not_modify_input(self):
        r=self.report();before=copy.deepcopy(r);doc=self.reviewed(r)
        first=apply_reviews(r,doc);second=apply_reviews(first,doc)
        self.assertEqual(first,second);self.assertEqual(r,before)
        self.assertEqual(analysis_fingerprint(r),analysis_fingerprint(first))

if __name__=="__main__":unittest.main()

