#!/bin/sh
# Build PJSUA2 locally, without installing SIP binaries system-wide.
set -eu
cd "$(dirname "$0")/.."
if [ ! -x .venv/bin/python ]; then
    python3.13 -m venv .venv
fi
export PATH="$PWD/.venv/bin:$PATH"
python3 -m pip install --only-binary=:all: -r requirements-voice.txt swig==4.5.1 setuptools==84.2.1 wheel==0.48.0
openssl_dir=$(brew --prefix openssl@3)
mkdir -p .venv/build
cd .venv/build
curl --fail --location --show-error --silent https://github.com/pjsip/pjproject/archive/refs/tags/2.18.tar.gz -o pj.tar.gz
echo '3b5e875d6023e608b3230901cc50b08582d8483a647d0c11578ac29f39101634  pj.tar.gz' | shasum -a 256 -c -
tar -xzf pj.tar.gz
cd pjproject-2.18
./configure --disable-video --disable-sound --disable-ffmpeg --disable-sdl --disable-libyuv --with-ssl="$openssl_dir"
make dep
make -j4 lib
make -C pjsip-apps/src/swig/python wheel
python3 -m pip install --no-index pjsip-apps/src/swig/python/dist/*.whl
