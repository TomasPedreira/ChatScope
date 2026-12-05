from pathlib import Path
from tempfile import TemporaryDirectory
import hashlib
import json
import unittest
from pipeline.review_feedback import FeedbackStore
from pipeline.review_catalog import gallery_request


def fixture(folder):
    root=Path(folder)/'media';daily=root/'daily';day=daily/'2026-12-05';day.mkdir(parents=True)
    sources=[]
    for i in range(5):
        production=root/'reclips'/str(i)/'production'/'2026-12-05'
        clip_path=production/'clips'/'topic'/f'job{i}-01.mp4';clip_path.parent.mkdir(parents=True)
        clip_path.write_bytes(b'local mp4 fixture'+bytes([i]));digest=hashlib.sha256(clip_path.read_bytes()).hexdigest()
        manifest=production/'jobs'/f'job{i}'/'job.json';manifest.parent.mkdir(parents=True)
        moment={'start':10,'end':50,'scoring':{'version':1,'boundaries':{'version':2}}}
        clip={'status':'ready','path':str(clip_path),'sha256':digest,'duration':40,'moment':moment,
              'captions':{'status':'ready' if i else 'disabled'}}
        manifest.write_text(json.dumps({'source':{'id':f'video{i}','kind':'youtube','title':'<script>unsafe</script>','start':0,'end':100},'clips':[clip],'clipProfile':{}}))
        delivery=Path(folder)/'OneDrive'/f'{i}.mp4';delivery.parent.mkdir(exist_ok=True);delivery.write_bytes(clip_path.read_bytes())
        state=root/'reclips'/str(i)/'state.json'
        state.write_text(json.dumps({'ready':[{'originalPath':str(clip_path),'sha256':digest,'path':str(delivery),'moment':{'start':99}}]}))
        sources.append({'id':f'video{i}','topic':f'topic{i}','statePath':str(state)})
    (day/'sources.json').write_text(json.dumps({'sources':sources}))
    return {'root':str(daily),'mediaRoot':str(root),'date':'2026-12-05'},FeedbackStore(daily)


class CatalogTests(unittest.TestCase):
    def test_all_sources_without_caption_requirement_and_trusted_intervals(self):
        with TemporaryDirectory() as folder:
            request,store=fixture(folder)
            result=gallery_request({**request,'operation':'gallery_list'},store)
            self.assertEqual(len(result['clips']),5)
            self.assertEqual(result['warnings'],[])
            self.assertFalse(result['clips'][0]['canEditSubtitles'])
            item=result['clips'][0]
            opened=gallery_request({**request,'operation':'gallery_open','itemId':item['id']},store)
            self.assertEqual(opened['moment']['start'],10)
            saved=gallery_request({**request,'operation':'gallery_record','itemId':item['id'],'decision':'approved','candidate':{'start':99}},store)
            self.assertEqual(saved['label']['candidate']['start'],10)
            listed=gallery_request({**request,'operation':'gallery_list'},store)
            self.assertEqual(listed['clips'][0]['review']['decision'],'approved')
            with self.assertRaisesRegex(ValueError,'motivo'):
                gallery_request({**request,'operation':'gallery_record','itemId':item['id'],'decision':'rejected'},store)

    def test_rejects_modified_deliveries_and_outside_metadata(self):
        with TemporaryDirectory() as folder:
            request,store=fixture(folder)
            item=gallery_request({**request,'operation':'gallery_list'},store)['clips'][0]
            Path(item['path']).write_bytes(b'changed')
            with self.assertRaisesRegex(ValueError,'mudou'):
                gallery_request({**request,'operation':'gallery_record','itemId':item['id'],'decision':'approved'},store)
            self.assertEqual(store.metrics()['recordCount'],0)
            request['date']='../../outside'
            with self.assertRaises(ValueError):gallery_request({**request,'operation':'gallery_list'},store)
