#!/usr/bin/env python3
"""Install pinned, verified acoustic models and ONNX runtime into the user cache."""
import hashlib, os, shutil, subprocess, tempfile, zipfile
from pathlib import Path
CACHE = Path(os.environ.get('SPIKE_CACHE', Path.home()/'.cache/superwhisper-spike'))
BASE = 'https://models.superwhisper.com/supervocab/supervocab-v2-onnx/'
MODELS = {
 'wav2vec2-xlsr-espeak-distill.fp16.onnx':'fc52f5ad1099fd1ddbc75d648c8e9af4873764cd66f5937a284a13ad6a94f31b',
 'vocab.json':'3265d692b6f569cd4736eb2db649a29f32152fdf4c74e5b1931accc143c95f8b',
 'g2p-encoder.int8.onnx':'41d9f14f5701a72c8dd75f0a061a81c7bab79e27f653f8640770e84312b5493e',
 'g2p-decoder.int8.onnx':'9e8554b371f08d676aca2bfddb49023ffb2b77c3d12eb228ce682a2eb46f3af1',
 'phoneme_cost.u8':'4b877906574976b7859a603d3d166dfb143cac8fb04de94d872f416c07107e19',
}
def fetch(url, path, digest=None):
 path.parent.mkdir(parents=True,exist_ok=True)
 if path.exists() and (digest is None or hashlib.file_digest(path.open('rb'),'sha256').hexdigest()==digest): return
 print('Downloading',path.name,flush=True)
 tmp=path.with_suffix(path.suffix+'.part')
 subprocess.run(['curl','--fail','--location','--silent','--show-error','--retry','3','--output',str(tmp),url],check=True)
 if digest and hashlib.file_digest(tmp.open('rb'),'sha256').hexdigest()!=digest:
  tmp.unlink();raise RuntimeError('Checksum mismatch: '+path.name)
 tmp.replace(path)
for name,digest in MODELS.items():fetch(BASE+name,CACHE/'models/supervocab'/name,digest)
fetch('https://models.superwhisper.com/supervocab/common-words/en.txt',CACHE/'models/supervocab/common-en.txt','8e740b9c5e5c05b9cac19219e05e181cc4115c477f63bff9e26b878ed162282f')

# Microsoft's CUDA 13 feed also carries the stable 1.24.2 wheel.
ort_lib = CACHE/'toolchain/onnxruntime-linux-x64-gpu_cuda13-1.24.2/lib'
ort_versioned = 'libonnxruntime.so.1.24.2'
ort_libraries = (
    ort_versioned,
    'libonnxruntime_providers_shared.so',
    'libonnxruntime_providers_cuda.so',
    'libonnxruntime_providers_tensorrt.so',
)
if not all((ort_lib/name).is_file() for name in ('libonnxruntime.so', *ort_libraries)):
    wheel_name = 'onnxruntime_gpu-1.24.2-cp312-cp312-manylinux_2_27_x86_64.manylinux_2_28_x86_64.whl'
    archive = CACHE/'downloads'/wheel_name
    fetch(
        'https://aiinfra.pkgs.visualstudio.com/PublicPackages/_packaging/ort-cuda-13-nightly/'
        f'pypi/download/onnxruntime-gpu/1.24.2/{wheel_name}',
        archive,
        '2ead8737807c340661fc15793fb2484f616533a97b3a7913f832c0b97a0565e3',
    )
    ort_lib.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=ort_lib) as temporary, zipfile.ZipFile(archive) as package:
        staged = Path(temporary)
        for name in ort_libraries:
            with package.open(f'onnxruntime/capi/{name}') as source, (staged/name).open('wb') as destination:
                shutil.copyfileobj(source, destination)
        for name in ort_libraries:
            (staged/name).replace(ort_lib/name)
        for name in ('libonnxruntime.so.1', 'libonnxruntime.so'):
            (staged/name).symlink_to(ort_versioned)
            (staged/name).replace(ort_lib/name)

wheel=CACHE/'downloads/nvidia_cudnn_cu13-9.25.1.1.whl'
fetch('https://files.pythonhosted.org/packages/f9/df/15839f2ac0074db8a3b77dccfa91fad2e90c480ad5143c25a7733c50870e/nvidia_cudnn_cu13-9.25.1.1-py3-none-manylinux_2_27_x86_64.whl',wheel,'195199e8c7f8bca0c366ea675dd2441a406646cf95a98bcda66c999d57dd1f26')
with zipfile.ZipFile(wheel) as f:f.extractall(CACHE/'toolchain/cudnn')
print('Acoustic bundle ready:',CACHE/'models/supervocab')

# English automatic-correction dictionary (no personal learned-word list).
for name,digest in [('en_US.aff','e746c882dd6f303c2c46e7452804b9201115a6942cfeb15f18f8edf774d2e24e'),('en_US.dic','f0b1a234bd178bdd01875b2a392a9647f888b8fe879f79c52aae62c2759b3647')]:
 fetch('https://raw.githubusercontent.com/LibreOffice/dictionaries/32b006a2c22a4ac7e8ed3f03346f7b3d85a970a4/en/'+name,CACHE/'dictionaries'/name,digest)
