"""Constants for the OKP Cloud vacuum integration."""

from __future__ import annotations

from typing import TYPE_CHECKING

from homeassistant.const import Platform

if TYPE_CHECKING:
    from homeassistant.config_entries import ConfigEntry
    from homeassistant.core import HomeAssistant

DOMAIN = "okp_cloud"
PLATFORMS = [
    Platform.VACUUM,
    Platform.SENSOR,
    Platform.CAMERA,
    Platform.SELECT,
    Platform.SWITCH,
    Platform.BUTTON,
]

CONF_ACCOUNT = "account"
CONF_PASSWORD = "password"
# v1.3.3: options key for the realtime push channel.
# v1.4.6: default off. The vendor cloud allows only one "app" session per
# user: opening the OKP phone app tears the socket down and every later
# handshake fails with "406 Authentication Failed" until the app is gone,
# and the app login also invalidates the OKP token chain (4001). Defaulting
# to polling keeps every install safe; the toggle remains opt-in.
# v1.5.5: default ON. The v1.4.6 reasoning was only half right: the app is
# what invalidates the session, not the socket, and a session that is never
# used goes stale by itself. Official docs (CoolKit 开发文档_v2 -> AT 和 RT
# 说明) state that every login into the same appid refreshes the access token
# and "让前面登录的用户 access token 失效" - and a session destroyed that way
# takes its refresh token with it, so there is nothing to renew. A live
# long-lived connection is what keeps our session *in use*: measured
# 2026-11-03, socket up 4h+ with zero renewals, zero reconnects and zero
# auth failures. Polling alone cannot hold a session the cloud considers
# idle. See docs/multi-client-limit.md.
CONF_REALTIME = "realtime"
CONF_REALTIME_DEFAULT = True

# okplife REST API
API_BASE = "https://api-cn.okplife.com"
API_BASE_ALT = "https://api.okplife.com"
ENDPOINT_LOGIN = "/v5/client/login-with-password"
ENDPOINT_HOME_LIST = "/v2/home/list"
ENDPOINT_DEVICE_LIST = "/v9/home/device-list"
ENDPOINT_DEVICE_DETAIL = "/v5/home/device-detail-info"
# v1.2.0: the v3.4.0 app exchanges the OKP access token for CoolKit
# credentials via GET /v1/coolkit/get-user-info (refresh-access-token is no
# longer called by the app and may be retired server-side).
ENDPOINT_CK_USER_INFO = "/v1/coolkit/get-user-info"

# CoolKit (thing cloud) API
CK_BASE = "https://cn-apia.coolkit.cn"
CK_ENDPOINT_THING = "/v2/device/thing"
# v1.2.1: write path is /v2/device/thing/status (CoolKit v2 "set device
# status"), body {"type":1,"id":<deviceid>,"params":{...}}. The previous
# "/v2/device/thing/update" does not exist on the gateway and answers
# {"error":403,"msg":"api not found"}, which killed every control call.
CK_ENDPOINT_THING_UPDATE = "/v2/device/thing/status"
CK_ENDPOINT_SWEEP_HISTORY = "/v2/device/sweep-robot-cleanning-history"
CK_ENDPOINT_SWEEP_MAP = "/v2/device/sweep-robot-cleanning-map"
CK_ENDPOINT_OTA_QUERY = "/v2/device/ota/query"
# v1.2.2: CoolKit's own session renewal. Body {"rt": <coolkit_rt>}; returns a
# fresh at/rt pair. This is the only renewal path that does not depend on the
# OKP access token, which expires after a few hours and has no refresh
# endpoint on the okplife side.
CK_ENDPOINT_USER_REFRESH = "/v2/user/refresh"
# v1.5.1: undocumented release endpoint, tried only on the recovery path.
CK_ENDPOINT_USER_LOGOUT = "/v2/user/logout"
CK_APP_ID = "fv3LFoaAO65cb5bfaKw6okoHzBVpVX1z"  # x-ck-appid (OKP app)
CK_DOMAIN = "douban"  # domain-name header seen in the OKP app capture

