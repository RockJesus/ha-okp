"""Return-to-dock write chain, captured from the v3.4.0 app over the CoolKit
realtime socket on K5 Ultra.

The recharge button publishes an ``update`` frame carrying the state-machine
dp ``mode`` = 2; the device then reports ``wstate:4, mode:2, sweep:1``
(returning). The old switchCharge / switch_charge / charge boolean candidates
were never honoured by this firmware, and the HTTP status route is refused by
the gateway, so the only dock write the integration sends is ``mode: 2``.
"""
from __future__ import annotations

from custom_components.okp_cloud.const import (
    RECHARGE_WRITE_CANDIDATES,
    supports_return_home,
)


def test_candidate_is_mode_two() -> None:
    assert RECHARGE_WRITE_CANDIDATES == ({"mode": 2},)


def test_every_candidate_is_an_update_params_dict() -> None:
    for command in RECHARGE_WRITE_CANDIDATES:
        assert command and isinstance(command, dict)
        assert command == {"mode": 2}


def test_advertises_return_home() -> None:
    assert supports_return_home({"sweep": 0, "wstate": 0, "mode": 0}) is True
    assert supports_return_home({}) is True
