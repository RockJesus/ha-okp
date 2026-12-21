"""v1.7.4 return-to-dock: the dp choice must follow what the device reports.

The bug this guards against is subtle: ``vacuum.return_to_base`` used to write
``sweep: 0``, which on this hardware is plain Stop. The robot halted in place
while Home Assistant reported a successful dock request. The fix has to pick a
recharge dp only when the device actually reports one, and has to match that
dp's type - the CoolKit gateway drops a write whose value type does not match
the dp, and the failure looks identical to a robot that ignored the command.
"""
from __future__ import annotations

from custom_components.okp_cloud.const import (
    RECHARGE_DP_KEYS,
    RECHARGE_WRITE_CANDIDATES,
    recharge_command,
    recharge_commands,
    recharge_dp_key,
    recharge_dp_value,
    supports_return_home,
)


class TestRechargeDpKey:
    def test_finds_named_key(self) -> None:
        assert recharge_dp_key({"sweep": 0, "charge": 0, "power": 55}) == "charge"

    def test_none_when_device_only_reports_sweep(self) -> None:
        """The K5 Ultra as it reports today: no recharge dp at all."""
        assert recharge_dp_key({"sweep": 1, "wstate": 4, "power": 55}) is None

    def test_candidate_order_is_stable(self) -> None:
        params = {key: 0 for key in reversed(RECHARGE_DP_KEYS)}
        assert recharge_dp_key(params) == RECHARGE_DP_KEYS[0]

    def test_rejects_junk_input(self) -> None:
        assert recharge_dp_key(None) is None  # type: ignore[arg-type]
        assert recharge_dp_key([]) is None  # type: ignore[arg-type]

    def test_does_not_match_a_lookalike_key(self) -> None:
        """Only whole dp names count - ``chargeStatus`` is not ``charge``."""
        assert recharge_dp_key({"chargeStatus": 1, "recharger": 1}) is None


class TestRechargeDpValue:
    def test_boolean_dp_gets_boolean(self) -> None:
        assert recharge_dp_value(False) is True
        assert recharge_dp_value(True) is True

    def test_numeric_dp_gets_one(self) -> None:
        assert recharge_dp_value(0) == 1
        assert recharge_dp_value(7) == 1

    def test_string_boolean_dp_stays_string(self) -> None:
        assert recharge_dp_value("false") == "true"
        assert recharge_dp_value("true") == "true"

    def test_unknown_string_dp_gets_one(self) -> None:
        assert recharge_dp_value("idle") == 1
        assert recharge_dp_value(None) == 1


class TestRechargeCommand:
    def test_builds_single_dp_write(self) -> None:
        assert recharge_command({"sweep": 0, "charge": 0}) == {"charge": 1}

    def test_boolean_device_gets_boolean_write(self) -> None:
        assert recharge_command({"chargeSwitch": False}) == {"chargeSwitch": True}

    def test_none_means_fall_back_to_stopping(self) -> None:
        assert recharge_command({"sweep": 0}) is None
        assert recharge_command({}) is None


class TestSupportsReturnHome:
    """v1.7.7: every unit advertises RETURN_HOME again.

    v1.7.6 withdrew the flag because the K5 Ultra reports no recharge dp and
    its spec table (device-detail-info pid_func_configs) lists no recharge
    function. Reverse-engineering the OKP app settled it the other way: the
    recharge command is dp 3 (switch_charge, value true). The spec table drives
    which panels the app draws, not which dps the firmware honours.
    """

    def test_k5_ultra_advertises_return_home(self) -> None:
        k5_params = {
            "sweep": 0,
            "wstate": 0,
            "mode": 0,
            "wind": 0,
            "switch": 1,
            "power": 54,
        }
        assert supports_return_home(k5_params) is True

    def test_unit_with_recharge_dp_advertises_it(self) -> None:
        assert supports_return_home({"sweep": 0, "chargeSwitch": False}) is True

    def test_empty_payload_still_advertises_it(self) -> None:
        assert supports_return_home({}) is True


class TestRechargeCommands:
    """The write chain vacuum.return_to_base actually sends."""

    def test_device_reported_dp_wins_outright(self) -> None:
        assert recharge_commands({"charge": False}) == ({"charge": True},)

    def test_falls_back_to_protocol_candidates(self) -> None:
        commands = recharge_commands({"sweep": 0, "wstate": 0, "mode": 0})
        assert commands == RECHARGE_WRITE_CANDIDATES
        # dp 3 as the app publishes it, in CoolKit's camelCase spelling first
        assert commands[0] == {"switchCharge": True}
        # and in Tuya's own snake_case spelling as the second attempt
        assert {"switch_charge": True} in commands

    def test_every_candidate_writes_true(self) -> None:
        for command in RECHARGE_WRITE_CANDIDATES:
            assert command and all(value is True for value in command.values())