# v1.2.9: on-demand session renewal service. Lets the user (and the release
# verification) force the CoolKit ``rt`` path without waiting for the access
# token to expire, which is the only way to prove the session is independent
# of the phone app.
SERVICE_REFRESH_SESSION = "refresh_session"


SERVICE_SET_TIMER = "set_timer"

# v1.6.0: re-scan the account for devices without a password. Adding a robot
# in the app used to require a full reconfigure (password); this service
# re-reads the device list with the tokens already held and reloads the entry.
SERVICE_RESCAN_DEVICES = "rescan_devices"

# dp keys that identify a robot vacuum in a CoolKit thing-list entry. Used by
# the rescan fallback path, where the account's full CoolKit thing list is the
# source (it needs no OKP login token) but contains every device brand/type,
# not just robots.
ROBOT_DP_HINTS = (
    "workState",
    "sweep",
    "cleaningArea",
    "startUpload",
    "endUpload",
    "carpetBooster",
    "uiActive",
)

# v1.4.2: manual remote (the app's joystick). The capture shows the app
# writing the ``move`` dp while a direction button is *held* and writing 4 when
# it is released -- press/release, not a single "drive N centimetres" command.
# Values 0..3 are the four directions; the mapping below follows the vendor's
# ordering (0 forward, 1 back, 2 left, 3 right) and is *not* verified on the
# unit yet, so the service also accepts a raw ``value`` for a one-off test.
# v1.7.4: "return to dock". Until now the vacuum entity only wrote
# ``sweep: 0``, which on this hardware is plain "stop": the robot halts where
# it is instead of driving back to the dock, so the HA button behaved exactly
# like Stop. A robot that does expose a dedicated recharge dp gets that dp
# instead; the sweep fallback stays for units that do not.
# The candidate list is ordered: the first key actually present in the
# device's own dp payload wins. It is a lookup table, not a guess - a key that
# the robot never reports is never written.
RECHARGE_DP_KEYS = (
    "charge",
    "chargeSwitch",
    "switchCharge",
    "switch_charge",
    "goCharge",
    "gotoCharge",
    "backCharge",
    "recharge",
)
# v1.7.7: units that report no recharge dp still take the protocol's own
# recharge dp. Reverse-engineering the OKP app (com.yunshi.okp 3.4.8) settles
# what that is: CommandSendImpl.publishSwitchCharge() publishes dp id 3 with
# value true - Tuya's switch_charge, the robot's native dp numbering - and
# switchReturnCharge() sends exactly that unless the robot is already docking
# (then it pauses instead). The payload the cloud hands us never contains a key
# spelled that way, because CoolKit only mirrors dps the robot has reported at
# least once. Names therefore come from the protocol: CoolKit camelCases Tuya's
# snake_case keys (carpetBooster, cleaningArea, startUpload), so switchCharge is
# tried before the raw Tuya spelling. A wrong candidate costs nothing - the
# gateway refuses an unknown dp name instead of applying it.
RECHARGE_WRITE_CANDIDATES = (
    {"switchCharge": True},
    {"switch_charge": True},
    {"charge": True},
    {"chargeSwitch": True},
)

SERVICE_SET_DP = "set_dp"

# v1.7.5: dump the vendor's own device spec. The OKP app does not hard-code
# what a robot can do - it reads the device's "pid_func_configs" table from
# device-detail-info and builds its panels from that. The table is the only
# authoritative source for a dp's value range (which mode index is "chargego",
# whether a recharge dp exists at all), so exposing it beats guessing from dp
# names that happen to show up in a status payload.
SERVICE_DEVICE_DETAIL = "device_detail"


def recharge_dp_key(params: dict) -> str | None:
    """The recharge dp this device actually reports, if any."""
    if not isinstance(params, dict):
        return None
    for key in RECHARGE_DP_KEYS:
        if key in params:
            return key
    return None


def recharge_dp_value(current) -> object:
    """The "go charge" value for a recharge dp, in the dp's own type.

    CoolKit dps mix booleans and small integers, and a value of the wrong type
    is rejected by the gateway before the robot ever sees it - so mirror what
    the device reports: a boolean dp gets ``True``, anything else gets ``1``.
    """
    if isinstance(current, bool):
        return True
    if isinstance(current, str) and current.strip().lower() in ("true", "false"):
        return "true"
    return 1


