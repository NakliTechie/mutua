# Resuming a text request

Use a dedicated single-slot Ring node and an enrolled worker. The same model,
tokenizer and server build must remain in place for the call. Restrict access
to trusted clients. The llama.cpp slot endpoints can read and write snapshots.

Follow [the two-Mac guide](TWO-MACS.md) to verify the complete model on
each Mac and start the lender with `--weight-model`. Use `mutua ask` to
run the checkpoint loop. The bundled client does this automatically.

For an application, see mutua/standalone.py for the coordinator command,
TLS context and placement function. The call has this shape.

```python
from mutua.checkpoint import resume

with Ring(cmd, index["sha256"], model.layers, {offer.name: peer},
          args.port, tls, checkpoints=True, standalone=True) as ring:
    answer = resume(ring, place, [{"role": "user", "content": question}],
                    limit=256, interval=64, wait_seconds=90)
```

With that interval, every 64 generated tokens the laptop saves the attention state in a private
temporary directory. It holds the exact token IDs in memory. After withdrawal
it restores the last completed snapshot, supplies the unprocessed last token,
and regenerates any unfinished interval. Before the first snapshot it starts
over. A failed restore raises an error. The default permits one retry.

Snapshots contain prompt and answer data. The adapter removes them when the
call ends normally or raises. An abrupt process kill can leave temporary files.
Keep the caller alive. A laptop restart loses the in-memory request state.

Use plain text and greedy decoding only. Tool calls, sampled decoding and
parallel requests on the same node are unsupported. Check the model's context
and disk capacity before using long prompts. The reported cached and prefill
counts indicate whether the backend reused the state.

## Returning after a manual pause

By default the lender resets its cooldown on each paused poll. To count
healthy idle time while the owner holds a pause, start the lender with
`mutua lend --pause ./pause --cooldown 15 --overlap-cooldown -- my-worker`.
The lender stops the worker before sampling during a pause. It never starts
one while it observes the pause file. Owner activity, memory pressure or a
failed sample resets the interval. Once the pause ends, the worker can start
on the next healthy poll if the full cooldown has elapsed. Otherwise it waits
for the remaining time. The borrower still checks availability separately.
