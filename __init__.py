"""Futures series, fill allocation, and instrument math."""

from __future__ import annotations

from importlib import import_module

from .fill_allocator import AllocatorState, Fill, FillAllocator, GroupKey
from .futures_roll import (
    Adjustment,
    Anchor,
    RollBreakWarning,
    RollRule,
    calculate_rolling_frame,
    get_roll_info,
    get_rolled_series,
    get_rolls,
    holding_periods_from_events,
    update_rolling_frame,
)
from .instrument import Instrument, Rounding

try:
    __version__ = import_module("._version", __name__).__version__
except ModuleNotFoundError:
    __version__ = "unknown"

__all__ = [
    "Adjustment",
    "AllocatorState",
    "Anchor",
    "Fill",
    "FillAllocator",
    "GroupKey",
    "Instrument",
    "RollBreakWarning",
    "RollRule",
    "Rounding",
    "calculate_rolling_frame",
    "get_roll_info",
    "get_rolled_series",
    "get_rolls",
    "holding_periods_from_events",
    "update_rolling_frame",
]
