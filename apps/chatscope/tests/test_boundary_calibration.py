from tempfile import TemporaryDirectory
import unittest

from pipeline.review_feedback import FeedbackStore
from pipeline.boundary_calibration import BoundaryCalibrator,BASE_BOUNDARIES


def labels(store,video,approved_pre=10,corrected_pre=12):
    source={'id':video,'kind':'youtube','start':0,'end':2000,'duration':2000}
    for i in range(6):
        onset=i*100+20;ending=onset+35
        candidate={'start':onset-approved_pre,'end':ending+3,'scoring':{'version':2,'boundaries':{'version':2,'momentStart':onset,'momentEnd':ending}}}
        approved=i%2==0
        store.record(source,candidate,'approved' if approved else 'rejected',category='context',
            corrected_range=None if approved else {'start':onset-corrected_pre,'end':ending+3})
    return source


class BoundaryCalibrationTests(unittest.TestCase):
    def test_explicit_corrections_validate_on_reserved_video_and_are_bounded(self):
        with TemporaryDirectory() as folder:
            store=FeedbackStore(folder);cal=BoundaryCalibrator(store)
            source=labels(store,'a');labels(store,'b');labels(store,'c')
            result=cal.evaluate(source)
            self.assertEqual(result['status'],'activated')
            self.assertEqual(result['parameters']['preRollSeconds'],10)
            self.assertEqual(result['holdout'],'a')
            self.assertLess(result['validation']['afterPaddingMAESeconds'],result['validation']['beforePaddingMAESeconds'])
            self.assertFalse(set(result['validation']['trainingIds'])&set(result['validation']['validationIds']))
            self.assertEqual(cal.evaluate(source)['status'],'waiting_for_new_corrections')
            self.assertTrue(cal.resolve(source,BASE_BOUNDARIES)['applied'])
            self.assertFalse(cal.resolve(source,{**BASE_BOUNDARIES,'preRollSeconds':4})['applied'])
            cal.rollback(source);self.assertIsNone(cal.state(source)['version'])

    def test_worse_validation_cannot_change_boundaries(self):
        with TemporaryDirectory() as folder:
            store=FeedbackStore(folder);cal=BoundaryCalibrator(store)
            source=labels(store,'a',approved_pre=2,corrected_pre=4);labels(store,'b');labels(store,'c')
            result=cal.evaluate(source)
            self.assertEqual(result['status'],'validation_did_not_improve')
            self.assertIsNone(result['version'])

    def test_comments_without_times_do_not_guess_a_boundary_direction(self):
        with TemporaryDirectory() as folder:
            store=FeedbackStore(folder);source={'id':'a','kind':'youtube','end':100}
            candidate={'start':10,'end':50,'scoring':{'boundaries':{'momentStart':20,'momentEnd':45}}}
            store.record(source,candidate,'rejected','too short',category='duration')
            self.assertEqual(BoundaryCalibrator(store).records(source),[])
            with self.assertRaises(ValueError):
                store.record(source,candidate,'rejected',category='context',corrected_range={'start':0,'end':190})
