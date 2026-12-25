"""Config flow for the OKP Cloud vacuum integration."""
from __future__ import annotations

import logging
import time
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

import aiohttp
import voluptuous as vol

from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.const import CONF_PASSWORD
from homeassistant.core import callback
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.aiohttp_client import async_get_clientsession

if TYPE_CHECKING:
    from homeassistant.components.zeroconf import ZeroconfServiceInfo

from .api import OkpApi, OkpApiError, OkpAuthError
from .const import (
    CONF_ACCOUNT,
    CONF_COOLKIT_APPID,
    CONF_REALTIME,
    CONF_REALTIME_DEFAULT,
    CONF_SHARE_ACCOUNT,
    CONF_SHARE_PASSWORD,
    DOMAIN,
    ROBOT_DP_HINTS,
    persisted_token_fields,
)

_LOGGER = logging.getLogger(__name__)

DATA_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_ACCOUNT, default=""): cv.string,
        vol.Required(CONF_PASSWORD, default=""): cv.string,
    }
)

# CoolKit's thing list mixes every device type (plugs, cameras, sensors), so
# the shared-account path must not adopt all of them. The dp hint list lives
# in const.ROBOT_DP_HINTS and is shared with the rescan service.
def _looks_like_robot(params: Any) -> bool:
    """True when a CoolKit thing carries robot-vacuum data points.

    Shared devices reach us only through the thing list, which has no model
    string we can trust, so the decision is made on the dp payload: a robot
    exposes cleaning state keys that no plug or sensor has. An empty payload
    (offline device, cloud omitting params) counts as a robot - the caller
    would rather show a device that turns out to be offline than silently
    drop the robot the user just shared.
    """
    if not params:
        return True
    if not isinstance(params, dict):
        return True
    return any(key in params for key in ROBOT_DP_HINTS)


# v1.6.8: LAN auto-discovery. The OKP cloud is CoolKit (OEM), and CoolKit
# devices speak the eWeLink LAN protocol: every one of them announces itself
# over mDNS as ``_ewelink._tcp.local`` (port 8081) with its 10-character device
# id in the ``id`` TXT key. The robot therefore shows up in the same list as
# every eWeLink plug and sensor in the house, so the discovery step can only
# ever be a *shortcut* into the account flow - it can never finish on its own,
# because the config entry is account-scoped, not device-scoped.
ZEROCONF_SERVICE_TYPE = "_ewelink._tcp.local."

# TXT values that read like a robot. They are only used to decide whether a
# discovery card is worth showing; a device that already belongs to an entry is
# matched by id before this list is consulted.
_LAN_ROBOT_HINTS = ("okp", "robot", "vacuum", "lefant", "扫")


def _txt(properties: Mapping[str, Any], *keys: str) -> str:
    """Return the first non-empty TXT value for any of ``keys``.

    Home Assistant hands TXT payloads over as decoded ``str`` -> ``str``
    (``ZeroConfService.decoded_properties``), but raw zeroconf data and older
    core versions use ``bytes`` -> ``bytes``. Both are accepted here so the
    lookup does not depend on which side of that fence the running version is.
    """
    for key in keys:
        value = properties.get(key)
        if value is None:
            value = properties.get(key.encode())
        if value is None:
            continue
        if isinstance(value, bytes):
            value = value.decode("utf-8", "ignore")
        text = str(value).strip()
        if text:
            return text
    return ""


