import json
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from pipeline.caption_models import CaptionProfile
from pipeline.caption_styling import CaptionStyler
from pipeline.job_storage import write_json_atomically, write_text_atomically
from pipeline.media_tools import resolve_ffmpeg_executable, run_media_command
from pipeline.native_chat_recording import file_sha256
from pipeline.saved_caption_service import SavedCaptionService
from pipeline.subtitle_documents import SubtitleDocumentStore
from pipeline.subtitle_editing import open_document, render_document, prepared_transcript
from pipeline.video_renderer import FFmpegRenderer
from pipeline.word_alignment import TimedWord
from test_pipeline import synthetic


class FixedWords:
    def align(self,audio,cues,*args):
        words=[]
        for cue in cues:
            pieces=cue.text.split();step=(cue.end_seconds-cue.start_seconds)/len(pieces)
            words.extend(TimedWord(word,cue.start_seconds+i*step,cue.start_seconds+(i+1)*step) for i,word in enumerate(pieces))
        return words


def make_caption_project(folder, audio_path=None, identity='335577'):
    root=folder/'production';job=root/'2026-12-05/jobs/fixture';work=job/'1'
    work.mkdir(parents=True)
    media=folder/'master.mp4';synthetic(media)
    if audio_path:
        spoken=folder/'spoken-master.mp4'
        run_media_command([resolve_ffmpeg_executable(),'-v','error','-nostdin','-n','-i',str(media),'-i',str(audio_path),
            '-map','0:v:0','-map','1:a:0','-vf',f'drawbox=x=0:y=0:w=16:h=16:color=0x{identity}:t=fill','-af','apad',
            '-t','12','-c:v','libx264','-preset','ultrafast','-c:a','aac',str(spoken)])
        media=spoken
    profile={'aspect':'9:16','fit':'pad','captions':True,'captionProfile':{'sourceLanguage':'en','targetLanguage':'en','style':'word_highlight','model':'small'}}
    transcript={'schemaVersion':1,'language':'en','sourceLanguage':'en','provider':'fixture','model':'small','task':'transcribe','timeOrigin':'clip',
        'inputMedia':str(media),'inputStartSeconds':0,'inputEndSeconds':6,
        'segments':[{'start':0,'end':4,'text':'This is a subtitle tset.'},{'start':4,'end':6,'text':'Keep this sentence.'}]}
    transcript_path=work/'input.json';srt=work/'input.srt';audio=work/'speech.wav'
    write_json_atomically(transcript_path,transcript);write_text_atomically(srt,'1\n00:00:00,000 --> 00:00:04,000\nThis is a subtitle tset.\n\n2\n00:00:04,000 --> 00:00:06,000\nKeep this sentence.\n')
    run_media_command([resolve_ffmpeg_executable(),'-v','error','-nostdin','-n','-i',str(media),'-t','6','-vn','-ar','16000','-ac','1',str(audio)])
    service=SavedCaptionService(transcript_path,srt,audio,CaptionStyler(FixedWords()))
    output=root/'2026-12-05/clips/fixture.mp4';output.parent.mkdir(parents=True)
    metadata=FFmpegRenderer(caption_service=service).render(media,output,0,6,profile)
    clip={'index':0,'status':'ready','path':str(output),'sha256':file_sha256(output),'media':str(media),'mediaOrigin':0,
        'duration':metadata['duration'],'moment':{'start':0,'end':6,'peak':3},'captions':metadata['captions']}
    manifest={'id':'fixture','folder':str(job),'status':'complete','source':{'kind':'local','id':'fixture','url':media.as_uri(),'title':'Fixture clip','duration':12,'start':0,'end':12},
        'renderProfile':profile,'clips':[clip]}
    write_json_atomically(job/'job.json',manifest)
    selected=folder/'delivery/renamed-copy.mp4';selected.parent.mkdir();shutil.copyfile(output,selected)
    return root,selected,clip,job/'job.json'


