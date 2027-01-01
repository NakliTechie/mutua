# Run one question across two Macs

Use two trusted Apple Silicon Macs with macOS 26 or later on a private network.
Each needs Python 3.11 or later, one full copy of the same single-file GGUF model
on local storage and enough spare memory for its share. You supply the weights.
Only use a model you have permission to copy. Allow incoming connections to the
lender on the chosen LAN port. Never expose the raw inference servers on the LAN.

## Install on both Macs

Extract the same archive on each Mac. Open a terminal inside the extracted
directory. Run the following in each terminal. If your interpreter has a versioned
name, set `export MUTUA_PYTHON="$(command -v python3.12)"` first.

```sh
export PATH="$PWD/bin:$PATH"
mutua plan example.json
```

Use a separate directory for the keys. The example assumes a new pair.
Set MODEL on each Mac to its own absolute file path. Set SHA256 on both Macs
to the trusted 64-character lowercase digest for that exact file. For a file
you created yourself, calculate the digest on the original with `shasum -a 256`.
Set LENDER on both Macs to the lender's numeric LAN address.

```sh
export MODEL="$HOME/Models/model.gguf"
export SHA256="replace-with-trusted-digest"
export LENDER=192.168.1.20
export PAIR="$HOME/.mutua-pair"
```

## Pair once from the borrower

Use a verified SSH destination for the second Mac. Set REMOTE to its account
and host. Transfer only the lender identity through the private connection.
The borrower keeps a copy of the lender identity. Protect both directories
as secrets. To replace a lost identity, retire both and create a new pair.

```sh
export REMOTE="user@$LENDER"
mutua-ring --data-dir "$PAIR" pair
ssh "$REMOTE" 'umask 077 && mkdir "$HOME/.mutua-pair"'
scp -rp "$PAIR/lender" "$REMOTE:.mutua-pair/"
```

## Prepare each SSD

Use a dedicated model file. On each Mac run `chmod a-w "$MODEL"`. The index
command verifies the complete file and records one model per identity. Repeat
after a change. Use the first command on the borrower and the second on the lender.

```sh
mutua-ring --data-dir "$PAIR/borrower" index --model "$MODEL" --sha256 "$SHA256"
mutua-ring --data-dir "$PAIR/lender" index --model "$MODEL" --sha256 "$SHA256"
```

## Offer the lender

Run this in the lender terminal. Stop typing on that Mac for 15 seconds.
A local operator can revoke the loan by creating the pause file. The memory
offer is an admission estimate in MiB, not an operating system allocation limit.

```sh
mutua lend --idle 15 --poll 0.25 --cooldown 5 --overlap-cooldown \
  --pause "$PAIR/pause" -- mutua-ring --data-dir "$PAIR/lender" worker \
  --listen "$LENDER:34827" --coordinator "$(cat "$PAIR/lender/peer.pin")" \
  --device MTL0 --memory-mb 32768 --rpc-server "$PWD/bin/ggml-rpc-server" \
  --weight-model "$MODEL"
```

## Ask on the borrower

The example models a 40-layer file of 28,175 MiB with 2,048 MiB overhead,
12,288 MiB available locally and 32,768 MiB offered remotely. Change example.json
for your model and network. Round the file size up to MiB. Choose conservative
budgets including context space. A smaller model may run entirely locally.
For a split, the local budget must fit at least one layer but less than the full model.

```sh
printf '%s\n' 'Scenario 1. Write a detailed numbered checklist of 25 steps to prepare an office project for delivery. Start immediately with item 1.' |
  mutua ask --config example.json --data "$PAIR/borrower" --model "$MODEL" \
  --address "$LENDER:34827" --interval 64 --limit 256
```

Watch stderr for the selected shares and saved positions. The answer appears
on stdout when complete. To try recovery, use a second terminal on the borrower
with REMOTE set. After the first save, run `ssh "$REMOTE" 'touch ~/.mutua-pair/pause'`.
When the lender reports release, wait ten seconds. Run
`ssh "$REMOTE" 'mv ~/.mutua-pair/pause ~/.mutua-pair/previous-pause'` with
an unused destination. Check for restored positions. Press Control-C in the
lender terminal to finish. A withdrawal before the first save starts over.

Use only trusted single-user hosts. Both machines process sensitive request
data. TLS authenticates the paired machines. The native backend uses local
loopback sockets internally. The private index trusts local file metadata.
See [checkpoint limits](CHECKPOINTS.md) before deploying.