SERVICE_MOVE = "move"
MOVE_DP = "move"
MOVE_RELEASE_VALUE = 4
MOVE_DIRECTIONS = {
    "forward": 0,
    "backward": 1,
    "left": 2,
    "right": 3,
}
MOVE_STOP = "stop"
MOVE_DEFAULT_DURATION = 0.4
# A held direction is released by the caller. If that never happens (card
# closed, script killed, HA restarting) the watchdog releases it, otherwise the
# robot would keep driving until it hits something.
MOVE_HOLD_MAX_SECONDS = 10.0
MOVE_WATCHDOG_GRACE = 2.0

# v1.3.0: dps that the v3.4.0 app capture showed as user-facing settings
# rather than raw diagnostics. Their names come from the vendor's own
# device-detail-info "pid_func_configs" table for this model:
#   dp31          -> func "carpet_detection_switch"  (地毯检测)
#   carpetBooster -> func "carpet_booster_switch"    (地毯增压)
#   call          -> func-less dp: writing 1 makes the robot beep ("查找机器人")
CARPET_DETECTION_DP = "dp31"
CALL_DP = "call"
CARPET_DETECTION_REQUIRES_DP = "dp31"

# v1.3.3: realtime push channel (the v3.4.0 app keeps a websocket open
# instead of polling). Read from the app capture: dispatch/app hands out the
# regional node, the socket lives at /api/ws, and the handshake is a
# "userOnline" frame answered with {"error":0,"config":{"hbInterval":145}}.
WS_DISPATCH_URL = "https://cn-dispa.coolkit.cn/dispatch/app"
WS_DISPATCH_URL_TEMPLATE = "https://{region}-dispa.coolkit.{suffix}/dispatch/app"
WS_PATH = "/api/ws"
WS_USER_VERSION = 8
WS_HB_INTERVAL_FALLBACK = 145
WS_HANDSHAKE_TIMEOUT = 15
# Reconnect backoff, in seconds, indexed by consecutive failures. The last
# value repeats. A socket that stayed up for more than two minutes resets the
# index, so a nightly router reboot does not leave a 5-minute gap behind.
WS_RECONNECT_DELAYS = (0, 5, 15, 30, 60, 120, 300)
# After replacing the token we close the old socket ourselves; the cloud needs
# a moment to release that session, so the next handshake waits this long.
WS_RECONNECT_GRACE = 3
# A failure that lands inside this window after a self-initiated reconnect is
# the tail of that handover, not an outage - log it at debug instead of warning.
WS_CHURN_WINDOW = 90
# How often the supervisor task wakes up to honour a reconnect request and to
# check for a silent socket. Kept short: aiohttp's own receive timeout proved
# unreliable here, so nothing may depend on it.
WS_FLAG_POLL = 5
# v1.5.3: how long before access-token expiry the realtime socket hands the
# session back to the poll (which owns renewal). Long enough that the poll's
# next cycle renews comfortably, short enough not to waste a valid session.
WS_HANDOVER_SECONDS = 900
# How long to wait after a handover before re-registering, so the poll has
# finished its renewal (one poll cycle is plenty).
WS_HANDOVER_RETRY = 300
# How long the socket may keep replacing the poll with pushes before a real
# HTTP read is forced in. The poll is still the only thing that renews the
# token, refreshes the map and probes for firmware, so it must not starve.
PUSH_POLL_GUARD_SECONDS = 900

