<h1 align="center">Mutua</h1>

**Run a model on your Mac using spare memory on a trusted second Mac.**
Python 3.11 or later. No account or telemetry. The inference engine runs separately.

## Install

| Platform | Command |
|---|---|
| macOS | `python3 -m pip install .` |

From this checkout, try a placement without installing or loading a model.

```sh
python3 -m mutua plan example.json
```

## Results

I ran a 29.54 GB Qwen3-14B model from a 24 GiB laptop over gigabit Ethernet.
I expanded 4-bit weights to BF16 to test capacity. The original fits on the laptop.
I withdrew the worker after four chunks and offered it again after ten seconds.
The chart shows seconds until the laptop returned the replayed answer.

```text
Studio share       Reload time            Total wait
26 of 40           ███████████████  226 s      263 s
39 of 40           ████████████████████ 298 s  330 s
26 of 40, repeat   ████████████████ 240 s      304 s
```

The worker was gone within one second in each check. Each replay matched three
uninterrupted answers to the same single question at a 256-token limit.
The split uses relative weights. The trials test recovery, not model quality or speed.

## Why

If your model fits, you can keep the whole request on your own machine.
When it exceeds your budget, Mutua estimates the smallest share to borrow,
checks memory and link costs and chooses one eligible lender.
You supply trusted workers, model measurements and a budget.

## Lend a worker

Start an enrolled, authenticated worker through Mutua on the lending Mac.
Replace the example worker command with your own foreground command and arguments.

```sh
mutua lend --idle 60 --cooldown 15 --pause ./pause -- my-worker
```

The worker starts when macOS reports enough idle time and normal memory pressure.
Input, memory pressure, an unreadable sensor or a pause file closes its process group.
Create the pause file to reclaim the loan. Remove it to allow another loan.
Only run a dedicated foreground worker whose children stay in its process group.

## Run a request

Use `choose` with a fresh list of eligible offers. Report budgets in MiB,
link throughput in bytes per second and round-trip delay in milliseconds.
Set the traffic estimate using measurements for the model and split direction.
The estimate includes a cold weight transfer unless you pass `cold=False`.
Layer shares are approximate. Set aside space for the cache and temporary buffers.

Use `recover` for pure inference. The attempt must raise `Withdrawn` when it loses
the worker. Mutua chooses again, waiting up to the configured placement budget,
and replays the request from the start. Never retry tool actions or external writes.

The optional `mutua.ring.Ring` adapter controls a dedicated Emergic node
with an enrolled, pinned worker. Use a separate port, client certificate and
verifying TLS context. The peer must have permission to handle the request.
The caller supplies the coordinator command without the ring flag.
See [the example](borrow.py). Use one caller at a time per coordinator.
Mutua buffers text until the server finishes. It cannot migrate a partial decoder state.

## Commands

```sh
mutua plan example.json     # Print a placement without running inference
mutua lend --help           # Configure owner withdrawal and worker supervision
python3 borrow.py --help    # Ask through an enrolled coordinator
```

## Verify it yourself

```sh
python3 -m unittest discover -s tests
```

The tests cover admission, network limits, worker shutdown, stream interruption and retry.
The planner and tests require no model. A real loan needs two trusted machines,
the Ring binaries and matching builds of llama.cpp with Metal and RPC enabled.

## Licence

[Apache-2.0](LICENSE)
