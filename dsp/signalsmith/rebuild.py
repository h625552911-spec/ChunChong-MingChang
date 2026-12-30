"""Offline reproduction. Build a candidate outside the installed package."""
import argparse
import hashlib
import os
from pathlib import Path
import subprocess
import tempfile


HERE = Path(__file__).resolve().parent
DIST = 'llvm-mingw-20261215-ucrt-x86_64'
ARCHIVE = '3a8a99a53ba23f48e8f9c41214e3170a97aeb1b0b7d9dd2eb4e2c514669a2797'
CLANG = '40c541726fcbe8ebb78f54f13c0a5303b82ce20d0b192ab18a6034444ef852ed'
SOURCES = {
    'time.cpp': 'ac4e0c3ac0e2ca522fa8737332f2902e9665d2921558168a63e0a1b334ca7493',
    'include/signalsmith-stretch.h': '1188667959ac19dd40c0a6abbce694e44705615ec4f0e8db8af0f1cfb4c5dea7',
    'include/signalsmith-linear/fft.h': 'fb55f69ac14cdbac66b9c76053069ff63bc36d18af20d8c028b9acc0aad6516a',
    'include/signalsmith-linear/stft.h': '7422ff5ddc2a017dc0587dcce99ce5ba30a2414bc2996081f6b00d56905d9b8c',
}
EXPECTED = '76d11630c560c4c56970041fbd1d0bbfc88901465525e29566fd5a1f6c60209f'


def verify(path, digest):
    with path.open('rb') as f:
        actual = hashlib.file_digest(f,'sha256').hexdigest()
    if actual != digest:
        raise ValueError(f'{path} SHA-256 mismatch ({actual})')


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('archive', type=Path)
    ap.add_argument('stage', type=Path)
    args = ap.parse_args()
    archive = args.archive.resolve(strict=True)
    stage = args.stage.resolve()
    if stage.is_relative_to(HERE):
        raise ValueError('Use a separate staging folder')
    verify(archive, ARCHIVE)
    for file,digest in SOURCES.items():
        verify(HERE/file,digest)
    stage.mkdir(exist_ok=True,parents=True)
    candidate = Path(tempfile.mkdtemp(dir=stage,prefix='rebuild-'))/'time.dll'
    with tempfile.TemporaryDirectory(dir=stage,prefix='compiler-') as td:
        temp = Path(td)
        subprocess.run(['tar.exe','-xf',archive,'-C',temp,*(DIST+'/'+name for name in
                        ('LICENSE.TXT','bin','include','lib','x86_64-w64-mingw32'))],check=True)
        compiler = temp/DIST/'bin'/'clang++.exe'
        verify(compiler, CLANG)
        subprocess.run([compiler,'-std=c++17','-O3','-ffp-contract=off','-DNDEBUG','-shared',
                        '-static','-march=x86-64-v3','-Iinclude','time.cpp',
                        '-Wl,--no-insert-timestamp','-Wl,--threads=2','-o',candidate],
                       check=True,cwd=HERE,env={**os.environ,'TMP':td,'TEMP':td})
    verify(candidate, EXPECTED)
    print(candidate, EXPECTED)


if __name__ == '__main__':
    main()