# Map refresh
MAP_REFRESH_MINUTES = 30
MAP_HISTORY_NUM = 3
# History endpoint is lightweight; probe it at most every 5 minutes.
MAP_CHECK_SECONDS = 300
# OTA availability check (POST /v2/device/ota/query) is light but has no
# user-visible urgency; probe it at most once per hour.
OTA_CHECK_SECONDS = 3600
# After a failed token renewal, space retries out instead of hammering the
# cloud on every poll cycle. Kept close to the poll interval (180 s): the
# renewal call is already throttled by REFRESH_MIN_INTERVAL, and a long
# cooldown here delays the reauth prompt for no benefit.
RELOGIN_COOLDOWN_SECONDS = 300
# Minimum gap between two token-refresh attempts (protects the cloud from a
# refresh storm when it is unreachable). Poll interval is 180 s, so this only
# suppresses back-to-back attempts from control calls.
REFRESH_MIN_INTERVAL = 120
# Number of consecutive failed poll cycles before the integration raises the
# "re-authentication required" repair issue. A single transient 4001 (the
# cloud answers it while another client holds the session) used to pop the
# prompt immediately, which looked like a random error banner.
REAUTH_AFTER_FAILURES = 3
# v1.4.7: gap between retries when the *first* refresh after a setup/reload
# failed. Home Assistant does not schedule the interval refresh when
# async_config_entry_first_refresh() raises, so without an explicit retry the
# coordinator stopped polling for good - the failure counter stayed at 1, the
# reauth prompt never appeared and every entity froze on its last value.
SETUP_RETRY_SECONDS = 120
# v1.2.11: how long to assume a freshly issued CoolKit access token lives when
# the renewal response does not say. The gateway's documented policy is a
# 30-day access token ("Access Token expires in 30 days... you can use Refresh
# Token to refresh to obtain Access Token instead of logging in again", CoolKit
# v2 API docs; third-party long-running clients renew every 28 days), and the
# first authentication of this account indeed returned exactly 30 days.
#
# This value doubles as the tolerated Home Assistant downtime: the entry keeps
# the token and its expiry on disk, so after a restart the integration only
# needs a token that is still alive. Assuming 1 hour (v1.2.10) meant a downtime
# of over an hour forced a manual reauthentication; 25 days leaves a 5-day
# safety margin under the documented 30 without wasting renewals.
AT_LIFETIME_FALLBACK_SECONDS = 25 * 24 * 3600

# Signing
SIGN_CLIENT_ID = "971d3d280f96"
SIGN_KEY = "okp0be4d645f610f19dc7418c7f473cc"

# Fixed request headers for okplife API
OKP_HEADERS = {
    "app": "okp",
    "client-product": "2",
    "language": "zh-CN",
    "country-id": "37",
    "sup": "4",
    "versionname": "v3.4.0",
    "versioncode": "34000",
    "clienttype": "android",
    "user-agent": "okhttp/4.10.0",
    "timezone": "Asia/Shanghai",
    "system-sdk-version": "32",
}

# Polling
# 3-minute polling: keeps the cloud session usage low. OKP cloud treats a
# same-account client as the only active session, so heavy polling from the
# integration must stay minimal to avoid interfering with the phone app.
DEFAULT_SCAN_INTERVAL = 180
COORD_DATA = "data"

# Vacuum fan speeds (wind power gear)
FAN_QUIET = "quiet"
FAN_STANDARD = "standard"
FAN_STRONG = "strong"
FAN_SPEED_LIST = [FAN_QUIET, FAN_STANDARD, FAN_STRONG]

# Clean modes.
#
# v1.4.10: the select entity shows Chinese labels; the codes above stay in
# the English form because they are the values the state machine, the
# diagnostic sensors (sensor.*_clean_mode) and existing automations use.
# MODE_TO_VALUE / VALUE_TO_MODE stay keyed by the *code*; the select works
# with labels through MODE_LABELS below.
MODE_SMART = "smart"
MODE_RANDOM = "random"
MODE_WALL_FOLLOW = "wall_follow"
MODE_SPIRAL = "spiral"
MODE_LIST = [MODE_SMART, MODE_RANDOM, MODE_WALL_FOLLOW, MODE_SPIRAL]

# Mode <-> CoolKit dp mapping (shared by vacuum platform and sensors)
MODE_TO_VALUE = {MODE_SMART: 0, MODE_RANDOM: 1, MODE_WALL_FOLLOW: 2, MODE_SPIRAL: 3}
VALUE_TO_MODE = {v: k for k, v in MODE_TO_VALUE.items()}

