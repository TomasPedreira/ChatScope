from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from pipeline.review_feedback import FeedbackStore, source_key


class ReviewFeedbackTests(unittest.TestCase):
    def test_repeated_reviews_upsert_keep_history_and_do_not_invent_fpr(self):
        with TemporaryDirectory() as folder:
            store = FeedbackStore(folder)
            source = {"id":"video","kind":"youtube"}
            candidate = {"start": 10, "end": 25, "scoring":{"version":1,"signalScores":{"audio":{"raw":.8,"calibrated":.5}}}}
            store.record_analysis(source, [candidate], {})
            store.record(source,candidate,"approved")
            store.record(source,candidate,"approved")
            self.assertEqual(store.metrics()["reviewedCandidates"],1)
            store.record(source,candidate,"rejected","missing context")
            metrics=store.metrics()
            self.assertEqual(metrics["counts"],{"approved":0,"rejected":1,"missed":0})
            self.assertEqual(metrics["approvalRate"],0)
            self.assertIsNone(metrics["falsePositiveRate"])
            with closing(sqlite3.connect(store.path)) as db:
                self.assertEqual(db.execute("SELECT count(*) FROM history").fetchone()[0],2)

    def test_known_missed_moment_resolved_by_later_analysis(self):
        with TemporaryDirectory() as folder:
            store=FeedbackStore(folder);source={"id":"video","kind":"kick"}
            store.record(source,{"start":40,"end":55},"missed")
            self.assertEqual(store.metrics()["unresolvedMissedMoments"],1)
            store.record_analysis(source,[{"start":39,"end":56}],{})
            metrics=store.metrics()
            self.assertEqual(metrics["knownMissedMoments"],1)
            self.assertEqual(metrics["unresolvedMissedMoments"],0)
            self.assertEqual(metrics["labeledMomentRecall"],1)

    def test_concurrent_labels_and_live_identity(self):
        with TemporaryDirectory() as folder:
            store=FeedbackStore(folder);source={"id":"same-channel","kind":"youtube_live","recordingStartedAt":1000}
            with ThreadPoolExecutor(max_workers=4) as executor:
                list(executor.map(lambda i: store.record(source,{"start":i*10,"end":i*10+7},"approved"),range(8)))
            self.assertEqual(store.metrics()["counts"]["approved"],8)
            self.assertNotEqual(source_key(source),source_key({**source,"recordingStartedAt":2000}))
            with self.assertRaises(ValueError): source_key({"id":"channel","kind":"youtube_live"})
            with self.assertRaises(ValueError): store.record(source,{"start":float("nan"),"end":5},"approved")

    def test_analysis_windows_do_not_erase_candidates_from_previous_blocks(self):
        with TemporaryDirectory() as folder:
            store=FeedbackStore(folder)
            first={"id":"video","kind":"youtube","start":0,"end":600}
            second={**first,"start":600,"end":1200}
            store.record_analysis(first,[{"start":40,"end":55}],{})
            store.record(first,{"start":40,"end":55},"approved")
            store.record_analysis(second,[{"start":640,"end":655}],{})
            self.assertEqual(store.metrics()["candidateCount"],2)
            self.assertEqual(store.metrics()["labeledMomentRecall"],1)

    def test_numeric_json_roundtrip_preserves_source_and_window_identity(self):
        with TemporaryDirectory() as folder:
            store=FeedbackStore(folder)
            source={"id":"channel","kind":"youtube_live","recordingStartedAt":1000,"start":0,"end":60}
            roundtrip={**source,"recordingStartedAt":1000.0,"start":0.0,"end":60.0}
            self.assertEqual(source_key(source),source_key(roundtrip))
            store.record_analysis(source,[{"start":10,"end":20}],{})
            store.record_analysis(roundtrip,[{"start":11,"end":21}],{})
            self.assertEqual(store.metrics()["candidateCount"],1)
            self.assertEqual(source_key({"id":"vod","kind":"twitch"}),source_key({"id":"vod","kind":"vod"}))


if __name__ == "__main__": unittest.main()
