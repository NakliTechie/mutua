import argparse
import json
import signal
from dataclasses import asdict
from time import monotonic, sleep
from . import Model, Offer, choose, Unavailable
from .lender import serve
from . import standalone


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
    standalone.options(commands.add_parser("ask"))
    lend = commands.add_parser("lend")
    lend.add_argument("--idle", type=float, default=60)
    lend.add_argument("--cooldown", type=float, default=15)
    lend.add_argument("--poll", type=float, default=1)
    lend.add_argument("--pause")
    lend.add_argument("--overlap-cooldown", action="store_true",
                      help="Count healthy idle time during a manual pause toward cooldown")
    lend.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    if args.action == "ask":
        try:
            standalone.ask(args)
        except (RuntimeError, OSError, ValueError, TypeError, KeyError) as e:
            parser.error(str(e))
        return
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
    if args.overlap_cooldown and not args.pause:
        parser.error("--overlap-cooldown requires --pause")
    serve(command, stop, idle=args.idle, cooldown=args.cooldown, poll=args.poll,
          pause=args.pause, cooldown_during_pause=args.overlap_cooldown,
          notify=lambda line: print(line, flush=True))


if __name__ == "__main__":
    main()
