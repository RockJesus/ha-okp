"""Vacuum platform for the OKP Cloud integration."""
from __future__ import annotations

import logging
from typing import Any

from homeassistant.components.vacuum import (
    StateVacuumEntity,
    VacuumEntityFeature,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .api import OkpApi, OkpApiError
from .const import (
    DOMAIN,
    FAN_QUIET,
    FAN_SPEED_LIST,
    FAN_STANDARD,
    FAN_STRONG,
    MODE_TO_VALUE,
    VALUE_TO_MODE,
    entity_scope,
    recharge_commands,
    supports_return_home,
)
from .coordinator import OkpCoordinator

_LOGGER = logging.getLogger(__name__)

FAN_SPEED_TO_WIND = {FAN_QUIET: 0, FAN_STANDARD: 1, FAN_STRONG: 2}
WIND_TO_FAN_SPEED = {v: k for k, v in FAN_SPEED_TO_WIND.items()}


def _clean_state(params: dict[str, Any]) -> str:
    """Derive HA vacuum state from CoolKit params."""
    sweep = params.get("sweep")
    wstate = params.get("wstate")
    if sweep == 1:
        return "cleaning"
    if wstate in (3, "3"):
        return "returning"
    if wstate in (2, "2"):
        return "paused"
    return "idle"


def _as_int(value: Any) -> int | None:
    """Coerce a CoolKit dp value to int, tolerating str/int differences."""
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    api: OkpApi = hass.data[DOMAIN][entry.entry_id]["api"]
    coordinators: dict[str, OkpCoordinator] = hass.data[DOMAIN][entry.entry_id]["coordinators"]
    entities: list[OkpVacuum] = []
    scope = entity_scope(hass, entry)
    for dev in entry.data.get("devices", []):
        third = dev.get("third_dev_id")
        coordinator = coordinators.get(third)
        if coordinator is None:
            continue
        entities.append(
            OkpVacuum(
                coordinator,
                api,
                third,
                dev.get("name") or "OKP 扫地机器人",
                dev.get("model"),
                scope=scope,
            )
        )
    async_add_entities(entities)


class OkpVacuum(CoordinatorEntity[OkpCoordinator], StateVacuumEntity):
    """OKP cloud vacuum entity."""

    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: OkpCoordinator,
        api: OkpApi,
        device_id: str,
        name: str,
        model: str | None,
        scope: str = "",
    ) -> None:
        super().__init__(coordinator)
        self.api = api
        self.device_id = device_id
        self._attr_name = "扫地机器人"
        self._attr_unique_id = f"okp_cloud_{device_id}{scope}"
        self._attr_model = model
        self._attr_manufacturer = "OKP"
        # Attach the entity to a device in the device registry (auto-created).
        # identifiers use the CoolKit third_dev_id, stable across versions.
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, device_id)},
            name=name,
            manufacturer="OKP",
            model=model or "OKP 扫地机器人",
        )
        self._attr_supported_features = (
            VacuumEntityFeature.START
            | VacuumEntityFeature.PAUSE
            | VacuumEntityFeature.STOP
            # RETURN_HOME is added in the supported_features property below so
            # the capability check sits next to its explanation (v1.7.7).
            | VacuumEntityFeature.FAN_SPEED
            # BATTERY flag was removed in newer HA versions; battery_level is
            # exposed via the property regardless of the feature flag.
            | getattr(VacuumEntityFeature, "BATTERY", 0)
            | VacuumEntityFeature.STATE
            | VacuumEntityFeature.STATUS
        )
        self._attr_fan_speed_list = FAN_SPEED_LIST

    @property
    def available(self) -> bool:
        """Always available: keep the last known state during outages.

        The vacuum reports battery/state from cached data, so we deliberately
        stay available (never unavailable/unknown) instead of tracking the
        coordinator's last_update_success.
        """
        return True

    @property
    def supported_features(self) -> VacuumEntityFeature:
        """Advertise "return to base" (restored in v1.7.7).

        v1.7.6 dropped the flag because this robot reports no recharge dp.
        v1.7.7 restores it: the app docks the robot by publishing dp 3
        (``switch_charge``, value true), so the command was there all along and
        only its dp name was missing from the payload.
        """
        features = self._attr_supported_features
        if supports_return_home(self._params):
            features |= VacuumEntityFeature.RETURN_HOME
        return features

    @property
    def _params(self) -> dict[str, Any]:
        return self.coordinator.data.get("params", {}) if self.coordinator.data else {}

    @property
    def state(self) -> str:
        return _clean_state(self._params)

    @property
    def battery_level(self) -> int | None:
        return _as_int(self._params.get("power"))

    @property
    def fan_speed(self) -> str | None:
        return WIND_TO_FAN_SPEED.get(_as_int(self._params.get("wind")))

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        p = self._params
        attrs: dict[str, Any] = {
            "work_state": p.get("wstate"),
            "clean_mode": VALUE_TO_MODE.get(_as_int(p.get("mode")), p.get("mode")),
            "sweep_switch": p.get("sweep"),
            "power_switch": p.get("switch"),
            "fault_code": p.get("fault"),
            "rssi": p.get("rssi"),
            "firmware_version": p.get("fwVersion"),
            "cleaning_area": p.get("cleaningArea"),
            "cleaning_times": p.get("cleaningTimes"),
            "carpet_booster": p.get("carpetBooster"),
            "online": self.coordinator.data.get("online") if self.coordinator.data else None,
        }
        # Newer HA removed VacuumEntityFeature.BATTERY, so the framework no
        # longer publishes battery_level to state attributes on its own.
        # Expose it explicitly so frontend vacuum cards can still show it.
        attrs["battery_level"] = self.battery_level
        # v1.6.7: never expose the CoolKit ``devicekey`` in state attributes.
        # It is the device's own secret (used by eWeLink to encrypt LAN
        # control); attributes are visible to every HA user, are stored in
        # recorder history and are shipped to every open frontend.
        if getattr(self.coordinator, "last_error", None):
            attrs["last_error"] = self.coordinator.last_error
        # v1.4.3: what the last manual-remote command sent (``move`` is a
        # write-only command dp, the robot never echoes it back).
        attrs["remote_move"] = self.coordinator.move_state()
        return attrs

    # -- control -----------------------------------------------------------

    async def async_start(self) -> None:
        await self._set({"switch": 1, "sweep": 1})

    async def async_pause(self) -> None:
        await self._set({"sweep": 0})

    async def async_stop(self, **kwargs: Any) -> None:
        # v1.3.0: send ``sweep: 0`` only. The old code also wrote
        # ``switch: 0``, but the app never does that - ``switch`` is the unit's
        # power state and the app keeps it at 1 for the whole session. Writing
        # 0 risks powering the robot off, which would leave it unreachable
        # from the cloud until someone presses the button on the unit.
        await self._set({"sweep": 0})

    async def async_return_to_base(self, **kwargs: Any) -> None:
        """Send the robot back to the dock.

        v1.7.4: this used to write ``sweep: 0`` and nothing else, which is
        indistinguishable from Stop - the robot just stopped in place. Units
        that report a dedicated recharge dp get that dp written instead.

        v1.7.7: the app's recharge button publishes dp 3 (``switch_charge``,
        value true), so a unit that reports no recharge key of its own is sent
        that dp instead of being refused - the command exists, only its name in
        the payload was missing. Candidates are tried in order and the first
        write the cloud accepts wins.
        """
        last_error: OkpApiError | None = None
        for command in recharge_commands(self._params):
            try:
                await self.api.set_thing_params(self.device_id, command)
            except OkpApiError as err:
                # An unknown dp name is refused by the gateway, so a candidate
                # that does not exist on this model costs nothing but a round
                # trip - keep trying the rest instead of failing on the first.
                last_error = err
                _LOGGER.debug(
                    "OKP recharge candidate %s rejected: %s", command, err
                )
                continue
            self.coordinator.async_schedule_refresh()
            return
        raise HomeAssistantError(
            f"云端没有接受任何回充指令（最后错误：{last_error}）。"
            "设备离线时所有写入都会被拒绝，请确认机器人已开机连线后重试。"
        )

    async def async_set_fan_speed(self, fan_speed: str, **kwargs: Any) -> None:
        wind = FAN_SPEED_TO_WIND.get(fan_speed)
        if wind is None:
            raise ValueError(f"unknown fan speed {fan_speed}")
        await self._set({"wind": wind})

    async def _set(self, params: dict[str, Any]) -> None:
        try:
            await self.api.set_thing_params(self.device_id, params)
        except OkpApiError as err:
            _LOGGER.warning("OKP control failed: %s", err)
            # Surface a clean, translated error to the UI instead of letting
            # the raw exception bubble up as an "Unexpected exception"
            # traceback in the service call response.
            raise HomeAssistantError(f"OKP 控制失败：{err}") from err
        # v1.3.2: the entity reads from the coordinator, so without a refresh
        # the UI keeps showing the old value until the next 180 s poll.
        self.coordinator.async_schedule_refresh()
