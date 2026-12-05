from pathlib import Path
from tempfile import TemporaryDirectory
import json
import unittest
from unittest.mock import patch

from pipeline.clip_presentation import timestamp_title,source_folder,available_clip_path
from pipeline.clip_production import render_clip_batch
from pipeline.review_index import build_review_index


class ClipPresentationTests(unittest.TestCase):
    def test_timestamp_rollovers_and_non_destructive_names(self):
        self.assertEqual(timestamp_title(0),'00:00:00.000')
        self.assertEqual(timestamp_title(3661.250),'01:01:01.250')
        self.assertEqual(timestamp_title(59.9998),'00:01:00.000')
        with self.assertRaises(ValueError):timestamp_title(float('nan'))
        with TemporaryDirectory() as folder:
            path=available_clip_path(folder,1.25);path.write_bytes(b'preserved')
            self.assertEqual(available_clip_path(folder,1.25).name,'00-00-01.250--0002.mp4')
            self.assertEqual(path.read_bytes(),b'preserved')
        self.assertNotEqual(source_folder({'id':'a','kind':'youtube'}),source_folder({'id':'b','kind':'youtube'}))
        self.assertNotEqual(source_folder({'id':'a','kind':'youtube_live'},1000),source_folder({'id':'a','kind':'youtube_live'},2000))

    def test_production_and_index_follow_source_time_not_score(self):
        class FakeRenderer:
            def render(self,source,output,start,end,*args,**kwargs):
                Path(output).write_bytes(f'{start}-{end}'.encode())
                return {'duration':end-start,'width':1080,'height':1920}
        with TemporaryDirectory() as folder:
            root=Path(folder);source_file=root/'source.mp4';source_file.write_bytes(b'source')
            source={'id':'fixture','kind':'local','url':source_file.as_uri(),'title':'Fixture','start':0,'end':120,'duration':120}
            request={'id':'timeline-test','root':str(root),'source':source,'topic':'fixture',
                'clipProfile':{'duration':90,'beforePeak':20},'renderProfile':{'aspect':'9:16','fit':'pad','captions':False},
                'localMedia':str(source_file),'mediaOrigin':0,
                'moments':[{'start':60,'end':70,'reason':'Higher score','strength':.9},{'start':10,'end':20,'strength':.5}]}
            with patch('pipeline.clip_production.FFmpegRenderer',FakeRenderer):result=render_clip_batch(request)
            self.assertEqual(result['status'],'complete')
            self.assertEqual([c['moment']['start'] for c in result['clips']],[10,60])
            self.assertEqual([Path(c['path']).name for c in result['clips']],['00-00-10.000.mp4','00-01-00.000.mp4'])
            self.assertEqual([c['title'] for c in result['clips']],['00:00:10.000','00:01:00.000'])
            self.assertTrue(all(Path(c['manifestPath']).is_file() for c in result['clips']))
            index=(Path(result['folder']).parent.parent/'clips-index.md').read_text(encoding='utf8')
            self.assertLess(index.index('00:00:10.000'),index.index('00:01:00.000'))
            self.assertIn('Motivo não registado',index)
