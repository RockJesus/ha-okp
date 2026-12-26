"""OKP cloud API client (async, aiohttp)."""
from __future__ import annotations

import hashlib
import json
import logging
import random
import string
import time
import uuid
from typing import Any

import aiohttp

from .const import (
    API_BASE,
    AT_LIFETIME_FALLBACK_SECONDS,
    CK_APP_ID,
    CK_BASE,
    CK_DOMAIN,
    CK_ENDPOINT_OTA_QUERY,
    CK_ENDPOINT_SWEEP_HISTORY,
    CK_ENDPOINT_SWEEP_MAP,
    CK_ENDPOINT_THING,
    CK_ENDPOINT_USER_LOGOUT,
    CK_ENDPOINT_USER_REFRESH,
    ENDPOINT_CK_USER_INFO,
    ENDPOINT_DEVICE_DETAIL,
    ENDPOINT_DEVICE_LIST,
    ENDPOINT_HOME_LIST,
    ENDPOINT_LOGIN,
    OKP_HEADERS,
    REFRESH_MIN_INTERVAL,
    SIGN_CLIENT_ID,
    SIGN_KEY,
    WS_DISPATCH_URL,
    WS_DISPATCH_URL_TEMPLATE,
    WS_HANDSHAKE_TIMEOUT,
    WS_PATH,
    WS_USER_VERSION,
)

_LOGGER = logging.getLogger(__name__)


class OkpApiError(Exception):
    """Raised when the OKP API returns an error."""


class OkpAuthError(OkpApiError):
    """Raised when login / authentication fails."""


class OkpRefreshThrottled(OkpApiError):
    """Raised when a token refresh is skipped because one was just attempted.

    Deliberately *not* an auth failure: nothing about the credentials was
    rejected, the integration simply refuses to hammer the cloud. Treating it
    as an auth failure made the log read "auth failed (5/3)" twice in a row
    and pushed the reauth prompt out for no reason.
    """


def _md5(text: str) -> str:
    return hashlib.md5(text.encode("utf-8")).hexdigest()


def _parse_expire(data: dict[str, Any]) -> int:
    """Read the access-token expiry out of a CoolKit user-info response.

    The field name differs between deployments (``at_expire_at``,
    ``atExpiredTime``, ``expireAt``) and some report milliseconds. Getting this
    wrong is not cosmetic: without a known expiry the integration falls back to
    a fixed refresh interval, and if it refreshes *after* the token died the
    renewal request is rejected - the token in the Authorization header has to
    still be known to the gateway.
    """
    for key in ("at_expire_at", "atExpiredTime", "at_expired_at", "expireAt"):
        raw = data.get(key)
        if not raw:
            continue
        try:
            value = int(raw)
        except (TypeError, ValueError):
            continue
        if value > 10**11:  # milliseconds -> seconds
            value //= 1000
        return value
    return 0