# Code -> Chinese label, for the select entity only. The scheduler exposes
# the same labels as its "mode" hint (see sensor.py), mapping back here.
MODE_LABELS = {
    MODE_SMART: "智能",
    MODE_RANDOM: "随机",
    MODE_WALL_FOLLOW: "沿边",
    MODE_SPIRAL: "螺旋",
}
MODE_LABEL_LIST = [MODE_LABELS[m] for m in MODE_LIST]
MODE_LABEL_TO_CODE = {label: code for code, label in MODE_LABELS.items()}
MODE_LABEL_TO_VALUE = {MODE_LABELS[code]: value for code, value in MODE_TO_VALUE.items()}
VALUE_TO_MODE_LABEL = {value: MODE_LABELS[code] for value, code in VALUE_TO_MODE.items()}

# Per-model dp semantics (verified on K5 Ultra). Other models may differ;
# extend this table as devices are tested. The sensor/select/switch platforms
# only create entities whose dp key is present in the device's thing payload.
# sensor key -> required CoolKit dp key
SENSOR_DP_REQUIREMENTS = {
    "work_state": "wstate",
    "clean_mode": "mode",
    "fault_code": "fault",
    "rssi": "rssi",
    "firmware_version": "fwVersion",
    "cleaning_area": "cleaningArea",
    "cleaning_times": "cleaningTimes",
    "carpet_booster": "carpetBooster",
    "battery": "power",
    "dp31": "dp31",
    "last_clean_start": "startUpload",
    "last_clean_end": "endUpload",
    "ui_active": "uiActive",
    "call": "call",
    "timers": "timers",
    "timers_total": "timers",
    # v1.2.0: additional dps observed in the v3.4.0 app capture on K5 Ultra
    # (move = movement state, version = device/software version counter).
    "move": "move",
    "version": "version",
}
# select / switch platforms
SELECT_REQUIRES_DP = "mode"
SWITCH_REQUIRES_DP = "carpetBooster"


def supports_return_home(params: dict) -> bool:
    """Whether the entity should advertise RETURN_HOME.

    v1.7.6 withdrew the flag because this robot's spec table lists no recharge
    function at all. v1.7.7 restores it: the app does send one (dp 3,
    ``switch_charge``, value true - see ``RECHARGE_WRITE_CANDIDATES``), so the
    capability exists and only its dp name was missing. The spec table is a
    whitelist of the panels the app draws, not a list of every dp the firmware
    honours.
    """
    return True


def recharge_command(params: dict) -> dict | None:
    """The dp write that sends this device to its dock, or None.

    None means the unit reports no recharge dp at all, so the only thing the
    cloud protocol offers is stopping - the caller decides whether to do that.
    """
    key = recharge_dp_key(params)
    if key is None:
        return None
    return {key: recharge_dp_value(params.get(key))}


def recharge_commands(params: dict) -> tuple[dict, ...]:
    """Every dp write worth trying to dock this robot, most likely first.

    A dp the device actually reports wins outright - it is the exact name and
    type the cloud already knows. Otherwise the protocol candidates are tried
    in order, and the caller stops at the first write the cloud accepts.
    """
    command = recharge_command(params)
    if command is not None:
        return (command,)
    return RECHARGE_WRITE_CANDIDATES


def persisted_token_fields(api) -> dict:
    """The *complete* set of token fields to write into the config entry.

    v1.5.0: this exists because writing a subset is how a session dies on
    restart. ``async_step_reauth`` used to hand-pick a few keys, so the entry
    ended up holding an ``at`` with no expiry and no refresh timestamp ("half
    a token pair"): it worked until the next restart, then the restored
    session was rejected by the cloud with ``401 cannot found access token
    info``. Every writer - the coordinator after a poll, the reauth flow and
    the silent rt recovery - now goes through here, so the stored shape can
    never depend on which code path happened to save it last.
    """
    return {
        "coolkit_at": api.coolkit_at,
        "coolkit_at_expire": api.coolkit_at_expire,
        "coolkit_at_expire_inferred": api.at_expire_inferred,
        "coolkit_at_lifetime": api.at_lifetime,
        "coolkit_rt": api.coolkit_rt,
        "coolkit_rt_issued_at": api.coolkit_rt_issued_at or None,
        "coolkit_rt_rejected_at": api.coolkit_rt_rejected_at or None,
        "coolkit_rt_reject_count": api.coolkit_rt_reject_count,
        "coolkit_apikey": api.coolkit_apikey,
        "coolkit_region": api.coolkit_region,
        # v1.5.1: provenance, so a post-mortem is answerable without guessing.
        # ``coolkit_session_origin`` says which code path produced the *current*
        # session ("reauth-password" = it cost the app its login,
        # "rt-renewal" = it came from the refresh token and touched nobody),
        # and ``coolkit_session_started_at`` says when that session began.
        "coolkit_session_origin": api.session_origin,
        "coolkit_session_started_at": api.session_started_at or None,
    }


