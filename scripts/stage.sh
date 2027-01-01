#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
out="${1:?Pass the absolute build directory}"
mkdir -p "$out/bin"
cp "$out/rust/release/mutua-ring" "$out/engine/bin/llama-server" "$out/engine/bin/ggml-rpc-server" "$out/bin/"
if [ -n "${SIGN_ID:-}" ]; then
    for name in mutua-ring ggml-rpc-server llama-server; do
        codesign --force --sign "$SIGN_ID" --timestamp --options runtime "$out/bin/$name"
        codesign --verify --strict "$out/bin/$name"
    done
fi
