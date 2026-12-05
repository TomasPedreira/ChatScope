"""Pinned local ONNX assets. Inference never implicitly downloads models."""
from functools import lru_cache
from hashlib import sha256
from pathlib import Path
import json
import os
import sys
import urllib.request

ASSETS = {
    'yamnet':{'repo':'mydubber-org/yamnet-onnx','revision':'fc1697c7001385c7aead5a7411cf0474a4812a5d', 'license':'Apache-2.0', 'files':{
        'yamnet.onnx':('844ee869ca5426d12c6aa1876280c40099487bda74827da1ccbeeaffbe7143dd',16093406),
        'yamnet_class_map.csv':('cdf24d193e196d9e95912a2667051ae203e92a2ba09449218ccb40ef787c6df2',14096)}},
    'multilingual-context':{'repo':'Xenova/paraphrase-multilingual-MiniLM-L12-v2','revision':'2c4055b12046f11709e9df2c122e59ffbdc2f900','license':'Apache-2.0','files':{
        'onnx/model_quantized.onnx':('66fc00f5f29afcaff34092e1bdd20008ca3918265a82fb9695a551e510cc4ebc',118308126),
        'tokenizer.json':('b60b6b43406a48bf3638526314f3d232d97058bc93472ff2de930d43686fa441',17082913)}}}


def digest_file(path):
    digest=sha256()
    with Path(path).open('rb') as stream:
        for chunk in iter(lambda:stream.read(1024*1024),b''):digest.update(chunk)
    return digest.hexdigest()


class ModelAssetStore:
    def __init__(self,root=None):
        self.root=Path(root) if root is not None else Path(sys.prefix)/'chatscope-models'

    def folder(self,name):return self.root/name/ASSETS[name]['revision']

    def require(self,name):
        folder=self.folder(name)
        for file,(digest,size) in ASSETS[name]['files'].items():
            path=folder/file
            if not path.is_file() or path.stat().st_size!=size or digest_file(path)!=digest:
                raise ValueError(f'Falta o modelo local verificado {name}. Executa Setup-Media.ps1 -AnalysisModels.')
        return folder

    def install(self,name):
        folder=self.folder(name);folder.mkdir(parents=True,exist_ok=True)
        spec=ASSETS[name]
        for file,(digest,size) in spec['files'].items():
            path=folder/file
            if path.is_file() and path.stat().st_size==size and digest_file(path)==digest:continue
            path.parent.mkdir(parents=True,exist_ok=True)
            temporary=path.with_suffix(path.suffix+'.download')
            url=f"https://huggingface.co/{spec['repo']}/resolve/{spec['revision']}/{file}"
            total=0
            with urllib.request.urlopen(url,timeout=60) as response,temporary.open('wb') as stream:
                while chunk:=response.read(1024*1024):
                    total+=len(chunk)
                    if total>size:raise ValueError('O modelo excede o tamanho publicado.')
                    stream.write(chunk)
            if total!=size or digest_file(temporary)!=digest:raise ValueError('Checksum do modelo inválido.')
            os.replace(temporary,path)
        return self.require(name)


@lru_cache(maxsize=3)
def onnx_session(name):
    import onnxruntime as ort
    folder=ModelAssetStore().require(name)
    filename='yamnet.onnx' if name=='yamnet' else 'onnx/model_quantized.onnx'
    options=ort.SessionOptions();options.intra_op_num_threads=4;options.inter_op_num_threads=1
    options.log_severity_level=3
    return ort.InferenceSession(str(folder/filename),sess_options=options,providers=['CPUExecutionProvider'])


if __name__=='__main__':
    store=ModelAssetStore()
    for name in ASSETS:
        path=store.install(name) if '--install' in sys.argv else store.require(name)
        print(json.dumps({'model':name,'path':str(path),'revision':ASSETS[name]['revision']}),flush=True)