# v1.5.5: the OKP app id is a *brand* app id. CoolKit's official docs limit a
# session to "同一个帐号在同一个应用下", which means accounts shared with a
# different appid are not torn down by opening the phone app - that is the only
# documented way to have the app and this integration online at the same time.
# This integration therefore accepts an optional appid (and the account's own
# CoolKit apikey, which belongs to the account and is not app-specific) so a
# user who has a second CoolKit-branded app can point the integration at it.
# Nothing is enabled by default: an empty value keeps the exact OKP behaviour
# every existing install already has.
CONF_COOLKIT_APPID = "coolkit_appid"
CONF_SHARE_ACCOUNT = "share_account"
CONF_SHARE_PASSWORD = "share_password"


def entity_scope(hass: HomeAssistant | None, entry: ConfigEntry | None) -> str:
    """Suffix that makes entity ids unique *per config entry* (v1.6.2).

    Why this exists: a device lives in the cloud once, but it may legitimately
    appear in several entries - the primary account plus a shared account
    (v1.5.5), or an old entry kept next to a new one while the user migrates
    platforms. Entity unique_ids used to be built from the CoolKit device id
    alone, so the second entry's entities were all rejected by Home Assistant
    with "does not generate unique IDs" and the devices silently never showed
    up in the second account.

    The first entry keeps the historical ids (empty suffix), so existing
    installs and every automation/entity id built on them are untouched. Any
    further entry appends a short stable slice of its own entry_id.

    v1.6.5: ``hass`` is passed in explicitly. The v1.6.2 signature read it from
    ``entry.hass`` - an attribute ConfigEntry does not have (Home Assistant
    only ever passes hass as a *method argument*), so the lookup silently
    returned None and this function answered "" for *every* entry. The fix was
    dead on arrival: both accounts kept producing the same unique_ids, HA kept
    dropping the second set, and the shared account still showed no devices.
    """
    if hass is None or entry is None:
        return ""
    entries = [
        e for e in hass.config_entries.async_entries(DOMAIN) if e.domain == DOMAIN
    ]
    # created_at is a datetime on current HA, but it was absent (and is still
    # absent on hand-built entries) before 2022.7 - normalise to a float so a
    # mixed list never raises "TypeError: '<' not supported".
    def _created(e: ConfigEntry) -> float:
        value = getattr(e, "created_at", None)
        if isinstance(value, (int, float)):
            return float(value)
        if value is not None and hasattr(value, "timestamp"):
            return float(value.timestamp())
        return 0.0

    ordered = sorted(entries, key=lambda e: (_created(e), e.entry_id))
    if not ordered or ordered[0].entry_id == entry.entry_id:
        return ""
    return f"_{entry.entry_id[-6:]}"


def coolkit_app_id(entry_data: dict) -> str:
    """The appid to send as ``x-ck-appid`` for this entry.

    Falls back to the OKP app id, so entries created before v1.5.5 - which do
    not carry the key at all - behave exactly as before. The WS handshake and
    every CoolKit REST call read this, because mixing appids inside one
    session is answered with 401 and would look like a dead session.
    """
    value = (entry_data or {}).get(CONF_COOLKIT_APPID) or ""
    return value.strip() or CK_APP_ID

# v1.3.0: enable/disable one device-side schedule (the ``timers`` dp) without
# touching the others. The app does the same thing: it rewrites the whole
# ``timers`` array with a single entry's ``enabled`` flag flipped.
