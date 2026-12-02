"""Original pixels only: archive identity, clocks, adapters and an offline browser capture."""

import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from threading import Thread
import time
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from pipeline.chat_models import ChatProfile
from pipeline.native_chat_recording import NativeChatRecording, file_sha256
from pipeline.native_chat_targets import YouTubeNativeChatProvider, TwitchNativeChatProvider, KickNativeChatProvider, NativeChatTarget, NativeChatUnavailable
from pipeline.native_chat_service import NativeChatService, NativeChatLayerRenderer
from pipeline.native_chat_capture import capture_request, NativeChatAcquisition
from pipeline.media_tools import run_media_command, resolve_ffmpeg_executable


class OriginalChatContracts(unittest.TestCase):
    def test_native_is_the_only_appearance_and_unavailable_chat_is_optional_by_default(self):
        self.assertEqual(ChatProfile.from_dict({'enabled':True}).appearance,'native')
        self.assertFalse(ChatProfile.from_dict({'enabled':True}).required)
        for value in [{'appearance':'reconstructed'},{'appearance':'html'}]:
            with self.subTest(value=value),self.assertRaises(ValueError):ChatProfile.from_dict(value)

    def test_message_archives_never_masquerade_as_original_recordings(self):
        with TemporaryDirectory() as folder:
            path=Path(folder)/'messages.json'
            path.write_text(json.dumps({'schemaVersion':1,'provider':'twitch','sourceId':'123','timeOrigin':'source','messages':[],'appearance':'native'}))
            with self.assertRaisesRegex(ValueError,'gravação original'):NativeChatRecording.read(path,verify_media=False)
            with self.assertRaisesRegex(ValueError,'gravação original'):
                NativeChatService().acquire({'kind':'twitch','id':'123','url':'https://www.twitch.tv/videos/123'},0,5,folder,ChatProfile(archive_path=str(path),enabled=True,required=True))

    def test_import_identity_bounds_and_live_session_are_enforced(self):
        with TemporaryDirectory() as folder:
            video=Path(folder)/'recording.mp4';video.write_bytes(b'archive validation fixture, not media')
            path=Path(folder)/'native-chat.json'
            native=NativeChatRecording('twitch','channel','recording',-1,10,video,file_sha256(video),'external_recording','https://www.twitch.tv/channel',1000)
            native.write(path);restored=NativeChatRecording.read(path,verify_media=False)
            source={'kind':'twitch_live','id':'channel'}
            self.assertEqual(restored.window(source,0,5,recording_started_at=1000),(1,6))
            for other,start,end,utc in [({'kind':'twitch_live','id':'other'},0,5,1000),(source,0,5,2000),(source,0,11,1000),(source,-2,1,1000)]:
                with self.subTest(start=start,end=end,utc=utc),self.assertRaises(ValueError):restored.window(other,start,end,recording_started_at=utc)
            restored.rebase_recording(1001)
            self.assertEqual(restored.source_start,-2)
            self.assertEqual(restored.origin_utc,1001)
            video.write_bytes(b'changed')
            with self.assertRaisesRegex(ValueError,'alterada'):NativeChatRecording.read(path,verify_media=False)

    def test_native_archive_cannot_reference_files_outside_its_directory(self):
        with TemporaryDirectory() as folder:
            root=Path(folder);child=root/'archive';child.mkdir();video=root/'secret.mp4';video.write_bytes(b'x')
            value={'schemaVersion':1,'kind':'native_chat_recording','provider':'local','sourceId':'x','timeOrigin':'source','sourceStart':0,'sourceEnd':5,'captureOrigin':'external_recording','videoFile':'../secret.mp4','videoSha256':file_sha256(video)}
            path=child/'chat.json';path.write_text(json.dumps(value))
            with self.assertRaisesRegex(ValueError,'fora da pasta'):NativeChatRecording.read(path,verify_media=False)

    def test_live_and_replay_targets_are_distinct_and_clip_uses_native_vod_clock(self):
        youtube=YouTubeNativeChatProvider()
        source={'url':'https://www.youtube.com/live/1xO4ZbgNZtQ','duration':39928}
        self.assertIn('/live_chat?',youtube.target(source,True).page_url)
        self.assertIn('/watch?',youtube.target(source,False).page_url)
        self.assertEqual(youtube.target(source,False).frame_selector,'iframe#chatframe')
        twitch=TwitchNativeChatProvider(clip_resolver=lambda slug:{'videoOffsetSeconds':123.5,'video':{'id':'123456','lengthSeconds':1000}})
        target=twitch.target({'url':'https://clips.twitch.tv/PublicClip'},False)
        self.assertEqual(target.page_url,'https://www.twitch.tv/videos/123456')
        self.assertEqual(target.seek_offset,123.5)
        self.assertIn('video-chat',target.panel_selector)
        self.assertIn('/popout/',twitch.target({'url':'https://www.twitch.tv/channel'},True).page_url)
        kick=KickNativeChatProvider()
        self.assertEqual(kick.target({'url':'https://kick.com/channel'},True).page_url,'https://kick.com/popout/channel/chat')
        with self.assertRaises(NativeChatUnavailable):kick.target({'url':'https://kick.com/channel/videos/id'},False)

    def test_live_without_recorded_original_is_blocked_before_capture(self):
        with TemporaryDirectory() as folder,patch('pipeline.native_chat_service.NativeChatAcquisition') as capture:
            with self.assertRaisesRegex(NativeChatUnavailable,'não foi gravado'):
                NativeChatService().acquire({'kind':'youtube_live','id':'video'},0,5,folder,ChatProfile(enabled=True,required=True))
            capture.assert_not_called()

    def test_original_ready_signal_does_not_require_finished_manifest(self):
        with TemporaryDirectory() as folder:
            capture=NativeChatAcquisition({'id':'x'},'youtube',0,30,folder,True)
            capture.destination.with_suffix('.ready').write_text('{}')
            capture.wait_until_ready()
            self.assertFalse(capture.destination.exists())

    def test_unavailable_original_continues_without_reconstructed_chat(self):
        with TemporaryDirectory() as folder, patch('pipeline.native_chat_service.NativeChatAcquisition') as capture:
            recording, metadata = NativeChatService().acquire(
                {'kind':'youtube_live','id':'video'},0,5,folder,ChatProfile(enabled=True))
            self.assertIsNone(recording)
            self.assertEqual(metadata['status'],'unavailable')
            self.assertEqual(metadata['fallback'],'without_chat')
            self.assertNotIn('captureOrigin',metadata)
            capture.assert_not_called()

    def test_original_renderer_rejects_reconstruction_and_modified_capture(self):
        with TemporaryDirectory() as folder, patch('pipeline.native_chat_service.run_media_command') as encode:
            path=Path(folder)/'native.mp4';path.write_bytes(b'original fixture bytes')
            recording=NativeChatRecording('local','video','source',0,5,path,file_sha256(path),'reconstructed','file:///fixture.mp4')
            args=(recording,0,5,folder,ChatProfile(enabled=True),None,{'kind':'local','id':'video'})
            with self.assertRaisesRegex(NativeChatUnavailable,'gravação original'):NativeChatLayerRenderer().write(*args)
            recording.capture_origin='external_recording';path.write_bytes(b'modified')
            with self.assertRaisesRegex(NativeChatUnavailable,'alterada'):NativeChatLayerRenderer().write(*args)
            encode.assert_not_called()


