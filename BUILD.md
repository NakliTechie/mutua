# Build the Apple Silicon bundle

Use a Mac with macOS 26 or later, the Apple developer tools, CMake, Git,
Rust with Cargo, and Python 3.11 or later. Start in the source checkout.
Choose a new absolute path for OUT on a volume with at least 3 GB free.
The build downloads public llama.cpp source and Rust dependencies.

```sh
export OUT="$HOME/mutua-build"
scripts/build-engine.sh "$OUT"
scripts/build-runtime.sh "$OUT"
scripts/stage.sh "$OUT"
python3 scripts/package.py "$OUT" dist/mutua-local.zip
unzip dist/mutua-local.zip -d "$OUT/install"
cd "$OUT/install/mutua"
bin/mutua plan example.json
```

The engine build uses ggml-org/llama.cpp at
`46eb1742db6d2caec1bfa848c5702b1bdcc815e5` with the local MIT-licensed
patch. Set LLAMA_REPO to an existing Git checkout containing that commit to
build without another fetch. Build the coordinator and worker together.
The binary distribution contains the dependency notices in THIRD-PARTY.txt.

The default build is for local testing. Set SIGN_ID to a Developer ID
Application identity before staging for distribution. Verify signatures
and obtain Apple notarisation for the final archive before distribution.
The archive includes no Python interpreter, model files or private keys.
