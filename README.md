<h1 align="center">Mutua</h1>

**Run a model across two Macs and let the second Mac reclaim its memory.**
Apple Silicon, macOS 26 or later and Python 3.11 or later. No account or telemetry.

## Install

| Platform | Installation |
|---|---|
| Apple Silicon | Extract the macOS arm64 bundle and open a terminal in its directory. |
| Python library | From this source checkout, run `python3 -m pip install .`. |

Try the planner without a model or a second computer.

```sh
bin/mutua plan example.json
```

From a source checkout, use `python3 -m mutua plan example.json`.
The example assigns 26 of 40 shares to the lender. Shares are proportions.
The inference engine rounds them to whole layers.

Follow [the two-Mac guide](TWO-MACS.md) for pairing, model verification,
lending, inference and recovery. The bundle includes the native programs.
For a source build see [Build](BUILD.md). The Python package alone runs
the planner and supervisor and needs the native programs for inference.

## Why

You can run a model larger than the memory budget on your laptop.
Keep one complete read-only model file on each Mac. Verify it once on each SSD.
When a lender is idle, load its assigned weights there. Your laptop keeps the
request and saves checkpoints. A lender can leave when its owner returns.

## Results

I interrupted one 256-token answer at token 192 on a 24 GB laptop and a 256 GB
desktop over gigabit Ethernet. I used a 29.54 GB Qwen3-14B file expanded from
4-bit weights to BF16 to test capacity. The original fits on the laptop.

```text
Seconds from unpause to restored conversation state
Normal A     █████████████████████  5.18
Normal B     ██████████████████     4.39
Diagnostic   ████████████████████   4.91
```

The two normal runs returned the complete answer after 9.20 and 8.30 seconds.
I saw the next token after 5.00 seconds in a separate streaming diagnostic.
All three answers matched the uninterrupted control. The clock starts after
a ten-second hold. I measured the earlier paired prototype with warm file
caches. The alpha buffers the answer and uses a new standalone coordinator.
I also ran the standalone archive on two Macs. The interrupted answer matched
the control after restoring 232 positions and decoding 64 remaining tokens.
See [the standalone log](results/standalone.txt),
[recorded events](results/recovery.csv) and [how to repeat the check](TWO-MACS.md).

## Commands

| Command | What it does |
|---|---|
| `mutua plan example.json` | Estimate whether a local or split run fits. |
| `mutua-ring --data-dir DIR pair` | Create private credentials for two Macs. |
| `mutua-ring --data-dir DIR index --help` | Verify a model against a trusted digest. |
| `mutua lend --help` | Supervise a foreground worker with owner priority. |
| `mutua ask --help` | Read one text question from standard input and return the answer. |

## Limits

Use a trusted network and dedicated single-user machines. You supply the model,
connection details and memory budgets. The alpha has one active text request,
one lender and an 8,192-token context. Checkpoints live only for that request.
The lender may withdraw at any time. Recovery requires an eligible placement
before the wait budget expires. Never replay external actions.

The [checkpoint API](CHECKPOINTS.md) restores saved state. The lower-level
`recover` API retries buffered inference from the beginning.

## Verify it yourself

```sh
python3 -m unittest discover -s tests
cargo test --manifest-path runtime/Cargo.toml --locked
```

## Licence

[Apache-2.0](LICENSE). The [llama.cpp patch](runtime/llama-gguf.patch)
uses the [upstream MIT licence](runtime/llama-gguf.LICENSE).
