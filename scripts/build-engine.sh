#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
out="${1:?Pass an absolute build directory}"
rev=46eb1742db6d2caec1bfa848c5702b1bdcc815e5
mkdir -p "$out"
mkdir "$out/source"
if [ -n "${LLAMA_REPO:-}" ]; then
    git -C "$LLAMA_REPO" archive "$rev" | tar -xf - -C "$out/source"
else
    git init -q "$out/checkout"
    git -C "$out/checkout" fetch --depth 1 https://github.com/ggml-org/llama.cpp.git "$rev"
    git -C "$out/checkout" archive "$rev" | tar -xf - -C "$out/source"
fi
patch -s -d "$out/source" -p1 <runtime/llama-gguf.patch
export CFLAGS="-ffile-prefix-map=$out=."
export CXXFLAGS="$CFLAGS"
cmake -S "$out/source" -B "$out/engine" -DCMAKE_BUILD_TYPE=Release \
    -DGGML_NATIVE=OFF -DGGML_METAL=ON -DGGML_METAL_EMBED_LIBRARY=ON \
    -DGGML_RPC=ON -DGGML_RPC_RDMA=OFF -DGGML_BLAS=ON -DBUILD_SHARED_LIBS=OFF \
    -DLLAMA_OPENSSL=OFF -DLLAMA_BUILD_UI=OFF -DLLAMA_BUILD_TESTS=OFF
cmake --build "$out/engine" --target llama-server ggml-rpc-server -j "${JOBS:-6}"