class OriginalChatBrowserCapture(unittest.TestCase):
    def test_pixels_are_recorded_from_an_offline_fixture_without_message_reconstruction(self):
        with TemporaryDirectory() as folder:
            root=Path(folder);page=root/'fixture.html'
            page.write_text('<!doctype html><meta charset="utf-8"><style>body{margin:0}.original-panel{position:fixed;left:100px;top:100px;width:360px;height:300px;background:rgb(12,34,56);color:white;overflow:hidden}</style><div class="original-panel">OFFLINE CAPTURE FIXTURE</div>',encoding='utf-8')
            destination=root/'native-chat.json'
            target=NativeChatTarget('local',page.as_uri(),'.original-panel')
            class Registry:
                def resolve(self,provider):return self
                def target(self,source,live):return target
            ready=destination.with_suffix('.ready');stop=destination.with_suffix('.stop')
            def finish():
                deadline=time.monotonic()+30
                while not ready.exists() and time.monotonic()<deadline:time.sleep(.05)
                if ready.exists():time.sleep(1.5);stop.touch()
            thread=Thread(target=finish,daemon=True);thread.start()
            with patch('pipeline.native_chat_capture.NativeChatProviderRegistry',Registry):
                capture_request({'source':{'id':'fixture','url':page.as_uri()},'provider':'local','live':True,'start':0,'end':2,'destination':str(destination)})
            thread.join(timeout=1)
            error=destination.with_suffix('.error.json')
            self.assertFalse(error.exists(),error.read_text() if error.exists() else '')
            recording=NativeChatRecording.read(destination)
            self.assertEqual(recording.capture_origin,'external_recording')
            pixel=run_media_command([resolve_ffmpeg_executable(),'-v','error','-i',str(recording.video_path),'-vf','crop=2:2:10:100','-frames:v','1','-f','rawvideo','-pix_fmt','rgb24','pipe:1'])
            for actual,expected in zip(pixel[:3],(12,34,56)):self.assertLess(abs(actual-expected),8)
            self.assertFalse((root/'chat.ass').exists())


if __name__=='__main__':unittest.main()
