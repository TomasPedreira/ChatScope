import json
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from pipeline.review_feedback import FeedbackStore, feedback_request
from pipeline.review_calibration import WeightCalibrator, BASE_WEIGHTS, fit, pairs, measure, features


def add_video(store, identity, count=12, reverse=False, category='selection'):
    source={'id':identity,'kind':'youtube'}
    for i in range(count):
        approved=i%2==0
        good=approved != reverse
        candidate={'start':i*30,'end':i*30+20,'scoring':{'version':2,'featureSchema':'temporal_window_v1','stage':'verified_signals','boundaries':{'version':2},'signalScores':{
            'heatmap':{'calibrated':.9 if good else .1,'quality':.9,'coverage':1},
            'audio':{'calibrated':.1 if good else .9,'quality':.8,'coverage':1},
            'transcript':{'calibrated':.5,'quality':.75,'coverage':1}}}}
        store.record(source,candidate,'approved' if approved else 'rejected',category=category)
    return source


class CalibrationTests(unittest.TestCase):
    def test_waits_for_labels_balance_and_video_diversity(self):
        with TemporaryDirectory() as folder:
            store=FeedbackStore(folder);cal=WeightCalibrator(store)
            source=add_video(store,'a',12)
            self.assertEqual(cal.evaluate(source)['status'],'waiting_for_reviews')
            add_video(store,'a',36)
            self.assertEqual(cal.evaluate(source)['status'],'waiting_for_balanced_videos')
            self.assertIsNone(cal.state(source)['version'])

    def test_bounded_validated_model_provenance_idempotence_and_rollback(self):
        with TemporaryDirectory() as folder:
            store=FeedbackStore(folder);cal=WeightCalibrator(store)
            source=add_video(store,'a');add_video(store,'b');add_video(store,'c')
            result=cal.evaluate(source)
            self.assertEqual(result['status'],'activated')
            self.assertEqual(result['holdout'],'a')
            self.assertLess(result['validation']['after']['loss'],result['validation']['before']['loss'])
            weights=result['weights']
            self.assertAlmostEqual(sum(weights.values()),1)
            for name in weights:self.assertLessEqual(abs(weights[name]-BASE_WEIGHTS[name]),.05000001)
            self.assertEqual(weights['chat'],BASE_WEIGHTS['chat'])
            self.assertEqual(weights['transcript'],BASE_WEIGHTS['transcript'])
            self.assertGreater(weights['heatmap'],BASE_WEIGHTS['heatmap'])
            validation=result['validation']
            records={r['id']:r for r in cal.records(source)}
            self.assertTrue(all(records[i]['source']['id']=='a' for i in validation['validationIds']))
            self.assertTrue(all(records[i]['source']['id']!='a' for i in validation['trainingIds']))
            self.assertFalse(set(validation['validationIds'])&set(validation['trainingIds']))
            self.assertEqual(cal.evaluate(source)['status'],'waiting_for_new_reviews')
            self.assertEqual(cal.resolve(source,BASE_WEIGHTS)['weights'],weights)
            self.assertFalse(cal.resolve(source,{**BASE_WEIGHTS,'heatmap':.2})['applied'])
            cal.configure(False);self.assertFalse(cal.resolve(source,BASE_WEIGHTS)['applied'])
            self.assertFalse(store.metrics()['calibrationAutomatic'])
            cal.configure(True);self.assertTrue(cal.resolve(source,BASE_WEIGHTS)['applied'])
            cal.rollback(source);self.assertIsNone(cal.state(source)['version'])
            with store.connect() as db:self.assertEqual(db.execute('SELECT count(*) FROM weight_models').fetchone()[0],1)

    def test_bad_validation_is_not_activated_and_holdout_stays_reserved(self):
        with TemporaryDirectory() as folder:
            store=FeedbackStore(folder);cal=WeightCalibrator(store)
            source=add_video(store,'a',reverse=True);add_video(store,'b');add_video(store,'c')
            result=cal.evaluate(source)
            self.assertEqual(result['status'],'validation_did_not_improve')
            self.assertIsNone(result['version'])
            self.assertEqual(result['holdout'],'a')

    def test_caption_context_unspecified_rejections_do_not_train_interest(self):
        with TemporaryDirectory() as folder:
            store=FeedbackStore(folder);cal=WeightCalibrator(store)
            source=add_video(store,'a',category='captions');add_video(store,'b',category='context');add_video(store,'c',category='unspecified')
            result=cal.evaluate(source)
            self.assertEqual(result['progress']['eligible'],18)
            self.assertEqual(result['progress']['rejected'],0)
            self.assertIsNone(result['version'])
            self.assertIsNone(store.metrics()['falsePositiveRate'])

    def test_changed_category_is_a_new_label_and_legacy_versions_are_excluded(self):
        with TemporaryDirectory() as folder:
            store=FeedbackStore(folder);cal=WeightCalibrator(store);source=add_video(store,'a',category='captions')
            with store.connect() as db:record=json.loads(db.execute("SELECT payload FROM reviews WHERE decision='rejected' LIMIT 1").fetchone()[0])
            store.record(source,record['candidate'],'rejected',category='selection')
            store.record(source,record['candidate'],'rejected',category='selection')
            self.assertEqual(sum(r['decision']=='rejected' for r in cal.records(source)),1)
            store.record(source,{'start':1000,'end':1020,'scoring':{'version':0}},'approved')
            self.assertEqual(len(cal.records(source)),7)
            with store.connect() as db:self.assertEqual(db.execute('SELECT count(*) FROM history').fetchone()[0],14)

    def test_single_signal_and_overlapping_duplicates_are_unidentifiable(self):
        with TemporaryDirectory() as folder:
            store=FeedbackStore(folder);cal=WeightCalibrator(store);source=add_video(store,'a')
            records=cal.records(source)
            for record in records:
                record['candidate']['scoring']['signalScores']={'audio':record['candidate']['scoring']['signalScores']['audio']}
            self.assertIsNone(fit(BASE_WEIGHTS,records))
            for record in records:record['candidate'].update(start=0,end=20)
            self.assertEqual(pairs(records),[])

    def test_provider_scopes_do_not_leak_and_live_windows_stay_one_video(self):
        with TemporaryDirectory() as folder:
            cal=WeightCalibrator(FeedbackStore(folder))
            self.assertEqual(cal.state({'id':'x','kind':'youtube_live'})['scope'],'youtube:live')
            self.assertEqual(cal.state({'id':'x','kind':'vod'})['scope'],'twitch:recorded')
            self.assertEqual(cal.state({'id':'x','kind':'kick_live'})['scope'],'kick:live')

    def test_failed_calibration_keeps_the_committed_review(self):
        with TemporaryDirectory() as folder:
            request={'root':folder,'operation':'record','source':{'id':'x','kind':'youtube'},'candidate':{'start':0,'end':20},'decision':'approved'}
            with patch('pipeline.review_calibration.WeightCalibrator',side_effect=RuntimeError('test fitting failure')):
                result=feedback_request(request)
            self.assertEqual(result['label']['decision'],'approved')
            self.assertEqual(result['learning']['status'],'error')
            self.assertEqual(FeedbackStore(folder).metrics()['counts']['approved'],1)
