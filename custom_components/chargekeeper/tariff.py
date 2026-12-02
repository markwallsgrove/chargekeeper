"""What electricity costs and when. A tariff gives price slots, which price a charge block and find the cheapest."""

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta, tzinfo
from enum import StrEnum
from itertools import pairwise
from typing import Any


class Preset(StrEnum):
    """Where the tariff's prices come from."""

    OCTOPUS_GO = "octopus_go"
    INTELLIGENT_OCTOPUS_GO = "intelligent_octopus_go"
    FLAT = "flat"
    CUSTOM = "custom"
    PRICE_ENTITIES = "price_entities"


# The cheap hours each preset guarantees, in local time. The Owner gives the prices: they differ by region.
PRESET_HOURS: Mapping[Preset, tuple[time, time]] = {
    Preset.OCTOPUS_GO: (time(0, 30), time(5, 30)),
    Preset.INTELLIGENT_OCTOPUS_GO: (time(23, 30), time(5, 30)),
}

# The Octopus Energy integration's rate events list their rates in this attribute.
RATES_ATTRIBUTE = "rates"


class TariffError(ValueError):
    """The tariff cannot be set up as given."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Window:
    """A daily period at its own price, in local time. It runs past midnight when it ends before it starts."""

    start: time
    end: time
    price: float

    def to_json(self) -> dict[str, Any]:
        """The window as stored."""
        return {"start": self.start.strftime("%H:%M"), "end": self.end.strftime("%H:%M"), "price": self.price}

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> Window:
        """A stored window."""
        return cls(start=time.fromisoformat(data["start"]), end=time.fromisoformat(data["end"]), price=data["price"])


@dataclass(frozen=True, slots=True, kw_only=True)
class Tariff:
    """The Owner's tariff: a daily schedule, or the price entities Home Assistant already has."""

    preset: Preset
    # Price per kWh outside every window. With price entities, the price of times they do not cover.
    price: float
    windows: tuple[Window, ...] = ()
    price_entities: tuple[str, ...] = ()
    # What a kWh of solar would earn if exported: what charging from it gives up.
    export_price: float = 0.0

    def to_json(self) -> dict[str, Any]:
        """The tariff as stored."""
        return {
            "preset": self.preset.value,
            "price": self.price,
            "windows": [window.to_json() for window in self.windows],
            "price_entities": list(self.price_entities),
            "export_price": self.export_price,
        }

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> Tariff:
        """A stored tariff."""
        return cls(
            preset=Preset(data["preset"]),
            price=data["price"],
            windows=tuple(Window.from_json(window) for window in data["windows"]),
            price_entities=tuple(data["price_entities"]),
            export_price=data["export_price"],
        )


def tariff(
    preset: Preset,
    *,
    price: float,
    off_peak_price: float | None = None,
    windows: Sequence[Window] = (),
    price_entities: Sequence[str] = (),
    export_price: float = 0.0,
) -> Tariff:
    """A tariff from a preset and the Owner's prices."""
    if price < 0 or export_price < 0:
        raise TariffError("Prices cannot be negative.")
    match preset:
        case Preset.OCTOPUS_GO | Preset.INTELLIGENT_OCTOPUS_GO:
            if off_peak_price is None:
                raise TariffError(f"{preset.value} needs the off-peak price.")
            start, end = PRESET_HOURS[preset]
            windows = (Window(start=start, end=end, price=off_peak_price),)
        case Preset.CUSTOM:
            if not windows:
                raise TariffError("A custom tariff needs at least one window.")
        case _:
            # Flat, or the price entities: neither has windows.
            if preset is Preset.PRICE_ENTITIES and not price_entities:
                raise TariffError("Name at least one price entity.")
            windows = ()
    if any(window.start == window.end for window in windows):
        raise TariffError("A window must start and end at different times.")
    return Tariff(
        preset=preset,
        price=price,
        windows=tuple(windows),
        price_entities=tuple(price_entities) if preset is Preset.PRICE_ENTITIES else (),
        export_price=export_price,
    )


@dataclass(frozen=True, slots=True, kw_only=True)
class Slot:
    """A period at one price per kWh."""

    start: datetime
    end: datetime
    price: float


def scheduled_slots(tariff: Tariff, start: datetime, end: datetime, tz: tzinfo) -> list[Slot]:
    """The tariff's slots from start to end, with no gaps. A later window wins where windows overlap."""
    local_start = start.astimezone(tz).date()
    days = (end.astimezone(tz).date() - local_start).days
    periods = [
        (window_start, window_end, window.price)
        for offset in range(-1, days + 1)
        for window in tariff.windows
        for window_start, window_end in [_on(local_start + timedelta(days=offset), window, tz)]
    ]
    return _fill(periods, start, end, tariff.price)


