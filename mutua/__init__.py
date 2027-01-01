"""Capacity policy for one borrower and a choice of trusted lenders."""
from dataclasses import dataclass
from math import ceil, isfinite
from time import monotonic, sleep
from typing import Callable, Iterable, TypeVar

MiB = 1024**2


@dataclass(frozen=True)
class Model:
    layers: int
    weights_mib: int
    overhead_mib: int
    # Calibrate these two values for the model, engine and split direction.
    bytes_per_token: float
    round_trips_per_token: float = 0

    def __post_init__(self):
        if not all(type(n) is int and n > 0 for n in
                   (self.layers, self.weights_mib, self.overhead_mib)):
            raise ValueError("Positive integer sizes required")
        if not (isfinite(self.bytes_per_token) and self.bytes_per_token > 0
                and isfinite(self.round_trips_per_token) and self.round_trips_per_token >= 0):
            raise ValueError("Invalid link profile")

    def footprint(self, layers):
        if not 0 <= layers <= self.layers:
            raise ValueError("Invalid layer count")
        return self.overhead_mib + ceil(self.weights_mib * layers / self.layers)


@dataclass(frozen=True)
class Offer:
    name: str
    available_mib: int
    bytes_per_second: float
    rtt_ms: float
    idle: bool = True

    def __post_init__(self):
        if not self.name or type(self.available_mib) is not int or self.available_mib < 0:
            raise ValueError("Invalid lender")
        if not (0 < self.bytes_per_second < float("inf") and 0 <= self.rtt_ms < float("inf")):
            raise ValueError("Invalid transport measurements")


@dataclass(frozen=True)
class Placement:
    lender: str | None
    shares: int
    loan_mib: int
    transfer_seconds: float
    startup_seconds: float


class Unavailable(RuntimeError):
    """Wait for an eligible lender, or decline the request."""


class Withdrawn(RuntimeError):
    """An engine lost its worker before committing an answer."""


def choose(model: Model, local_mib: int, offers: Iterable[Offer], tokens: int,
           max_transfer_seconds: float, *, cold=True) -> Placement:
    """Minimise borrowed layers first, then estimated network time.

    The estimate covers one model load plus traffic for the supplied token count.
    It excludes compute. The caller must reserve headroom before offering memory.
    """
    if (type(local_mib) is not int or local_mib < 0 or type(tokens) is not int
            or tokens < 1 or not 0 <= max_transfer_seconds < float("inf")):
        raise ValueError("Invalid placement budget")
    if model.footprint(model.layers) <= local_mib:
        return Placement(None, 0, 0, 0, 0)
    if local_mib < model.footprint(1):
        raise Unavailable("Insufficient space for the local share")
    shares = model.layers - (local_mib - model.overhead_mib) * model.layers // model.weights_mib
    cost = model.footprint(shares)
    candidates = []
    for host in offers:
        if host.idle is not True or host.available_mib < cost:
            continue
        startup = (cost - model.overhead_mib) * MiB / host.bytes_per_second if cold else 0
        transfer = tokens * (model.bytes_per_token / host.bytes_per_second
                             + model.round_trips_per_token * host.rtt_ms / 1000)
        if startup + transfer <= max_transfer_seconds:
            candidates.append(Placement(host.name, shares, cost, transfer, startup))
    if not candidates:
        raise Unavailable("No idle lender meets the memory and network budgets")
    return min(candidates, key=lambda p: (p.startup_seconds + p.transfer_seconds, p.lender))


T = TypeVar("T")


def recover(place: Callable[[], Placement], attempt: Callable[[Placement], T], *,
            wait_seconds=30.0, retries=1, poll=0.5) -> T:
    """Retry only a pure, buffered inference. Never replay external actions.

    The waiting budget covers absence of a suitable placement, not generation.
    An adapter must enforce its own timeouts and discard incomplete responses.
    """
    if (not 0 <= wait_seconds < float("inf") or not 0 < poll < float("inf")
            or type(retries) is not int or retries < 0):
        raise ValueError("Invalid recovery budget")
    remaining = wait_seconds
    while True:
        start = monotonic()
        while True:
            try:
                plan = place()
                break
            except Unavailable:
                left = remaining - (monotonic() - start)
                if left <= 0:
                    raise
                sleep(min(poll, left))
        elapsed = monotonic() - start
        if remaining > 0 and elapsed >= remaining:
            raise Unavailable("Placement deadline exceeded")
        remaining = max(0, remaining - elapsed)
        try:
            return attempt(plan)
        except Withdrawn:
            if retries == 0:
                raise
            retries -= 1
