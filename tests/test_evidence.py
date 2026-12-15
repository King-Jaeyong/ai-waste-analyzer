import json
import tempfile
import unittest
from collections import Counter
from pathlib import Path
from analyzer import (analyze, main, moment, make_call, attach_output,
    Session, summarize, snapshot_in_window)
from diagnostics import output_facts, ReadTracker
from test_analyzer import assistant, use, result

class EvidenceTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        self.since=moment("2026-11-10T00:00:00Z")
        self.until=moment("2026-12-07T00:00:00Z")
    def put(self, rows):
        p=self.root/"x.jsonl"
        p.write_text("".join(json.dumps(x)+"\n" for x in rows),encoding="utf-8")
        return p
    def scope(self, rows, mode):
        return snapshot_in_window(self.put(rows),self.since,self.until,Counter(),mode)
    def timed(self):
        return {"type":"user","sessionId":"s","timestamp":"2026-11-11T00:00:00Z"}
    def read(self, start=None, limit=None, output="same", **options):
        args={"file_path":"synthetic.txt",**options}
        if start is not None:args["offset"]=start
        if limit is not None:args["limit"]=limit
        c=make_call("Read",args,"/synthetic")
        if output is not None:attach_output(c,output)
        return c
    def count(self,calls,key="repeated_read"):
        s=Session("claude","synthetic",calls=calls)
        return summarize(s,32768)["signals"].get(key,0)

    def test_strict_stays_default(self):
        rows=[{"type":"atis-latch","sessionId":"s","atis":{}},self.timed()]
        self.put(rows)
        self.assertEqual(analyze([("claude",self.root)],since=self.since,until=self.until)["session_count"],0)
        r=analyze([("claude",self.root)],since=self.since,until=self.until,window_mode="activity")
        self.assertEqual(r["session_count"],1)
        self.assertEqual(r["quality"]["window_ignored_metadata_rows"],1)
        self.assertEqual(r["selection_audit"][0]["status"],"selected")
        self.assertEqual(r["window"]["mode"],"activity")
    def test_activity_rejects_untimed_message(self):
        self.assertFalse(self.scope([self.timed(),{"type":"assistant","message":{}}],"activity"))
    def test_unknown_metadata_key_is_not_exempt(self):
        self.assertFalse(self.scope([self.timed(),{"type":"atis-latch","sessionId":"s","atis":{},"message":{}}],"activity"))
    def test_missing_required_metadata_key_is_not_exempt(self):
        self.assertFalse(self.scope([self.timed(),{"type":"atis-latch","sessionId":"s"}],"activity"))
    def test_metadata_only_is_not_an_activity_window(self):
        self.assertFalse(self.scope([{"type":"mode","mode":"synthetic","sessionId":"s"}],"activity"))
    def test_activity_keeps_exclusive_boundary(self):
        self.assertFalse(self.scope([{"type":"atis-latch","atis":{},"sessionId":"s"},{"timestamp":"2026-12-07T00:00:00Z"}],"activity"))
    def test_activity_keeps_malformed_rejection(self):
        p=self.put([self.timed()])
        with p.open("a",encoding="utf-8") as f:f.write("{broken\n")
        q=Counter()
        self.assertFalse(snapshot_in_window(p,self.since,self.until,q,"activity"))
        self.assertEqual(q["window_invalid_rows"],1)
    def test_invalid_timestamp_on_metadata_is_not_exempt(self):
        self.assertFalse(self.scope([self.timed(),{"type":"mode","mode":"x","sessionId":"s","timestamp":"bad"}],"activity"))
    def test_cli_activity_is_explicit_and_recorded(self):
        self.put([self.timed(),{"type":"mode","sessionId":"s","mode":"x"}])
        out=self.root/"out"
        self.assertEqual(main(["--claude",str(self.root),"--output",str(out),"--since","2026-11-10T00:00:00Z","--until","2026-12-07T00:00:00Z","--window-mode","activity"]),0)
        r=json.loads((out/"report.json").read_text(encoding="utf-8"))
        self.assertEqual(r["window"]["mode"],"activity")
        self.assertEqual(r["schema_version"],4)

    def test_image_payload_is_not_large_text(self):
        raw=[{"type":"image","mimeType":"image/png","data":"A"*40000}]
        facts=output_facts(raw)
        self.assertEqual(facts["media_string_bytes"],40000)
        self.assertLess(facts["non_media_bytes"],32768)
        c=make_call("exec",{},"");attach_output(c,raw)
        self.assertEqual(self.count([c],"large_output"),1)
        self.assertEqual(self.count([c],"large_media_output"),1)
        self.assertEqual(self.count([c],"large_text_output"),0)
    def test_mixed_media_and_large_text_count_both(self):
        c=make_call("exec",{},"")
        attach_output(c,json.dumps([{"type":"image","data":"A"*40000},{"type":"text","text":"x"*40000}]))
        self.assertEqual(self.count([c],"large_media_output"),1)
        self.assertEqual(self.count([c],"large_text_output"),1)
    def test_data_field_alone_is_not_media(self):
        facts=output_facts({"type":"business_record","data":"A"*40000})
        self.assertEqual(facts["media_string_bytes"],0)
    def test_image_example_in_text_is_not_media(self):
        facts=output_facts([{"type":"text","text":"data:image/png;base64,"+"A"*40000}])
        self.assertEqual(facts["media_string_bytes"],0)
    def test_nested_image_source_is_detected(self):
        facts=output_facts({"type":"image","source":{"type":"base64","media_type":"image/png","data":"A"*5000}})
        self.assertEqual(facts["media_string_bytes"],5000)
    def test_escaped_media_bytes_are_accounted_consistently(self):
        facts=output_facts([{"type":"image","data":"A\nB"}])
        self.assertEqual(facts["media_string_bytes"],4)
        self.assertEqual(facts["serialized_bytes"],facts["media_string_bytes"]+facts["non_media_bytes"])
    def test_unicode_text_counts_bytes_not_characters(self):
        self.assertEqual(output_facts("\u4e2d\u6587")["non_media_bytes"],6)
    def test_unhashable_block_type_does_not_crash(self):
        self.assertEqual(output_facts({"type":[],"data":"x"})["media_string_bytes"],0)

    def test_nonoverlap_is_not_repeated(self):
        self.assertEqual(self.count([self.read(1,45),self.read(149,30)]),0)
    def test_same_range_and_same_result_is_candidate(self):
        self.assertEqual(self.count([self.read(1,45),self.read(1,45)]),1)
    def test_same_range_changed_result_is_not_repeated(self):
        self.assertEqual(self.count([self.read(1,45,"before"),self.read(1,45,"after")]),0)
    def test_boundary_continuation_uses_returned_lines(self):
        one=self.read(output="".join(f"{n}\tfirst\n" for n in range(1,547)))
        two=self.read(546,180,"".join(f"{n}\tsecond\n" for n in range(546,726)))
        s=Session("claude","s",calls=[one,two]);r=summarize(s,32768)
        self.assertEqual(r["signals"].get("repeated_read",0),0)
        self.assertEqual(r["quality"]["read_boundary_continuation_calls"],1)
    def test_actual_span_overrides_requested_limit(self):
        one=self.read(1,100,"1\tone\n2\ttwo\n3\tthree\n")
        two=self.read(50,3,"50\tone\n51\ttwo\n52\tthree\n")
        s=Session("claude","s",calls=[one,two]);r=summarize(s,32768)
        self.assertEqual(r["quality"]["read_distinct_range_calls"],1)
    def test_return_to_an_earlier_range_is_detected(self):
        self.assertEqual(self.count([self.read(1,10,"A"),self.read(20,10,"B"),self.read(1,10,"A")]),1)
    def test_unknown_mutation_invalidates_all_ranges(self):
        self.assertEqual(self.count([self.read(1,10),make_call("exec","unknown",""),self.read(1,10)]),0)
    def test_write_invalidates_target(self):
        self.assertEqual(self.count([self.read(1,10),make_call("Edit",{"file_path":"synthetic.txt"},"/synthetic"),self.read(1,10)]),0)
    def test_other_file_write_keeps_target_evidence(self):
        self.assertEqual(self.count([self.read(1,10),make_call("Edit",{"file_path":"other.txt"},"/synthetic"),self.read(1,10)]),1)
    def test_missing_result_is_not_repeated(self):
        self.assertEqual(self.count([self.read(1,10,None),self.read(1,10,None)]),0)
    def test_different_page_selectors_are_not_repeated(self):
        self.assertEqual(self.count([self.read(pages="1"),self.read(pages="2")]),0)
    def test_generic_offset_units_are_not_assumed(self):
        c=make_call("read_file",{"path":"x","offset":0,"length":10},"/synthetic")
        self.assertIsNone(c.requested_span)
    def test_image_repeat_requires_identical_result(self):
        one=make_call("Read",{"file_path":"synthetic.png"},"/synthetic")
        two=make_call("Read",{"file_path":"synthetic.png"},"/synthetic")
        attach_output(one,"image A");attach_output(two,"image B")
        self.assertEqual(self.count([one,two],"repeated_image_read"),0)

    def test_failed_read_is_not_a_successful_repeat(self):
        one=self.read(1,10);one.error="synthetic-error"
        two=self.read(1,10);two.error="synthetic-error"
        self.assertEqual(self.count([one,two]),0)
    def test_generic_returned_numbers_do_not_imply_line_units(self):
        one=make_call("read_file",{"path":"x","offset":0},"/synthetic")
        two=make_call("read_file",{"path":"x","offset":10},"/synthetic")
        attach_output(one,"1\tsame\n2\tsame\n")
        attach_output(two,"1\tsame\n2\tsame\n")
        self.assertIsNone(one.returned_span)
        self.assertEqual(self.count([one,two]),0)

if __name__=="__main__":unittest.main()

