#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
export CARGO_TARGET_DIR="${1:?Pass an absolute build directory}/rust"
export RUSTFLAGS="--remap-path-prefix=$HOME=home --remap-path-prefix=$PWD=mutua --remap-path-prefix=$CARGO_TARGET_DIR=target"
cargo build --manifest-path runtime/Cargo.toml --locked --release