class OkpApi:
    """Client for the OKP (Lefant/ThingClips) cloud."""

    def __init__(self, session: aiohttp.ClientSession) -> None:
        self._session = session
        self._uuid = uuid.uuid4().hex[:16]
        self.access_token: str | None = None
        self.user_id: str | None = None
        self.coolkit_at: str | None = None
        self.coolkit_rt: str | None = None
        self.coolkit_apikey: str | None = None
        self.coolkit_at_expire: int = 0
        self.coolkit_region: str | None = None
        # v1.5.5: which appid this entry speaks as. Defaults to the OKP
        # app id, so behaviour is unchanged unless the user configured a
        # second CoolKit-branded app (see const.coolkit_app_id).
        self.coolkit_appid: str = CK_APP_ID
        self.coolkit_refreshed_at: float = 0.0
        # Cooldown for refresh *attempts*: after a failed refresh (network or
        # auth), do not retry the OKP refresh endpoint more often than this
        # to stay below the cloud's risk-control radar.
        self._last_refresh_try: float = 0.0
        # How the current CoolKit session was last obtained / renewed. Surfaced
        # to the user by the session diagnostic sensor: "rt" means the session
        # renews itself and does not care about the phone app, "okplife" means
        # it still depends on the OKP login token (which the app kicks out).
        self.session_source: str = "none"
        # Last CoolKit refresh-token failure, kept for the diagnostic sensor.
        self.last_rt_error: str | None = None
        # v1.7.8: True only when every stored credential was answered 401 by the
        # refresh endpoint, i.e. the session was revoked upstream. Drives the
        # full-weight failure count that brings up the reauth prompt.
        self.session_revoked: bool = False
        # v1.4.11: when the current refresh token was last issued by the
        # cloud, and when the cloud last rejected one outright. The CoolKit
        # cloud rotates rt on renewal and invalidates the previous one, so
        # "the session died" is usually answered by these two timestamps plus
        # the renewal log - which client took the session and when.
        self.coolkit_rt_issued_at: float = 0.0
        self.coolkit_rt_rejected_at: float = 0.0
        self.coolkit_rt_reject_count: int = 0
        # v1.5.1: provenance of the session, persisted with the tokens.
        # ``session_origin`` is the code path that produced the current
        # session, ``session_started_at`` when it started. Together with
        # ``coolkit_rt_issued_at`` this answers "did the app take the session,
        # or did the integration lose it?" without touching the app.
        self.session_origin: str = "none"
        self.session_started_at: float = 0.0
        # v1.5.3: set by the realtime socket while it holds the account's
        # single online session, together with the token it registered with.
        # Renewing while that socket is open is what used to kill the
        # integration: ``refresh`` rotates the token, the socket is left
        # holding a token the cloud no longer honours, it reconnects, its
        # ``userOnline`` invalidates *that* token, the poll gets 401 and asks
        # for another refresh - a loop that ends with the whole session
        # revoked ("cannot found access token info"). While this is set the
        # socket's token is authoritative and no renewal is attempted here.
        self.session_socket_at: str | None = None
        # v1.5.4: verdict of every candidate tried by the last renewal, e.g.
        # ["refresh token -> ok"] or
        # ["refresh token -> 401: cannot found access token info", ...].
        # Surfaced by refresh_session so "the rt is dead" can be told apart
        # from "the rt was never reached".
        self.last_refresh_attempts: list[str] = []
        # Only warn once per process when okplife hands out at-only credentials.
        self._warned_no_rt: bool = False
        # Set when CoolKit rejected the access token. The token itself is kept
        # (see _mark_at_rejected) - only the "still valid" belief is dropped.
        self.at_rejected: bool = False
        # v1.2.10: field names returned by the last renewal response. The
        # gateway omits the expiry in some deployments, and guessing wrong
        # means renewing too late. Exposed by the diagnostic sensor / service.
        self.last_refresh_fields: list[str] = []
        # True when coolkit_at_expire was inferred locally instead of read
        # from the cloud response.
        self.at_expire_inferred: bool = False
        # How long a freshly issued access token is assumed to live. Updated
        # whenever the cloud actually tells us (see refresh_coolkit_token);
        # otherwise the documented 30-day policy minus a safety margin.
        self.at_lifetime: int = AT_LIFETIME_FALLBACK_SECONDS

    # -- low level helpers ------------------------------------------------

    @property
    def session(self) -> aiohttp.ClientSession:
        """The shared aiohttp session (the realtime socket uses it too)."""
        return self._session

    def _headers(self, auth: bool = False) -> dict[str, str]:
        ts = str(int(time.time() * 1000))
        sign = _md5(f"client-id={SIGN_CLIENT_ID}&timestamp={ts}&key={SIGN_KEY}")
        headers = {
            **OKP_HEADERS,
            "client-id": SIGN_CLIENT_ID,
            "timestamp": ts,
            "sign": sign,
            "uuid": self._uuid,
            "content-type": "application/x-www-form-urlencoded",
        }
        if auth and self.access_token and self.user_id:
            headers["user-id"] = self.user_id
            headers["access-token"] = self.access_token
        return headers

    async def _request(self, url: str, payload: dict | None, auth: bool = False) -> dict:
        headers = self._headers(auth)
        data = payload or None  # dict -> urlencoded by aiohttp (form content-type)
        try:
            async with self._session.post(
                url, data=data, headers=headers, timeout=aiohttp.ClientTimeout(total=20)
            ) as resp:
                body = await resp.json(content_type=None)
        except aiohttp.ClientError as err:
            raise OkpApiError(f"network error: {err}") from err
        except ValueError as err:
            raise OkpApiError(f"bad response from {url}: {err}") from err
        if isinstance(body, dict) and body.get("status") not in (None, 200):
            code = body.get("status")
            msg = body.get("message") or body.get("msg") or "unknown"
            # 4001 = "请先登录" (access token expired/invalid) -> treat as auth
            # error so the coordinator re-logins instead of getting stuck.
            if code in (4001, 40003, 401, 403):
                raise OkpAuthError(f"{code}: {msg}")
            raise OkpApiError(f"{code}: {msg}")
        return body

    async def _get(self, url: str, auth: bool = False) -> dict:
        headers = self._headers(auth)
        try:
            async with self._session.get(url, headers=headers, timeout=aiohttp.ClientTimeout(total=20)) as resp:
                body = await resp.json(content_type=None)
        except aiohttp.ClientError as err:
            raise OkpApiError(f"network error: {err}") from err
        except ValueError as err:
            raise OkpApiError(f"bad response from {url}: {err}") from err
        if isinstance(body, dict) and body.get("status") not in (None, 200):
            code = body.get("status")
            msg = body.get("message") or body.get("msg") or "unknown"
            if code in (4001, 40003, 401, 403):
                raise OkpAuthError(f"{code}: {msg}")
            raise OkpApiError(f"{code}: {msg}")
        return body

    # -- auth -------------------------------------------------------------

    async def login(self, account: str, password: str) -> dict:
        """Login with password and store tokens. Returns device/user data."""
        body = await self._request(
            f"{API_BASE}{ENDPOINT_LOGIN}",
            {"password": password, "account": account},
        )
        data = body.get("data") or {}
        self.access_token = data.get("access_token")
        self.user_id = data.get("user_id")
        if not self.access_token:
            raise OkpAuthError("login succeeded but no access_token returned")
        if self.user_id is not None:
            self.user_id = str(self.user_id)
        return data

    async def get_homes(self) -> list[dict]:
        """Return every home under the account (v1.2.0: multi-home scan)."""
        body = await self._request(f"{API_BASE}{ENDPOINT_HOME_LIST}", None, auth=True)
        homes = body.get("data")
        if isinstance(homes, dict):
            homes = homes.get("list") or []
        return homes or []

    async def get_devices(self, home_id: str) -> list[dict]:
        body = await self._request(
            f"{API_BASE}{ENDPOINT_DEVICE_LIST}", {"home_id": home_id}, auth=True
        )
        devices = body.get("data")
        if isinstance(devices, dict):
            devices = devices.get("list") or []
        return devices or []

    async def get_device_detail(self, home_id: str, device_id: str) -> dict:
        body = await self._request(
            f"{API_BASE}{ENDPOINT_DEVICE_DETAIL}",
            {"home_id": home_id, "home_device_id": device_id},
            auth=True,
        )
        return body.get("data") or {}

    # -- CoolKit -----------------------------------------------------------

    def _mark_at_rejected(self) -> None:
        """Note that CoolKit rejected the access token, without dropping it.

        The value is deliberately kept: the refresh endpoint takes it in the
        Authorization header, so throwing it away is what turned a renewable
        session into one that needed a manual reauth. Only the expiry hint and
        the "valid" flag are cleared.
        """
        self.at_rejected = True
        self.coolkit_at_expire = 0

    async def refresh_coolkit_token(self) -> None:
        self._last_refresh_try = time.time()
        # v1.2.0: the app obtains CoolKit credentials from
        # GET /v1/coolkit/get-user-info (same signed headers as every other
        # okplife call). The old refresh-access-token endpoint is no longer
        # called by the v3.4.0 app and may be retired server-side.
        body = await self._get(f"{API_BASE}{ENDPOINT_CK_USER_INFO}", auth=True)
        data = body.get("data") or {}
        at = data.get("at")
        if not at:
            raise OkpApiError("no coolkit at returned")
        self.coolkit_at = at
        # Never drop a refresh token we already hold just because this response
        # omits it: some deployments return it only on the first call, and
        # overwriting with None turned the session back into an
        # okplife-dependent one (i.e. one the phone app can kick out).
        new_rt = data.get("rt")
        if new_rt:
            if new_rt != self.coolkit_rt:
                self.coolkit_rt_issued_at = time.time()
            self.coolkit_rt = new_rt
            self.last_rt_error = None
        self.coolkit_apikey = data.get("apikey") or self.coolkit_apikey
        self.coolkit_region = data.get("region") or self.coolkit_region
        self.coolkit_at_expire = _parse_expire(data)
        self.last_refresh_fields = sorted(str(k) for k in data.keys())
        self.at_expire_inferred = not bool(self.coolkit_at_expire)
        if self.coolkit_at_expire:
            # Remember the real lifetime for renewals that omit the field.
            self.at_lifetime = max(600, self.coolkit_at_expire - int(time.time()))
        self.coolkit_refreshed_at = time.time()
        self.at_rejected = False
        self.session_source = "okplife"
        # v1.5.1: this path renews through the OKP login token, i.e. it is the
        # path a password re-auth goes through. If no origin was recorded yet
        # (fresh process, legacy entry) this is the honest answer. An origin
        # that was already recorded - notably "reauth-password" - is kept, so
        # the provenance of the session survives the renewal cycles that
        # follow it.
        if self.session_origin in ("none", "unknown"):
            self.session_origin = "okplife"
            self.session_started_at = time.time()
        if not self.coolkit_rt:
            if not self._warned_no_rt:
                self._warned_no_rt = True
                _LOGGER.warning(
                    "OKP get-user-info returned no CoolKit refresh token; the "
                    "session will keep depending on the OKP login token, which "
                    "the phone app kicks out on every login. Re-authenticate "
                    "once while the app is closed to capture one"
                )

    async def refresh_coolkit_by_rt(self) -> bool:
        """Renew the CoolKit session with the CoolKit refresh token.

        This is the only renewal path that does not depend on the OKP access
        token: the OKP login token lives for a few hours, okplife exposes no
        refresh route for it, and every login into the phone app invalidates
        it. The CoolKit refresh token survives all of that (and HA restarts,
        because it is persisted in the config entry), so renewing with it is
        what keeps the integration and the phone app out of each other's way.

        Returns True when a new token was obtained, False when there is no
        refresh token to use (caller should fall back to okplife).
        """
        if not self.coolkit_rt:
            self.last_rt_error = "no refresh token stored in the config entry"
            return False
        self._last_refresh_try = time.time()
        # The gateway requires an Authorization header here, of the form
        # "Bearer <hex>"; without it every call fails with
        # 400 "authorization" is required. That is why renewal never worked
        # before: the error was swallowed at debug level and the integration
        # silently fell back to the okplife route every single time. Which hex
        # value the gateway accepts is undocumented - the access token is the
        # natural choice, but it is usually the thing that expired, so the
        # refresh token is tried as a second candidate.
        #
        # v1.7.8: the endpoint's error contract was measured directly, with
        # throwaway tokens, so the verdicts below are distinguishable:
        #   * no header                -> 400 "authorization" is required
        #   * header not matching the
        #     Bearer/sign pattern      -> 400 "authorization with value ... fails
        #                                  to match the required pattern"
        #   * well-formed but unknown  -> 401 "cannot found access token info"
        # So a 401 is a statement about the *token*, never about the header.
        # v1.5.4: the refresh token is tried *first*, without leaning on the
        # access token. Evidence that this is the right order: after a restart
        # (and after any app login) the cloud answers every call carrying the
        # old at with "401 cannot found access token info" - it rejects the
        # *header* before it ever looks at the rt in the body. Listing the at
        # candidate first therefore decided the outcome with a stale
        # credential and never gave a perfectly good rt a chance.
        # ``None`` (no Authorization header) used to be tried last "to learn
        # whether the gateway still requires one at all". v1.7.8 drops it: the
        # answer is known (it always does), and that probe could only overwrite
        # the real verdict with a 400 that reads like a missing header - which
        # is exactly how a revoked session kept being misreported as an
        # integration bug for days.
        candidates: list[tuple[str | None, str]] = [
            ("Bearer " + self.coolkit_rt, "refresh token"),
        ]
        if self.coolkit_at:
            candidates.append(("Bearer " + self.coolkit_at, "access token"))

        last_error: str | None = None
        # v1.7.8: every candidate that answered 401 carried a real credential
        # and the gateway still did not know it. When *all* of them say that,
        # the session itself was revoked upstream (a login elsewhere takes the
        # previous session and its refresh token with it) and no amount of
        # retrying will bring it back.
        unauthorized: dict[str, str] = {}
        # v1.5.4: keep every attempt's verdict. "rt also rejected" used to be
        # indistinguishable from "the request never reached the rt", and that
        # ambiguity is what kept sending the user to a password re-auth.
        self.last_refresh_attempts = []
        for auth_value, label in candidates:
            headers = {
                "x-ck-appid": self.coolkit_appid,
                "domain-name": CK_DOMAIN,
                "content-type": "application/json",
            }
            if auth_value:
                headers["authorization"] = auth_value
            try:
                async with self._session.post(
                    f"{CK_BASE}{CK_ENDPOINT_USER_REFRESH}",
                    json={"rt": self.coolkit_rt},
                    headers=headers,
                    timeout=aiohttp.ClientTimeout(total=20),
                ) as resp:
                    body = await resp.json(content_type=None)
            except aiohttp.ClientError as err:
                raise OkpApiError(f"coolkit refresh network error: {err}") from err
            except ValueError as err:
                raise OkpApiError(f"bad response from coolkit refresh: {err}") from err

            error = body.get("error")
            if not error:
                data = body.get("data") or {}
                at = data.get("at")
                if not at:
                    raise OkpApiError("coolkit refresh returned no at")
                self.coolkit_at = at
                if data.get("rt") and data["rt"] != self.coolkit_rt:
                    self.coolkit_rt_issued_at = time.time()
                self.coolkit_rt = data.get("rt") or self.coolkit_rt
                self.at_rejected = False
                self.last_refresh_fields = sorted(str(k) for k in data.keys())
                expire = _parse_expire(data)
                now = time.time()
                if expire:
                    self.coolkit_at_expire = expire
                    self.at_expire_inferred = False
                    # Learn the real lifetime so later renewals that omit the
                    # field are still timed correctly.
                    self.at_lifetime = max(600, expire - int(now))
                else:
                    # v1.2.11: this gateway answers with just at/rt and no
                    # expiry. The documented policy is a 30-day access token,
                    # so assume the known lifetime (25 days by default) rather
                    # than the 1-hour placeholder of v1.2.10 - that placeholder
                    # made every HA downtime longer than an hour need a manual
                    # reauthentication, while this one tolerates 25 days.
                    self.coolkit_at_expire = int(now) + self.at_lifetime
                    self.at_expire_inferred = True
                self.last_refresh_attempts.append(f"{label} -> ok")
                self.coolkit_refreshed_at = time.time()
                self.session_revoked = False
                self.session_source = "rt"
                if self.session_origin in ("none", "rt-renewal"):
                    self.session_origin = "rt-renewal"
                    self.session_started_at = time.time()
                self.last_rt_error = None
                _LOGGER.debug(
                    "OKP CoolKit token renewed via rt using the %s (expires %s)",
                    label,
                    self.coolkit_at_expire or "unknown",
                )
                return True

            msg = body.get("msg") or body.get("message") or "unknown"
            last_error = f"{error}: {msg}"
            self.last_refresh_attempts.append(f"{label} -> {last_error}")
            if error == 401:
                # Well-formed credential the gateway does not recognise. Record
                # it per candidate: only "every candidate says 401" proves the
                # session is gone, one 401 on a single candidate does not.
                unauthorized[label] = last_error
            if error in (400, 401):
                # The header was rejected or the token in it is unknown. That
                # says nothing about the refresh token itself, so try the next
                # candidate before drawing a conclusion.
                _LOGGER.debug(
                    "OKP refresh with the %s rejected (%s); trying next candidate",
                    label,
                    last_error,
                )
                continue
            break

        self.last_rt_error = last_error
        # v1.7.8: the refresh token is not cleared on a 401 (see below), but the
        # session is reported as revoked so the coordinator stops retrying at
        # half speed for days and asks for a password right away.
        self.session_revoked = bool(unauthorized) and len(unauthorized) == len(
            candidates
        )
        if self.session_revoked:
            _LOGGER.warning(
                "OKP CoolKit session revoked upstream: every stored credential "
                "was rejected (%s)",
                "; ".join(f"{k}: {v}" for k, v in unauthorized.items()),
            )
        if last_error and last_error.startswith(("402", "403")):
            # The cloud rejected the refresh token itself; stop retrying with
            # it. A 400/401 is kept (see above) - discarding the token over a
            # header problem would permanently give up the only session that
            # does not depend on the phone app.
            self.coolkit_rt_rejected_at = time.time()
            self.coolkit_rt_reject_count += 1
            self.coolkit_rt = None
        raise OkpApiError(f"coolkit refresh failed: {last_error}")

    async def logout_coolkit_token(self) -> bool:
        """Best effort: release this client's CoolKit session.

        v1.5.1. Used only on the recovery path, right before renewing with the
        refresh token. Observed behaviour of this cloud is that a session is
        replaced rather than shared: a new login (the app, a QR login) revokes
        the previous access token, and the revoked token is then answered with
        ``401 cannot found access token info``. Releasing our own token first
        turns "revoked by someone else" into "released by us", which the
        refresh route can act on.

        The endpoint is undocumented and may simply not exist for this
        account: any failure is logged at debug and reported as False. Nothing
        is cleared locally - the caller decides what happens next.
        """
        if not self.coolkit_at:
            return False
        headers = {
            "authorization": f"Bearer {self.coolkit_at}",
            "x-ck-appid": self.coolkit_appid,
            "domain-name": CK_DOMAIN,
            "content-type": "application/json",
        }
        try:
            async with self._session.post(
                f"{CK_BASE}{CK_ENDPOINT_USER_LOGOUT}",
                json={"at": self.coolkit_at},
                headers=headers,
                timeout=aiohttp.ClientTimeout(total=15),
            ) as resp:
                body = await resp.json(content_type=None)
        except (aiohttp.ClientError, ValueError) as err:
            _LOGGER.debug("OKP explicit logout unavailable: %s", err)
            return False
        if body.get("error"):
            _LOGGER.debug(
                "OKP explicit logout refused (%s: %s); continuing",
                body.get("error"),
                body.get("msg") or body.get("message") or "unknown",
            )
            return False
        return True

    async def ensure_coolkit_token(self) -> None:
        # Refresh when: no token, token within 5 min of expiry, or no expiry
        # metadata returned (some endpoints omit at_expire_at) and the token
        # is older than 12 hours. This is a safety net so a stale token never
        # keeps polling 401 forever.
        # No known expiry: refresh hourly. The renewal endpoint only accepts an
        # access token the gateway still knows, so waiting 12 hours (the old
        # value) risked refreshing only after the token had already died, which
        # turns a renewable session into a reauthentication prompt.
        stale = (
            not self.coolkit_refreshed_at
            or time.time() - self.coolkit_refreshed_at > 3600
        )
        # v1.5.3: the realtime socket owns the session. Renewing here would
        # rotate the token out from under it, which is the specific way this
        # integration lost its session (see session_socket_at). Skip renewal
        # entirely - the token still works, only its expiry bookkeeping has
        # gone stale, and the socket closes before it dies anyway.
        if self.session_socket_at and self.coolkit_at == self.session_socket_at:
            return
        if self.coolkit_at and not self.at_rejected and not (
            (self.coolkit_at_expire and time.time() >= self.coolkit_at_expire - 300)
            or (not self.coolkit_at_expire and stale)
        ):
            return
        # After the token was cleared (401/402) or is missing, a refresh
        # may fail transiently; throttle repeated attempts so a down OKP
        # network cannot cause a refresh storm against the cloud.
        if time.time() - self._last_refresh_try < REFRESH_MIN_INTERVAL:
            raise OkpRefreshThrottled("coolkit token refresh throttled (recent attempt)")
        # 1) Preferred: renew the CoolKit session with its own refresh token.
        #    Independent of the OKP access token, so it keeps working after
        #    the OKP token expires.
        # v1.4.9: while a refresh token is held, the rt route is the *only*
        # renewal path we try. A transient rt failure (network hiccup, cloud
        # 5xx) used to fall straight through to the okplife route; when the
        # phone app had already kicked the OKP access token, that fallback
        # raised OkpAuthError and pushed the user into a password re-auth -
        # which kicks the app session again, and the two sides kept
        # knocking each other out. Retrying rt next cycle instead keeps the
        # integration independent of the app while a refresh token exists.
        if self.coolkit_rt:
            try:
                if await self.refresh_coolkit_by_rt():
                    return
            except OkpApiError as err:
                if self.coolkit_rt is None:
                    # refresh_coolkit_by_rt only clears the token when the
                    # cloud rejected it (402/403): the session really is
                    # back to depending on the OKP login token.
                    _LOGGER.warning(
                        "OKP CoolKit refresh token rejected (%s); session "
                        "falls back to the OKP login token",
                        err,
                    )
                else:
                    # Token still held - the failure was transient. Retry on
                    # the next poll instead of masking it with the
                    # app-dependent okplife route.
                    #
                    # v1.8.0: except when it was not transient at all. A
                    # refresh that answers 401 for *every* stored credential is
                    # an authentication failure, and re-raising it as a plain
                    # OkpApiError kept it out of the coordinator's auth branch
                    # (the one that counts failures and asks HA to start the
                    # reauth flow). That is why the entities stayed "unknown"
                    # with the failure count frozen: every cycle failed on this
                    # exact line, typed as "not auth".
                    if self.session_revoked:
                        raise OkpAuthError(str(err)) from err
                    raise
        # 2) Fallback: ask okplife for a brand new CoolKit token. Needs a live
        #    OKP access token; raises OkpAuthError (-> reauth) when it is gone.
        await self.refresh_coolkit_token()

    @property
    def session_state(self) -> str:
        """Describe the session, for the diagnostic sensor.

        ``rt``      - a usable access token plus a refresh token: the session
                      renews itself and app logins no longer matter.
        ``okplife`` - only an access token, renewed through the OKP login
                      token, which every app login invalidates.
        ``stale``   - the access token is gone or was rejected. The refresh
                      token cannot get a new one on its own, because the
                      renewal endpoint requires a live access token in the
                      Authorization header - one reauthentication is needed.
        ``expired`` - no token at all.
        """
        if not self.coolkit_at and not self.coolkit_rt:
            return "expired"
        if self.at_rejected or not self.coolkit_at:
            return "stale" if self.coolkit_rt else "expired"
        return "rt" if self.coolkit_rt else "okplife"

    @property
    def session_end_reason(self) -> str | None:
        """Plain-language diagnosis of *why* the session ended (v1.5.5).

        The distinction matters because the two cases need opposite advice,
        and for two years this integration could not tell them apart:

        ``session_superseded``
            Every candidate the renewal tried was answered with 401/400 - the
            cloud no longer knows this access token *or* the refresh token in
            the body. Per the official docs a login into the same appid
            refreshes the access token and revokes the previous one, and a
            revoked session takes its refresh token with it. So this is
            overwhelmingly "the account was used in the OKP app again", and
            the only fix is a re-authentication. Retrying is pointless; the
            user has to choose which side keeps the account.

        ``refresh_token_rejected``
            The cloud rejected the refresh token itself (402/403). Nothing to
            do with the app - the rt simply aged out or was rotated away.

        None while the session is healthy or has not been tested yet.
        """
        attempts = [a for a in self.last_refresh_attempts if a]
        if attempts:
            verdicts = {a.rsplit("->", 1)[-1].strip()[:3] for a in attempts}
            if verdicts and verdicts <= {"400", "401"}:
                return "session_superseded"
            if any(v.startswith(("402", "403")) for v in verdicts):
                return "refresh_token_rejected"
        if self.coolkit_rt_rejected_at and not self.coolkit_rt:
            return "refresh_token_rejected"
        return None

    async def get_thing_state(self, device_id: str) -> dict:
        await self.ensure_coolkit_token()
        headers = {
            "authorization": f"Bearer {self.coolkit_at}",
            "x-ck-appid": self.coolkit_appid,
            "domain-name": CK_DOMAIN,
            "content-type": "application/json",
        }
        payload = {"thingList": [{"id": device_id, "itemType": 1}]}
        try:
            async with self._session.post(
                f"{CK_BASE}{CK_ENDPOINT_THING}",
                json=payload,
                headers=headers,
                timeout=aiohttp.ClientTimeout(total=20),
            ) as resp:
                body = await resp.json(content_type=None)
        except aiohttp.ClientError as err:
            raise OkpApiError(f"coolkit network error: {err}") from err
        if body.get("error"):
            error = body.get("error")
            msg = body.get("msg") or body.get("message") or "unknown"
            # Per official CoolKit error codes: 401 = token invalidated
            # (logged in elsewhere), 402 = token expired. 403 = "api not
            # found" (route/permission problem) and must NOT wipe a token
            # that still works - surface it as a plain API error instead.
            if error in (401, 402):
                self._mark_at_rejected()
                raise OkpAuthError(f"coolkit {error}: {msg}")
            raise OkpApiError(f"coolkit error {error}: {msg}")
        things = ((body.get("data") or {}).get("thingList") or [])
        if not things:
            raise OkpApiError("coolkit returned no things")
        item = things[0].get("itemData") or {}
        return item

    async def list_coolkit_things(self) -> list[dict]:
        """Every device under the account, own and shared (v1.6.0).

        GET /v2/device/thing with the CoolKit access token - the same token
        the poll and the socket already use, so it works for ~30 days after
        the last app login and does not depend on the OKP login token at all.
        This is what lets ``rescan_devices`` find a newly added robot without
        a password, which the OKP device-list route cannot do (that route
        needs the OKP access token, which lives for hours).

        Entries are normalised into the config-entry device shape
        (id / name / third_dev_id / model); the caller filters robot from
        non-robot by dp hints. itemType 1 = own device, 2 = shared to this
        account - both are kept, which is what makes the shared-account
        route from v1.5.5 fully functional.
        """
        await self.ensure_coolkit_token()
        headers = {
            "authorization": f"Bearer {self.coolkit_at}",
            "x-ck-appid": self.coolkit_appid,
            "domain-name": CK_DOMAIN,
            "content-type": "application/json",
        }
        try:
            async with self._session.get(
                f"{CK_BASE}{CK_ENDPOINT_THING}",
                params={"lang": "cn", "version": "8"},
                headers=headers,
                timeout=aiohttp.ClientTimeout(total=20),
            ) as resp:
                body = await resp.json(content_type=None)
        except aiohttp.ClientError as err:
            raise OkpApiError(f"coolkit network error: {err}") from err
        if body.get("error"):
            error = body.get("error")
            msg = body.get("msg") or body.get("message") or "unknown"
            if error in (401, 402):
                self._mark_at_rejected()
                raise OkpAuthError(f"coolkit {error}: {msg}")
            raise OkpApiError(f"coolkit error {error}: {msg}")
        things = (body.get("data") or {}).get("thingList") or []
        devices: list[dict] = []
        for thing in things:
            if not isinstance(thing, dict):
                continue
            item = thing.get("itemData") or {}
            # v1 shape puts the fields directly on the list entry.
            if not item:
                item = {k: v for k, v in thing.items() if k != "itemType"}
            device_id = str(
                item.get("deviceid") or item.get("id") or thing.get("id") or ""
            )
            if not device_id:
                continue
            devices.append(
                {
                    "id": device_id,
                    "name": item.get("name"),
                    "third_dev_id": device_id,
                    "product_id": item.get("productId") or item.get("productModel"),
                    "model": item.get("productModel") or item.get("model"),
                    "item_type": thing.get("itemType") or item.get("itemType"),
                    "params": item.get("params") or {},
                }
            )
        return devices

    # -- CoolKit WebSocket control -----------------------------------------

    def _ws_dispatch_url(self) -> str:
        region = (self.coolkit_region or "cn").lower()
        if region in ("", "cn"):
            return WS_DISPATCH_URL
        return WS_DISPATCH_URL_TEMPLATE.format(region=region, suffix="cc")

    async def _ws_dispatch(self) -> dict[str, Any]:
        """Ask the cloud which WebSocket node this account belongs to."""
        headers = {
            "authorization": f"Bearer {self.coolkit_at}",
            "x-ck-appid": self.coolkit_appid,
            "domain-name": CK_DOMAIN,
            "content-type": "application/json; charset=utf-8",
            "user-agent": "okhttp/4.10.0",
        }
        try:
            async with self._session.get(
                self._ws_dispatch_url(),
                headers=headers,
                timeout=aiohttp.ClientTimeout(total=WS_HANDSHAKE_TIMEOUT),
            ) as resp:
                body = await resp.json(content_type=None)
        except (aiohttp.ClientError, ValueError) as err:
            raise OkpApiError(f"coolkit ws dispatch failed: {err}") from err
        data = body.get("data") if isinstance(body.get("data"), dict) else body
        if not isinstance(data, dict):
            raise OkpApiError("coolkit ws dispatch returned an unexpected body")
        if data.get("error"):
            raise OkpApiError(
                f"coolkit ws dispatch error {data.get('error')}: "
                f"{data.get('reason') or ''}".strip()
            )
        return data

    async def _ws_user_online(self, ws: aiohttp.ClientWebSocketResponse) -> None:
        """Register the short-lived control session (userOnline handshake)."""
        now_ms = int(time.time() * 1000)
        await ws.send_json(
            {
                "action": "userOnline",
                "apikey": self.coolkit_apikey,
                "appid": self.coolkit_appid,
                "at": self.coolkit_at,
                "nonce": "".join(
                    random.choices(string.ascii_lowercase + string.digits, k=8)
                ),
                "sequence": str(now_ms),
                "ts": int(time.time()),
                "userAgent": "app",
                "version": WS_USER_VERSION,
            }
        )

    async def _ws_read_ack(
        self, ws: aiohttp.ClientWebSocketResponse
    ) -> dict[str, Any]:
        """Read the next text frame, skipping pong; return the parsed ack."""
        msg = await ws.receive(timeout=WS_HANDSHAKE_TIMEOUT)
        if msg.type is not aiohttp.WSMsgType.TEXT:
            raise OkpApiError(f"coolkit ws closed during ack ({msg.type.name})")
        text = msg.data
        if text == "pong":
            msg = await ws.receive(timeout=WS_HANDSHAKE_TIMEOUT)
            if msg.type is not aiohttp.WSMsgType.TEXT:
                raise OkpApiError(f"coolkit ws closed during ack ({msg.type.name})")
            text = msg.data
        try:
            return json.loads(text)
        except ValueError as err:
            raise OkpApiError(f"coolkit ws bad ack: {text[:120]!r}") from err

    async def send_ws_update(
        self, device_id: str, device_apikey: str | None, params: dict
    ) -> None:
        """Write device dps over the CoolKit WebSocket ``update`` frame.

        The v3.4.0 app does not send control through the HTTP status endpoint:
        every button (clean / pause / return / fan gear) publishes an ``update``
        frame on the realtime socket. The HTTP route answers 4002 for those
        writes, so this is the only channel the firmware honours.

        A short-lived socket is opened for the write: the shared realtime
        socket already owns the account's single online session when it is up,
        and the caller (coordinator) reuses it in that case instead of opening
        a second session that would kick it offline.
        """
        await self.ensure_coolkit_token()
        dispatch = await self._ws_dispatch()
        host = dispatch.get("domain") or dispatch.get("IP")
        if not host:
            raise OkpApiError("coolkit ws dispatch returned no host")
        port = int(dispatch.get("port") or 443)
        url = f"wss://{host}:{port}{WS_PATH}"
        apikey = device_apikey or self.coolkit_apikey
        try:
            async with self._session.ws_connect(
                url,
                heartbeat=None,
                timeout=aiohttp.ClientTimeout(total=WS_HANDSHAKE_TIMEOUT),
                max_msg_size=0,
            ) as ws:
                await self._ws_user_online(ws)
                ack = await self._ws_read_ack(ws)
                if ack.get("error"):
                    raise OkpAuthError(
                        f"coolkit ws handshake rejected: {ack.get('error')} "
                        f"{ack.get('reason') or ack.get('msg') or ''}".strip()
                    )
                frame = {
                    "action": "update",
                    "apikey": apikey,
                    "deviceid": device_id,
                    "params": params,
                    "selfApikey": self.coolkit_apikey,
                    "sequence": str(int(time.time() * 1000)),
                    "userAgent": "app",
                }
                await ws.send_json(frame)
                ack = await self._ws_read_ack(ws)
        except (aiohttp.ClientError, ValueError) as err:
            raise OkpApiError(f"coolkit ws update network error: {err}") from err
        error = ack.get("error") if isinstance(ack, dict) else None
        if error:
            msg = ack.get("msg") or ack.get("message") or "unknown"
            if error in (401, 402):
                self._mark_at_rejected()
                raise OkpAuthError(f"coolkit ws update {error}: {msg}")
            if error == 4002:
                raise OkpApiError(f"coolkit ws update 4002 (设备离线或指令无效): {msg}")
            raise OkpApiError(f"coolkit ws update error {error}: {msg}")

    async def set_thing_params(
        self, device_id: str, params: dict, device_apikey: str | None = None
    ) -> None:
        """Write device dps. Kept as the legacy name; control goes over the WS."""
        await self.send_ws_update(device_id, device_apikey, params)

    # -- sweep map ----------------------------------------------------------

    async def _ck_get(self, url: str) -> dict:
        """CoolKit GET with bearer auth (map/history endpoints)."""
        await self.ensure_coolkit_token()
        headers = {
            "authorization": f"Bearer {self.coolkit_at}",
            "x-ck-appid": self.coolkit_appid,
            "domain-name": CK_DOMAIN,
        }
        try:
            async with self._session.get(url, headers=headers, timeout=aiohttp.ClientTimeout(total=20)) as resp:
                body = await resp.json(content_type=None)
        except aiohttp.ClientError as err:
            raise OkpApiError(f"coolkit network error: {err}") from err
        if body.get("error"):
            error = body.get("error")
            msg = body.get("msg") or body.get("message") or "unknown"
            # Map endpoints return 405 (NoSuchKey) while the map for a
            # cleaning run is not ready yet - not an auth problem.
            # 403 = "api not found" per official docs: routing issue,
            # not a token problem, so don't mark the token rejected.
            if error in (401, 402):
                self._mark_at_rejected()
                raise OkpAuthError(f"coolkit {error}: {msg}")
            raise OkpApiError(f"coolkit error {error}: {msg}")
        return body

    async def get_cleaning_history(self, device_id: str, num: int = 3) -> list[dict]:
        """Return recent cleaning runs (each with a cleaningId).

        ``from`` is an upper-bound cursor in **microseconds**. The v3.4.0 app
        sends a 16-digit value (e.g. 1793496616513000) and gets the newest
        ``num`` runs; older builds here passed milliseconds (13 digits), which
        the server interprets differently and answers with a much shorter -
        and possibly stale - list. Match the app so the newest run is what
        comes back.
        """
        now_us = int(time.time() * 1_000_000)
        body = await self._ck_get(
            f"{CK_BASE}{CK_ENDPOINT_SWEEP_HISTORY}"
            f"?deviceid={device_id}&from={now_us}&num={num}"
        )
        return (body.get("data") or {}).get("histories") or []

    async def query_ota(self, device_id: str, model: str | None, version: str | None) -> dict:
        """Ask the CoolKit cloud whether a firmware update is available.

        Returns the otaInfoList dict (usually {"otaInfoList": [...]}).
        """
        await self.ensure_coolkit_token()
        headers = {
            "authorization": f"Bearer {self.coolkit_at}",
            "x-ck-appid": self.coolkit_appid,
            "domain-name": CK_DOMAIN,
            "content-type": "application/json",
        }
        payload = {
            "deviceInfoList": [
                {
                    "deviceid": device_id,
                    "model": model or "",
                    "version": version or "",
                }
            ]
        }
        try:
            async with self._session.post(
                f"{CK_BASE}{CK_ENDPOINT_OTA_QUERY}",
                json=payload,
                headers=headers,
                timeout=aiohttp.ClientTimeout(total=20),
            ) as resp:
                body = await resp.json(content_type=None)
        except aiohttp.ClientError as err:
            raise OkpApiError(f"coolkit ota network error: {err}") from err
        if body.get("error"):
            error = body.get("error")
            msg = body.get("msg") or body.get("message") or "unknown"
            # 401/402 = token invalid/expired (official docs). 403 = api
            # not found - a routing issue, keep the token untouched.
            if error in (401, 402):
                self._mark_at_rejected()
                raise OkpAuthError(f"coolkit ota {error}: {msg}")
            raise OkpApiError(f"coolkit ota error {error}: {msg}")
        return (body.get("data") or {}).get("otaInfoList") or []

    async def get_cleaning_map(self, device_id: str, cleaning_id: str) -> list[str]:
        """Return mapPaths for one cleaning run (grid points as strings)."""
        body = await self._ck_get(
            f"{CK_BASE}{CK_ENDPOINT_SWEEP_MAP}"
            f"?deviceid={device_id}&id={cleaning_id}"
        )
        return (body.get("data") or {}).get("mapPaths") or []