class OkpOptionsFlow(OptionsFlow):
    """Options: realtime push, and the appid the entry speaks as.

    The socket is additive - entities stay correct without it - but it is also
    the only thing that keeps the cloud session *in use*, which is why it now
    defaults to on (see const.CONF_REALTIME_DEFAULT).

    v1.5.5: ``coolkit_appid`` is the escape hatch for "I want the phone app and
    this integration logged in at the same time". CoolKit limits a session to
    "同一个帐号在同一个应用下", so an entry that speaks as a *different*
    CoolKit-branded app is not torn down by an OKP app login. It only works if
    the account really is shared with such an app; leaving it empty keeps the
    OKP app id and therefore the previous behaviour.
    """

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        if user_input is not None:
            appid = (user_input.get(CONF_COOLKIT_APPID) or "").strip()
            if appid and len(appid) < 16:
                return self.async_show_form(
                    step_id="init",
                    data_schema=self._schema(user_input),
                    errors={CONF_COOLKIT_APPID: "invalid_appid"},
                )
            return self.async_create_entry(title="", data=user_input)
        return self.async_show_form(step_id="init", data_schema=self._schema())

    def _schema(self, current: dict[str, Any] | None = None) -> vol.Schema:
        current = current or self.config_entry.options
        return vol.Schema(
            {
                vol.Optional(
                    CONF_REALTIME,
                    default=current.get(CONF_REALTIME, CONF_REALTIME_DEFAULT),
                ): cv.boolean,
                vol.Optional(
                    CONF_COOLKIT_APPID,
                    default=current.get(
                        CONF_COOLKIT_APPID,
                        self.config_entry.data.get(CONF_COOLKIT_APPID, ""),
                    ),
                ): cv.string,
            }
        )


