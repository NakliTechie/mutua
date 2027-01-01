import argparse
import json
import signal
from dataclasses import asdict
from time import monotonic, sleep
from . import Model, Offer, choose, Unavailable
from .lender import serve


class Shutdown:
    """Signal callbacks must not acquire the main thread's own locks."""
    requested = False

    def request(self, *_):
        self.requested = True

    def is_set(self):
        return self.requested

    def wait(self, seconds):
        deadline = monotonic() + seconds
        while not self.requested and (remaining := deadline - monotonic()) > 0:
            sleep(min(.1, remaining))
        return self.requested


def main():
    parser = argparse.ArgumentParser(prog="mutua")
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("plan").add_argument("file", type=argparse.FileType())
    lend = commands.add_parser("lend")
    lend.add_argument("--idle", type=float, default=60)
    lend.add_argument("--cooldown", type=float, default=15)
    lend.add_argument("--poll", type=float, default=1)
    lend.add_argument("--pause")
    lend.add_argument("--cooldown-during-pause", action="store_true",
                      help="Count healthy idle time during a manual pause toward cooldown")
    lend.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    if args.action == "plan":
        try:
            data = json.load(args.file)
            if not isinstance(data, dict):
                raise ValueError('Expected a JSON object')
            result = choose(Model(**data.pop("model")), offers=[Offer(**o) for o in data.pop("offers")], **data)
        except (Unavailable, TypeError, ValueError, KeyError) as e:
            parser.error(str(e))
        print(json.dumps(asdict(result)))
        return
    stop = Shutdown()
    for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(sig, stop.request)
    command = args.command[1:] if args.command[:1] == ["--"] else args.command
    if not command:
        parser.error("Specify a worker after --")
    if args.cooldown_during_pause and not args.pause:
        parser.error("--cooldown-during-pause requires --pause")
    serve(command, stop, idle=args.idle, cooldown=args.cooldown, poll=args.poll,
          pause=args.pause, cooldown_during_pause=args.cooldown_during_pause,
          notify=lambda line: print(line, flush=True))


if __name__ == "__main__":
    main()
