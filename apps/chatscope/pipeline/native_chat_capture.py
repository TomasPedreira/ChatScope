"""Bounded official-browser capture, isolated from the application and its personal browser profiles."""
import json
from pathlib import Path
import shutil
import subprocess
import sys
import time
from .native_chat_targets import NativeChatProviderRegistry, NativeChatUnavailable
from .native_chat_recording import NativeChatRecording, file_sha256
from .job_storage import write_json_atomically, write_text_atomically
from .media_tools import run_media_command, resolve_ffmpeg_executable, probe_video

def browser_dependencies():
    node = shutil.which('node')
    roots = [Path(__file__).resolve().parents[1], Path(sys.executable).resolve().parents[2]]
    playwright = next((root / 'node_modules' / 'playwright' for root in roots if (root / 'node_modules' / 'playwright' / 'package.json').is_file()), None)
    if not node or playwright is None:
        raise NativeChatUnavailable('A captura original exige Node, Playwright e um browser compatível. Executa Setup-Media.ps1 -Chat.')
    return (node, playwright)

def terminate_owned_tree(process):
    if process is not None and process.poll() is None:
        if sys.platform == 'win32':
            subprocess.run(['taskkill', '/PID', str(process.pid), '/T', '/F'], stdin=subprocess.DEVNULL, capture_output=True, timeout=10, creationflags=134217728)
        if process.poll() is None:
            process.kill()
        process.wait(timeout=5)

def capture_request(request):
    destination = Path(request['destination'])
    folder = destination.parent
    error_path = destination.with_suffix('.error.json')
    try:
        target = NativeChatProviderRegistry().resolve(request['provider']).target(request['source'], request['live'])
        node, playwright = browser_dependencies()
        frames = folder / 'native-frames'
        frames.mkdir(parents=True, exist_ok=False)
        payload = {**request, 'target': target.to_dict(), 'playwrightPath': str(playwright), 'framesDirectory': str(frames), 'framesManifest': str(folder / 'native-frames.json'), 'readyFile': str(destination.with_suffix('.ready')), 'stopFile': str(destination.with_suffix('.stop')), 'panelWidth': 1080, 'panelHeight': 606}
        process = subprocess.Popen([node, str(Path(__file__).with_name('native_chat_browser.cjs'))], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=134217728 if sys.platform == 'win32' else 0)
        try:
            _, diagnostic = process.communicate(input=json.dumps(payload).encode(), timeout=request['end'] - request['start'] + 160)
        except subprocess.TimeoutExpired:
            terminate_owned_tree(process)
            raise NativeChatUnavailable('A captura do painel oficial excedeu o limite de tempo; não foi usada reconstrução.')
        if process.returncode:
            if b'spawn EPERM' in diagnostic:
                raise NativeChatUnavailable('O ambiente não permitiu iniciar o browser de captura; o chat original não foi verificado e o clip foi bloqueado.')
            if request['provider'] == 'local':
                raise NativeChatUnavailable(diagnostic.decode('utf-8', errors='replace')[:1500])
            raise NativeChatUnavailable('O painel oficial não pôde ser capturado. Replay, sessão ou acesso ao VOD indisponível; não foi usada reconstrução.')
        info = json.loads((folder / 'native-frames.json').read_text(encoding='utf-8'))
        items = info['frames']
        live = request['live']
        if live:
            base = items[0]['utc']
            positions = [item['utc'] - base for item in items]
            duration = info['endedUtc'] - base
        else:
            base = None
            positions = [item['time'] for item in items]
            duration = request['end'] - request['start']
        concat = []
        positions[0] = 0
        for index, item in enumerate(items):
            right = positions[index + 1] if index + 1 < len(items) else duration
            length = right - positions[index]
            if length <= 0:
                continue
            concat.extend([f"file '{item['file']}'", f'duration {length:.6f}'])
        concat.append(f"file '{items[-1]['file']}'")
        write_text_atomically(frames / 'frames.txt', '\n'.join(concat) + '\n')
        output = folder / 'native-chat.mp4'
        run_media_command([resolve_ffmpeg_executable(), '-v', 'error', '-nostdin', '-n', '-f', 'concat', '-safe', '1', '-i', 'frames.txt', '-t', str(duration), '-vf', 'scale=1080:-2,setsar=1,fps=10,format=yuv420p', '-c:v', 'libx264', '-preset', 'veryfast', '-crf', '18', '-threads', '2', '-an', '-movflags', '+faststart', str(output)], cwd=frames)
        duration = probe_video(output)['duration']
        recording = NativeChatRecording(request['provider'], request['source']['id'], 'recording' if live else 'source', 0 if live else request['start'], duration if live else request['end'], output, file_sha256(output), 'external_recording' if request['provider'] == 'local' else 'official_live' if live else 'official_replay', request['source']['url'], base, target.page_url)
        recording.write(destination)
        checked = frames.resolve()
        if checked.parent != folder.resolve():
            raise ValueError('Pasta temporária inesperada.')
        shutil.rmtree(checked)
    except Exception as error:
        write_json_atomically(error_path, {'status': 'unavailable', 'appearance': 'native', 'detail': str(error)[:600] if isinstance(error, (NativeChatUnavailable, ValueError)) else f'A captura original falhou ({type(error).__name__}); não foi usada reconstrução.'})

class NativeChatAcquisition:

    def __init__(self, source, provider, start, end, folder, live=False):
        self.destination = Path(folder) / 'native-chat.json'
        self.destination.parent.mkdir(parents=True, exist_ok=True)
        self.live = live
        self.request = {'source': source, 'provider': provider, 'start': start, 'end': end, 'live': live, 'destination': str(self.destination.resolve())}
        self.process = None

    def start(self):
        if self.destination.exists() or self.destination.with_suffix('.ready').exists():
            raise ValueError('O destino de captura original já existe; usa um novo trabalho.')
        self.process = subprocess.Popen([sys.executable, '-I', '-X', 'utf8', '-u', '-c', "import runpy,sys;sys.path.insert(0,sys.argv[1]);runpy.run_module('pipeline.native_chat_capture',run_name='__main__')", str(Path(__file__).resolve().parents[1])], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=134217728 if sys.platform == 'win32' else 0)
        self.process.stdin.write(json.dumps(self.request).encode())
        self.process.stdin.close()
        return self

    def _error(self):
        path = self.destination.with_suffix('.error.json')
        if path.exists():
            raise NativeChatUnavailable(json.loads(path.read_text(encoding='utf-8'))['detail'])

    def wait_until_ready(self):
        deadline = time.monotonic() + 80
        while time.monotonic() < deadline:
            self._error()
            if self.destination.with_suffix('.ready').exists():
                return
            if self.process.poll() is not None:
                break
            time.sleep(0.1)
        self.close()
        raise NativeChatUnavailable('O painel oficial de chat não ficou disponível; a captura foi bloqueada.')

    def finish(self, recording_started_at=None):
        try:
            if self.live:
                self.destination.with_suffix('.stop').touch()
            self.process.wait(timeout=60 if self.live else self.request['end'] - self.request['start'] + 160)
            self._error()
            if not self.destination.is_file():
                raise NativeChatUnavailable('A captura não produziu uma gravação original completa.')
            recording = NativeChatRecording.read(self.destination)
            if self.live:
                recording.rebase_recording(recording_started_at)
                recording.write(self.destination)
            return recording
        finally:
            self.close()

    def close(self):
        terminate_owned_tree(self.process)
if __name__ == '__main__':
    capture_request(json.load(sys.stdin))