class SubtitleEditing(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fixture=TemporaryDirectory();cls.folder=Path(cls.fixture.name)
        cls.production,cls.selected,cls.clip,cls.manifest=make_caption_project(cls.folder)

    @classmethod
    def tearDownClass(cls): cls.fixture.cleanup()

    def setUp(self):
        self.storage=TemporaryDirectory();self.store=SubtitleDocumentStore(self.storage.name)
        self.request={'clipPath':str(self.selected),'searchRoots':[str(self.production)]}
        self.document=open_document(self.request,self.store)

    def tearDown(self): self.storage.cleanup()

    def edit(self):
        edits=[{'id':cue['id'],'text':cue['text'].replace('tset','test')} for cue in self.document['segments']]
        return self.store.save(self.document['id'],self.document['revision'],edits)

    def test_import_renamed_copy_and_persist_draft_without_changing_original(self):
        initial=file_sha256(self.selected)
        before=self.manifest.read_bytes()
        document=self.edit()
        reopened=open_document(self.request,SubtitleDocumentStore(self.storage.name))
        self.assertEqual(document['revision'],1)
        self.assertIn('test.',reopened['segments'][0]['text'])
        self.assertIn('tset.',reopened['originalSegments'][0]['text'])
        self.assertEqual(initial,file_sha256(self.selected))
        self.assertEqual(before,self.manifest.read_bytes())
        self.assertEqual([(c['start'],c['end']) for c in reopened['segments']],[(0,4),(4,6)])

    def test_stale_revision_and_changed_timing_are_rejected(self):
        self.edit()
        edits=[{'id':c['id'],'text':c['text']} for c in self.document['segments']]
        with self.assertRaisesRegex(ValueError,'mudaram'):
            self.store.save(self.document['id'],0,edits)
        edits[0]['start']=1
        with self.assertRaisesRegex(ValueError,'inválido'):
            self.store.save(self.document['id'],1,edits)

    def test_srt_contains_corrected_text_and_original_times(self):
        _,srt=prepared_transcript(self.edit())
        self.assertIn('00:00:00,000 --> 00:00:04,000',srt)
        self.assertIn('subtitle test.',srt)
        self.assertNotIn('tset',srt)

    def test_unrelated_mp4_cannot_be_opened_as_a_subtitle_project(self):
        unknown=Path(self.storage.name)/'unknown.mp4';unknown.write_bytes(b'unknown video')
        with self.assertRaisesRegex(ValueError,'projeto'):
            open_document({**self.request,'clipPath':str(unknown)},self.store)

    def test_interrupted_render_is_recovered_without_losing_draft(self):
        document=self.edit();self.store.begin_render('interrupted-render',document)
        reopened=open_document(self.request,self.store)
        self.assertEqual(reopened['revision'],1)
        self.assertEqual(reopened['versions'][0]['status'],'interrupted')

    def test_render_uses_original_media_and_fixed_text_with_yellow_highlights(self):
        document=self.edit();original_hash=file_sha256(self.selected)
        def renderer_factory(caption_service):
            caption_service.caption_styler=CaptionStyler(FixedWords())
            return FFmpegRenderer(caption_service=caption_service)
        request={'id':'corrected-version','documentId':document['id'],'revision':1,
            'selectedPath':str(self.selected),'selectedSha256':original_hash}
        with patch('pipeline.speech_transcriber.WhisperTranscriber.transcribe',side_effect=AssertionError('Must not transcribe edited text')):
            result=render_document(request,self.store,renderer_factory)
        output=Path(result['version']['path'])
        try:
            self.assertNotEqual(output,self.selected)
            self.assertEqual(file_sha256(self.selected),original_hash)
            self.assertEqual(result['version']['dimensions'],[1080,1920])
            self.assertFalse(result['version']['transcriptionRepeated'])
            captions=result['version']['captions']
            self.assertEqual(captions['style'],'word_highlight')
            self.assertIn('test.',Path(captions['srtPath']).read_text())
            self.assertIn('&H48D5FF&',Path(captions['assPath']).read_text())
            reopened=open_document({**self.request,'clipPath':str(output)},self.store)
            self.assertEqual(reopened['id'],self.document['id'])
            repeated=render_document({**request,'id':'repeat-version'},self.store,renderer_factory)
            self.assertEqual(repeated['version']['path'],str(output))
            self.assertEqual(len(repeated['document']['versions']),1)
        finally:
            output.unlink(missing_ok=True)

    def test_renderer_rejects_other_revision_and_unsafe_render_identifier(self):
        request={'id':'../escape','documentId':self.document['id'],'revision':0}
        with self.assertRaisesRegex(ValueError,'Identificador'):
            render_document(request,self.store)
        with self.assertRaisesRegex(ValueError,'rascunho'):
            render_document({**request,'id':'valid','revision':10},self.store)
