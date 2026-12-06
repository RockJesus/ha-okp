"""v1.7.0 zeroconf discovery: what we accept, what we stay quiet about.

OKP is a CoolKit OEM, so the robot is announced on the same ``_ewelink._tcp``
service as every eWeLink plug in the house. The discovery step therefore has to
answer three questions without Home Assistant running: which TXT payloads carry
an id at all, whether the device is already managed by an entry, and whether a
card is worth showing. Those three decisions are pure functions of the flow
state, so they are tested here; the surrounding flow (form -> account) is
exercised against a real Home Assistant config flow in development.
"""
from __future__ import annotations

import types

from custom_components.okp_cloud.config_flow import (
    OkpCloudFlowHandler,
    _txt,
)


class _FakeFlow:
    """Just enough of a ConfigFlow for the discovery helpers."""

    # Mirrors the class-level default on the real flow handler.
    _lan_discovery: dict[str, str] | None = None

    def __init__(self, entries: tuple = ()) -> None:
        self._entries = list(entries)

    def _async_current_entries(self, include_ignore: bool = False):
        return self._entries

    def _entry(self, data: dict) -> None:
        self._entries.append(types.SimpleNamespace(data=data))


# --------------------------------------------------------------------------
# TXT parsing
# --------------------------------------------------------------------------
def test_txt_reads_plain_strings():
    assert _txt({"id": "1000abcde1"}, "id") == "1000abcde1"


def test_txt_reads_raw_bytes():
    # Raw zeroconf data (and older core versions) hand values over as bytes.
    assert _txt({b"id": b"1000abcde1"}, "id") == "1000abcde1"


def test_txt_first_present_key_wins():
    assert _txt({"deviceid": "B", "id": "A"}, "id", "deviceid") == "A"
    assert _txt({"deviceid": "B"}, "id", "deviceid") == "B"


def test_txt_skips_empty_values():
    assert _txt({"id": "", "deviceid": "B"}, "id", "deviceid") == "B"
    assert _txt({"id": b""}, "id") == ""


def test_txt_missing_payload_is_empty():
    assert _txt({}, "id") == ""
    assert _txt({"model": "OKP"}, "id") == ""


# --------------------------------------------------------------------------
# Already configured?
# --------------------------------------------------------------------------
def test_device_matches_flat_third_dev_id():
    flow = _FakeFlow()
    flow._entry({"device_id": "999", "third_dev_id": "1000abcde1"})
    assert OkpCloudFlowHandler._lan_device_in_entries(flow, "1000abcde1") is True


def test_device_matches_devices_list():
    # Multi-device entries keep the robots in `devices`, not only in the
    # legacy flat fields.
    flow = _FakeFlow()
    flow._entry({"devices": [{"id": "999", "third_dev_id": "1000abcde1"}]})
    assert OkpCloudFlowHandler._lan_device_in_entries(flow, "1000abcde1") is True


def test_device_match_is_case_insensitive():
    flow = _FakeFlow()
    flow._entry({"devices": [{"third_dev_id": "1000ABCDE1"}]})
    assert OkpCloudFlowHandler._lan_device_in_entries(flow, "1000abcde1") is True


def test_unknown_device_is_not_already_configured():
    flow = _FakeFlow()
    flow._entry({"device_id": "999", "third_dev_id": "1000abcde1"})
    assert OkpCloudFlowHandler._lan_device_in_entries(flow, "1000fffff2") is False


def test_no_entries_means_nothing_matches():
    assert OkpCloudFlowHandler._lan_device_in_entries(_FakeFlow(), "1000abcde1") is False


def test_malformed_devices_payload_is_tolerated():
    flow = _FakeFlow()
    flow._entry({"devices": None})
    flow._entry({"devices": ["1000abcde1"]})
    assert OkpCloudFlowHandler._lan_device_in_entries(flow, "1000abcde1") is False


# --------------------------------------------------------------------------
# Is a discovery card worth showing?
# --------------------------------------------------------------------------
def test_robot_hints_are_recognised_after_setup():
    flow = _FakeFlow()
    flow._entry({"account": "13800000000"})
    for haystack in ("okp-k5ultra", "lefant m1", "robot vacuum", "扫"):
        assert OkpCloudFlowHandler._lan_looks_like_robot(flow, haystack) is True


def test_foreign_device_is_ignored_after_setup():
    # A single-plug household must not get a discovery card per eWeLink device.
    flow = _FakeFlow()
    flow._entry({"account": "13800000000"})
    for haystack in ("sonoff-r4", "ewelink plug", ""):
        assert OkpCloudFlowHandler._lan_looks_like_robot(flow, haystack) is False


def test_first_install_is_always_offered():
    # Before any entry exists the user is actively looking for the robot and
    # the OEM model string is not knowable up front, so one card is offered.
    assert OkpCloudFlowHandler._lan_looks_like_robot(_FakeFlow(), "sonoff-r4") is True


# --------------------------------------------------------------------------
# Form placeholders
# --------------------------------------------------------------------------
def test_placeholders_fall_back_to_dash():
    flow = _FakeFlow()
    assert OkpCloudFlowHandler._lan_confirm_placeholders(flow) == {
        "name": "-",
        "model": "-",
        "host": "-",
    }


def test_placeholders_use_discovered_values():
    flow = _FakeFlow()
    flow._lan_discovery = {
        "name": "OKP-K5",
        "model": "OKP-K5Ultra",
        "host": "192.168.1.50",
    }
    assert OkpCloudFlowHandler._lan_confirm_placeholders(flow) == {
        "name": "OKP-K5",
        "model": "OKP-K5Ultra",
        "host": "192.168.1.50",
    }