def _on(day: date, window: Window, tz: tzinfo) -> tuple[datetime, datetime]:
    begins = datetime.combine(day, window.start, tz)
    ends_on = day if window.end > window.start else day + timedelta(days=1)
    return begins, datetime.combine(ends_on, window.end, tz)


def forecast_slots(rates: Iterable[Mapping[str, Any]], start: datetime, end: datetime, price: float) -> list[Slot]:
    """Slots from forecast rates, each with start, end and value_inc_vat. Times they leave out cost price."""
    periods = []
    for rate in rates:
        try:
            periods.append((_moment(rate["start"]), _moment(rate["end"]), float(rate["value_inc_vat"])))
        except KeyError, TypeError, ValueError:
            continue
    return _fill(periods, start, end, price)


def _moment(value: Any) -> datetime:
    moment = value if isinstance(value, datetime) else datetime.fromisoformat(value)
    if moment.tzinfo is None:
        raise ValueError("A rate needs a time zone.")
    return moment


def _fill(
    periods: Iterable[tuple[datetime, datetime, float]], start: datetime, end: datetime, price: float
) -> list[Slot]:
    """Slots from start to end in UTC: each period clipped, later periods over earlier ones, the gaps at price.

    In UTC because Python subtracts two times in the same zone by the clock, and a day the clocks change is
    an hour longer or shorter than the clock says.
    """
    start, end = start.astimezone(UTC), end.astimezone(UTC)
    edges = {start, end}
    clipped = []
    for period_start, period_end, period_price in periods:
        begins, ends = max(period_start.astimezone(UTC), start), min(period_end.astimezone(UTC), end)
        if begins < ends:
            clipped.append((begins, ends, period_price))
            edges |= {begins, ends}
    ordered = sorted(edges)
    slots: list[Slot] = []
    for begins, ends in pairwise(ordered):
        cost = price
        for period_start, period_end, period_price in clipped:
            if period_start <= begins and ends <= period_end:
                cost = period_price
        if slots and slots[-1].price == cost:
            slots[-1] = Slot(start=slots[-1].start, end=ends, price=cost)
        else:
            slots.append(Slot(start=begins, end=ends, price=cost))
    return slots


def block_cost(
    slots: Sequence[Slot],
    start: datetime,
    end: datetime,
    power_kw: float,
    *,
    solar_kw: float = 0.0,
    export_price: float = 0.0,
) -> float:
    """What charging at power_kw from start to end costs. Solar the car takes costs the export it gives up."""
    start, end = start.astimezone(UTC), end.astimezone(UTC)
    if start < slots[0].start or end > slots[-1].end:
        raise TariffError("The block runs outside the prices Chargekeeper knows.")
    from_solar = min(solar_kw, power_kw)
    from_grid = power_kw - from_solar
    cost = 0.0
    for slot in slots:
        hours = (min(end, slot.end) - max(start, slot.start)).total_seconds() / 3600
        if hours > 0:
            cost += hours * (from_grid * slot.price + from_solar * export_price)
    return cost


@dataclass(frozen=True, slots=True, kw_only=True)
class Block:
    """A contiguous charge and what it costs."""

    start: datetime
    end: datetime
    cost: float


def cheapest_block(
    slots: Sequence[Slot], earliest: datetime, latest: datetime, duration: timedelta, power_kw: float
) -> Block | None:
    """The cheapest block of this length between earliest and latest. Of equal costs, the latest: charge late.

    None when the block does not fit. The cost changes only where the block's start or end crosses a slot
    edge, so those starts are the only ones to try.
    """
    first = max(earliest.astimezone(UTC), slots[0].start)
    last = min(latest.astimezone(UTC), slots[-1].end) - duration
    if last < first:
        return None
    edges = {slot.start for slot in slots} | {slots[-1].end}
    starts = {first, last} | {at for edge in edges for at in (edge, edge - duration) if first <= at <= last}
    best: Block | None = None
    for start in sorted(starts):
        cost = block_cost(slots, start, start + duration, power_kw)
        # Rounding keeps float noise from deciding between blocks of the same cost.
        if best is None or round(cost, 9) <= round(best.cost, 9):
            best = Block(start=start, end=start + duration, cost=cost)
    return best