class OkpCloudFlowHandler(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for OKP Cloud."""

    VERSION = 1

    # Set by async_step_zeroconf, consumed by async_step_zeroconf_confirm.
    _lan_discovery: dict[str, str] | None = None

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OkpOptionsFlow:
        return OkpOptionsFlow()

    async def _validate_login(
        self, account: str, password: str
    ) -> tuple[OkpApi, str, list[dict]] | None:
        """Login to the OKP cloud and fetch all vacuum devices.

        Returns (api, home_id, devices) or None when no vacuum device is found.
        Raises OkpAuthError / OkpApiError / aiohttp.ClientError on failure.
        """
        # Use HA's shared client session (managed by HA, never closed here).
        session = async_get_clientsession(self.hass)
        api = OkpApi(session)
        await api.login(account, password)
        # Immediately exchange the OKP access token for a long-lived CoolKit
        # token (multi-client, shares the cloud session without kicking the
        # phone app). Store it so HA restarts never need the OKP login again.
        await api.refresh_coolkit_token()
        # v1.5.1: a password login is what makes the phone app drop its own
        # session, so this origin is recorded (and persisted) as such.
        api.session_origin = "reauth-password"
        api.session_started_at = time.time()
        # v1.2.0: scan every home under the account (the v3.4.0 app lists
        # multiple homes; a device can live in any of them), then collect all
        # robot vacuums that have a CoolKit third_dev_id, deduplicated.
        homes = await api.get_homes()
        devices: list[dict] = []
        seen: set[str] = set()
        first_home: str | None = None
        for home in homes:
            home_id = str(home.get("home_id") or home.get("id"))
            devs = await api.get_devices(home_id)
            for dev in devs:
                third = dev.get("third_dev_id")
                if third and third not in seen:
                    seen.add(third)
                    devices.append(dev)
            if devices and first_home is None:
                first_home = home_id

        # v1.6.4: the OKP device list is *home*-scoped and only returns the
        # devices this account owns outright. A device shared to this account
        # by another account does not appear there, which is why a
        # shared-account entry used to load with zero coordinators and zero
        # entities - the account authenticated fine, it simply "had no
        # devices". CoolKit's own thing list is account-scoped and does carry
        # itemType 2 (shared) entries, so it is the authoritative source for
        # this case. It also works without any home at all.
        try:
            things = await api.list_coolkit_things()
        except (OkpApiError, OkpAuthError) as err:
            _LOGGER.debug("OKP coolkit thing list unavailable: %s", err)
        else:
            for thing in things:
                third = thing.get("third_dev_id")
                if not third or third in seen:
                    continue
                if not _looks_like_robot(thing.get("params")):
                    continue
                seen.add(third)
                devices.append(
                    {
                        "id": thing.get("id"),
                        "name": thing.get("name"),
                        "third_dev_id": third,
                        "third_product_id_tuya": thing.get("product_id"),
                        "device_model_name": thing.get("model"),
                        "item_type": thing.get("item_type"),
                    }
                )
        if homes and first_home is None:
            first_home = str(homes[0].get("home_id") or homes[0].get("id"))

        if not devices:
            return None
        return api, first_home or "", devices

    def _persist_tokens_and_reload(self, entry: ConfigEntry, new_data: dict[str, Any]) -> None:
        """Write a fresh token set and make it take effect immediately.

        v1.8.1: writing the entry was not enough. HA 2026.12 left the already
        loaded entry untouched, so the coordinator kept polling with the old
        credentials in memory: the reauth form reported success while every
        entity stayed offline with the very error the user had just fixed,
        and only a manual reload or restart brought it back. Reloading the
        entry here closes that gap.
        """
        self.hass.config_entries.async_update_entry(entry, data=new_data)
        self.hass.async_create_task(
            self.hass.config_entries.async_reload(entry.entry_id)
        )

    def _entry_data(
        self, api: OkpApi, home_id: str, devices: list[dict], account: str
    ) -> dict[str, Any]:
        """Build a minimal, privacy-aware config entry payload.

        Keeps the flat first-device fields (device_id/third_dev_id/...) for
        backward compatibility and stores the full `devices` list so every
        robot under the account is managed by this single entry.
        """
        # Privacy: never persist the plain-text password. The integration
        # runs in pure CoolKit-token mode and only needs it transiently
        # for the login call during setup/reauth (OKP is a single-session
        # cloud; keeping the password off disk also protects it from the
        # HAOS .storage file being read over the LAN).
        first = devices[0]
        device_list = []
        for dev in devices:
            entry = {
                "id": str(dev.get("id")),
                "name": dev.get("name"),
                "third_dev_id": dev.get("third_dev_id"),
                "product_id": dev.get("third_product_id_tuya"),
                "model": dev.get("device_model_name"),
            }
            if entry not in device_list:
                device_list.append(entry)
        return {
            CONF_ACCOUNT: account,
            "user_id": api.user_id,
            "access_token": api.access_token,
            # Keep the CoolKit token pair so HA restarts reuse the same cloud
            # session instead of logging in again (login kicks the phone app
            # session on OKP's single-session cloud).
            #
            # v1.5.0: *all* token fields come from persisted_token_fields().
            # Hand-listing a subset here is what produced "half a token pair"
            # entries - an at with no expiry, no learned lifetime and no rt
            # timestamp - which load fine, work until the next restart, then
            # die with "401 cannot found access token info". New token fields
            # must be added there, never here.
            **persisted_token_fields(api),
            "home_id": home_id,
            # flat first-device fields (legacy)
            "device_id": first.get("id"),
            "device_name": first.get("name"),
            "third_dev_id": first.get("third_dev_id"),
            "product_id": first.get("third_product_id_tuya"),
            "model": first.get("device_model_name"),
            # all devices (v1.1.9+)
            "devices": device_list,
        }

    # ------------------------------------------------------------------
    # v1.6.8: zeroconf (LAN) discovery
    #
    # Design note: discovery must never produce an entry by itself. The entry
    # holds an account (token, homes, every device under it), while mDNS only
    # tells us that *one* device id is on the local network - there is nothing
    # to log in with. So the flow confirms the robot and then hands over to
    # async_step_user, i.e. the normal account form.
    # ------------------------------------------------------------------
    async def async_step_zeroconf(
        self, discovery_info: ZeroconfServiceInfo
    ) -> ConfigFlowResult:
        """Handle a CoolKit/eWeLink device announced on the local network."""
        properties: Mapping[str, Any] = discovery_info.properties or {}
        device_id = _txt(properties, "id", "deviceid", "deviceId")
        if not device_id:
            return self.async_abort(reason="not_okp_device")

        # CoolKit puts the announcement kind in "type"; only plain devices
        # carry the LAN id, scenes and groups do not.
        lan_type = _txt(properties, "type")
        if lan_type and lan_type.lower() != "device":
            return self.async_abort(reason="not_okp_device")

        host = str(
            getattr(discovery_info, "ip_address", "") or discovery_info.hostname or ""
        )
        model = _txt(properties, "model", "ui", "uiid")
        name = _txt(properties, "name") or (discovery_info.name or "").split(".")[0]
        _LOGGER.debug(
            "OKP zeroconf: id=%s name=%s model=%s host=%s port=%s txt=%s",
            device_id,
            name,
            model,
            host,
            discovery_info.port,
            sorted(properties),
        )

        # One flow per device: the id is stable across re-announcements, so a
        # second card for an already open flow is pure noise.
        await self.async_set_unique_id(f"lan-{device_id}")

        if self._lan_device_in_entries(device_id):
            # Already managed. The entry itself is keyed by account
            # ("okp-<account>"), so the flow unique id can never find it.
            return self.async_abort(reason="already_configured_device")

        if not self._lan_looks_like_robot(f"{model} {name}"):
            return self.async_abort(reason="not_okp_device")

        self._lan_discovery = {
            "device_id": device_id,
            "name": name or model or device_id,
            "model": model,
            "host": host,
        }
        self.context["title_placeholders"] = {"name": self._lan_discovery["name"]}
        return self.async_show_form(
            step_id="zeroconf_confirm",
            description_placeholders=dict(self._lan_confirm_placeholders()),
        )

    async def async_step_zeroconf_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Confirm the discovered robot, then continue in the account flow."""
        if user_input is not None:
            return await self.async_step_user()
        return self.async_show_form(
            step_id="zeroconf_confirm",
            description_placeholders=dict(self._lan_confirm_placeholders()),
        )

    def _lan_confirm_placeholders(self) -> dict[str, str]:
        found = self._lan_discovery or {}
        return {
            "name": found.get("name") or "-",
            "model": found.get("model") or "-",
            "host": found.get("host") or "-",
        }

    def _lan_device_in_entries(self, device_id: str) -> bool:
        """True when any entry already manages the discovered CoolKit id."""
        wanted = device_id.lower()
        for entry in self._async_current_entries(include_ignore=False):
            data = entry.data
            candidates: list[Any] = [
                data.get("device_id"),
                data.get("third_dev_id"),
            ]
            for dev in data.get("devices") or []:
                if isinstance(dev, dict):
                    candidates.append(dev.get("id"))
                    candidates.append(dev.get("third_dev_id"))
            if any(str(value).lower() == wanted for value in candidates if value):
                return True
        return False

    def _lan_looks_like_robot(self, haystack: str) -> bool:
        """Decide whether a LAN neighbour is worth a discovery card.

        The TXT payload of an OEM robot is not known in advance, so two rules
        apply: a payload that says "robot"/"OKP" is always shown, and while the
        integration has no entry at all every neighbour is offered once - that
        is the first installation, where the user is actively looking for the
        robot and can dismiss the card with "忽略" if it turns out to be a
        plug. Once an entry exists, unrelated eWeLink devices are ignored
        silently instead of popping a card per device.
        """
        text = haystack.lower()
        if any(hint in text for hint in _LAN_ROBOT_HINTS):
            return True
        return not self._async_current_entries(include_ignore=False)

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            account = user_input[CONF_ACCOUNT].strip()
            password = user_input[CONF_PASSWORD]
            try:
                result = await self._validate_login(account, password)
                if result is None:
                    errors["base"] = "no_device"
                else:
                    api, home_id, devices = result
                    await self.async_set_unique_id(f"okp-{account}")
                    self._abort_if_unique_id_configured()
                    names = "、".join(
                        str(d.get("name")) for d in devices[:5] if d.get("name")
                    )
                    title = (
                        f"OKP {names}"
                        if len(devices) > 1
                        else f"OKP {devices[0].get('name', '扫地机器人')}"
                    )
                    return self.async_create_entry(
                        title=title,
                        data=self._entry_data(api, home_id, devices, account),
                    )
            except OkpAuthError:
                errors["base"] = "invalid_auth"
            except OkpApiError as err:
                _LOGGER.warning("OKP API error during setup: %s", err)
                errors["base"] = "cannot_connect"
            except aiohttp.ClientError as err:
                _LOGGER.warning("OKP network error during setup: %s", err)
                errors["base"] = "cannot_connect"

        return self.async_show_form(
            step_id="user",
            data_schema=DATA_SCHEMA,
            errors=errors,
        )

    async def async_step_share(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Connect a *second* account that the robot was shared with (v1.5.5).

        Why this exists: CoolKit's docs limit a session to "同一个帐号在同一个
        应用下不能同时登录". The OKP app and this integration use the same
        appid, so they queue for one session and kick each other. The officially
        recommended way around it is the mirror image of what the docs suggest
        for multi-account setups - share the devices to another account and
        keep the long-lived connection on that account:

            主账号（手机 App）--分享设备--> 副账号（本集成）

        Two accounts, two sessions, no interference. See
        docs/multi-client-limit.md for the full reasoning and the two routes
        that do *not* work.
        """
        errors: dict[str, str] = {}
        if user_input is not None:
            account = user_input[CONF_SHARE_ACCOUNT].strip()
            password = user_input[CONF_SHARE_PASSWORD]
            try:
                result = await self._validate_login(account, password)
                if result is None:
                    errors["base"] = "no_device"
                else:
                    api, home_id, devices = result
                    # Deliberately no unique id: the whole point is a second
                    # entry next to the primary account's entry. The account
                    # name in the title keeps them apart in the UI.
                    title = (
                        f"OKP（共享 {account}）"
                        if len(devices) == 1
                        else f"OKP（共享 {account}）{devices[0].get('name', '')}".strip()
                    )
                    data = self._entry_data(api, home_id, devices, account)
                    data["shared_from_main"] = True
                    return self.async_create_entry(title=title, data=data)
            except OkpAuthError:
                errors["base"] = "invalid_auth"
            except OkpApiError as err:
                _LOGGER.warning("OKP API error during shared-account setup: %s", err)
                errors["base"] = "cannot_connect"
            except aiohttp.ClientError as err:
                _LOGGER.warning("OKP network error during shared-account setup: %s", err)
                errors["base"] = "cannot_connect"

        return self.async_show_form(
            step_id="share",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_SHARE_ACCOUNT, default=""): cv.string,
                    vol.Required(CONF_SHARE_PASSWORD, default=""): cv.string,
                }
            ),
            errors=errors,
        )

    def _auth_schema(self, account: str = "") -> vol.Schema:
        """Login form with the account prefilled for reauth/reconfigure."""
        return vol.Schema(
            {
                vol.Required(CONF_ACCOUNT, default=account): cv.string,
                vol.Required(CONF_PASSWORD, default=""): cv.string,
            }
        )

    async def _try_rt_recovery(self) -> OkpApi | None:
        """Try to revive the session with the stored CoolKit refresh token.

        v1.4.9: a login *into the phone app* kicks the integration's OKP
        access token, which used to trigger a password re-auth - and that
        password login kicked the app session right back. The CoolKit refresh
        token survives app logins, so when it still works the whole reauth is
        resolved silently: no password form, no app kicked, nothing for the
        user to do. Returns the revived api, or None when rt is missing or
        rejected (the caller shows the password form).
        """
        entry = self._get_reauth_entry()
        if entry is None or not entry.data.get("coolkit_rt"):
            return None
        api = OkpApi(async_get_clientsession(self.hass))
        api.access_token = entry.data.get("access_token")
        api.user_id = entry.data.get("user_id")
        api.coolkit_at = entry.data.get("coolkit_at")
        api.coolkit_rt = entry.data.get("coolkit_rt")
        api.coolkit_apikey = entry.data.get("coolkit_apikey")
        api.coolkit_region = entry.data.get("coolkit_region")
        # v1.5.1: carry the provenance over so a silent recovery is not
        # reported as a password login in the persisted entry.
        api.coolkit_rt_issued_at = float(entry.data.get("coolkit_rt_issued_at") or 0)
        api.coolkit_rt_rejected_at = float(
            entry.data.get("coolkit_rt_rejected_at") or 0
        )
        api.coolkit_rt_reject_count = int(
            entry.data.get("coolkit_rt_reject_count") or 0
        )
        api.session_origin = "rt-renewal"
        try:
            if await api.refresh_coolkit_by_rt():
                _LOGGER.info(
                    "OKP reauth resolved silently with the CoolKit refresh "
                    "token; no password login needed (phone app untouched)"
                )
                return api
        except OkpApiError as err:
            _LOGGER.debug("OKP rt recovery during reauth failed: %s", err)
        return None

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Handle a reauth request from the integration.

        Home Assistant calls this step with the *stored entry data* (not user
        input). Since the password is intentionally never persisted, indexing
        entry_data for CONF_PASSWORD raised KeyError and crashed the reauth
        task ("Task exception was never retrieved"), leaving the entry stuck
        until it was deleted and re-added. The form therefore lives in a
        separate confirm step.

        v1.4.9: before showing the password form, the stored CoolKit refresh
        token gets one chance to renew the session on its own - a phone-app
        login only kicks the OKP access token, so a working rt token means
        the reauth can end right here without a password (and without
        kicking the app back).
        """
        recovered = await self._try_rt_recovery()
        if recovered is not None:
            entry = self._get_reauth_entry()
            # v1.5.0: write the *complete* token set (see
            # persisted_token_fields) - hand-picking keys here is what left
            # the entry with an at that had no expiry and no refresh
            # timestamp, so the session died on the next restart.
            recovered.coolkit_refreshed_at = recovered.coolkit_refreshed_at or time.time()
            new_data = {
                **entry.data,
                "access_token": recovered.access_token,
                **persisted_token_fields(recovered),
            }
            self._persist_tokens_and_reload(entry, new_data)
            _LOGGER.info(
                "OKP reauth aborted by silent rt recovery; tokens persisted "
                "(at expires %s, rt issued %s)",
                recovered.coolkit_at_expire or "unknown",
                int(recovered.coolkit_rt_issued_at) or "unknown",
            )
            return self.async_abort(reason="reauth_successful")
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Show / handle the reauth form (account + password)."""
        errors: dict[str, str] = {}
        entry = self._get_reauth_entry()
        account = (entry.data.get(CONF_ACCOUNT) or "") if entry else ""
        if user_input is not None:
            account = user_input[CONF_ACCOUNT].strip()
            password = user_input[CONF_PASSWORD]
            try:
                result = await self._validate_login(account, password)
                if result is None:
                    errors["base"] = "no_device"
                else:
                    api, home_id, devices = result
                    entry = self._get_reauth_entry()
                    # Rebuild the whole payload (token + device list) so a
                    # reauth after a device was added on the app side picks
                    # the new device up instead of keeping a stale list.
                    new_data = self._entry_data(api, home_id, devices, account)
                    self._persist_tokens_and_reload(entry, new_data)
                    return self.async_abort(reason="reauth_successful")
            except OkpAuthError:
                errors["base"] = "invalid_auth"
            except OkpApiError as err:
                _LOGGER.warning("OKP API error during reauth: %s", err)
                errors["base"] = "cannot_connect"
            except aiohttp.ClientError as err:
                _LOGGER.warning("OKP network error during reauth: %s", err)
                errors["base"] = "cannot_connect"

        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=self._auth_schema(account),
            errors=errors,
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Reconfigure an existing entry (change account/password)."""
        errors: dict[str, str] = {}
        entry = self.hass.config_entries.async_get_entry(self.context["entry_id"])
        account = (entry.data.get(CONF_ACCOUNT) or "") if entry else ""
        if user_input is not None:
            account = user_input[CONF_ACCOUNT].strip()
            password = user_input[CONF_PASSWORD]
            try:
                result = await self._validate_login(account, password)
                if result is None:
                    errors["base"] = "no_device"
                else:
                    api, home_id, devices = result
                    entry = self.hass.config_entries.async_get_entry(self.context["entry_id"])
                    # Rebuild the full payload (token + device list).
                    new_data = self._entry_data(api, home_id, devices, account)
                    self._persist_tokens_and_reload(entry, new_data)
                    return self.async_abort(reason="reconfigure_successful")
            except OkpAuthError:
                errors["base"] = "invalid_auth"
            except OkpApiError as err:
                _LOGGER.warning("OKP API error during reconfigure: %s", err)
                errors["base"] = "cannot_connect"
            except aiohttp.ClientError as err:
                _LOGGER.warning("OKP network error during reconfigure: %s", err)
                errors["base"] = "cannot_connect"

        return self.async_show_form(
            step_id="reconfigure",
            data_schema=self._auth_schema(account),
            errors=errors,
        )
