"""CoolKit websocket push channel.

The v3.4.0 app does not poll: it keeps a websocket open to a regional CoolKit
node and receives every device change the moment the robot reports it. This
module does the same for the integration.

Two rules keep it safe:

* **Shared session.** This socket holds the account's single online session;
  control writes reuse it (``send_update``) instead of opening a second
  handshake that would evict the realtime client.
* **Pure accelerator.** The 180 s HTTP poll keeps running untouched. If the
  socket cannot be established (no ``apikey``, an expired token, too many
  sessions on the account, a blocking router) the integration behaves exactly
  like it did before - slower, but complete. The socket only ever *adds*
  freshness.

The protocol was reconstructed from the v3.4.0 app capture:

    GET https://cn-dispa.coolkit.cn/dispatch/app   -> {"domain","port","IP"}
    wss://<domain>:<port>/api/ws
    -> {"action":"userOnline","apikey","appid","at","nonce","","sequence"<ms>,
        "ts"<s>,"userAgent":"app","version":8}
    <- {"error":0,"config":{"hb":1,"hbInterval":145},"sequence"}
    -> "ping"  /  <- "pong"                       (about every hbInterval/2)
    <- {"action":"update","deviceid","apikey","userAgent":"device","d_seq",
        "params":{...}}                           (full or partial dp set)
    <- {"action":"sysmsg","deviceid","params":{"online":true|false}}
                                                  (device connects/disconnects)
"""
from __future__ import annotations

import asyncio
import json
import logging
import random
import string
import time
from typing import TYPE_CHECKING, Any

import aiohttp

from .const import (
    CK_DOMAIN,
    DOMAIN,
    WS_DISPATCH_URL,
    WS_DISPATCH_URL_TEMPLATE,
    WS_HANDSHAKE_TIMEOUT,
    WS_HB_INTERVAL_FALLBACK,
    WS_CHURN_WINDOW,
    WS_FLAG_POLL,
    WS_HANDOVER_RETRY,
    WS_HANDOVER_SECONDS,
    WS_PATH,
    WS_RECONNECT_DELAYS,
    WS_RECONNECT_GRACE,
    WS_USER_VERSION,
)

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant

    from .api import OkpApi
    from .coordinator import OkpCoordinator

_LOGGER = logging.getLogger(__name__)

# Socket states surfaced by the "realtime" diagnostic sensor.
STATE_IDLE = "idle"
STATE_DISABLED = "disabled"
STATE_CONNECTING = "connecting"
STATE_CONNECTED = "connected"
STATE_DISCONNECTED = "disconnected"
STATE_ERROR = "error"


class OkpRealtime:
    """Keep a CoolKit socket open and forward device pushes to the coordinators."""

    def __init__(
        self,
        hass: HomeAssistant,
        api: OkpApi,
        coordinators: dict[str, OkpCoordinator],
        state_listener: Any = None,
    ) -> None:
        self.hass = hass
        self.api = api
        self._coordinators = coordinators
        # Called whenever the channel state changes, so the diagnostic sensor
        # shows live values instead of the snapshot from the last poll.
        self._state_listener = state_listener
        self._task: asyncio.Task | None = None
        self._ws: aiohttp.ClientWebSocketResponse | None = None
        self._closing = False
        # Set when *we* closed the socket on purpose (token renewal), so the
        # read loop can exit quietly instead of reporting a cloud-side drop.
        self._closed_by_us = False
        self._reconnect_requested = False
        # When the last self-initiated reconnect was asked for. A close that
        # lands just after it is the cloud releasing the old session, not an
        # outage, so it is logged at debug level.
        self._reconnect_at = 0.0
        # True when the read loop returned because we asked it to.
        self._ended_by_request = False
        # Instrumentation: proves whether a reconnect request reached the loop.
        self.reconnect_calls = 0
        self.read_iterations = 0
        # Diagnostic state (read by the realtime sensor).
        self.state = STATE_IDLE
        self.host: str | None = None
        self.last_error: str | None = None
        self.connected_since: float | None = None
        self.last_message_at: float | None = None
        # Monotonic timestamp of the last frame, for the silence check.
        self.last_rx = time.monotonic()
        self.messages = 0
        self.pushes = 0
        self.reconnects = 0
        self._attempt = 0
        # Last failure already logged, so a permanently unreachable socket
        # writes one line instead of one per retry.
        self._logged_error: str | None = None
        # Pending write acknowledgements, keyed by the frame sequence. The
        # reader owns the socket, so a control write waits on a future that the
        # reader resolves when the matching ``{"error":0,...,"sequence":..}`` ack
        # arrives.
        self._ack_waiters: dict[str, asyncio.Future] = {}
        self._write_lock = asyncio.Lock()
        # v1.5.3: the access token this socket registered on the cloud with.
        # ``userOnline`` is a *single-session* registration: the account is
        # allowed exactly one online client, and the current one is the token
        # presented in the handshake. Every other route (polling, controls)
        # must keep using this same token - see session_owned_by_socket().
        self.socket_at: str | None = None
        # v1.5.3: when the socket deliberately handed the session back for
        # renewal (see the expiry check in _async_watch).
        self._handover_at: float = 0.0

    # -- lifecycle --------------------------------------------------------

    def _notify(self) -> None:
        if self._state_listener is None:
            return
        try:
            self._state_listener()
        except Exception:  # noqa: BLE001 - diagnostics must never break the socket
            _LOGGER.debug("OKP realtime state listener failed", exc_info=True)

    def async_start(self) -> None:
        """Start the background socket task (idempotent)."""
        if self._task is not None and not self._task.done():
            return
        self._closing = False
        self._task = self.hass.async_create_background_task(
            self._async_run(), f"{DOMAIN}_realtime", eager_start=False
        )

    async def async_stop(self) -> None:
        """Close the socket and stop the task (config entry unload)."""
        self._closing = True
        await self._async_close_ws()
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            except Exception:  # noqa: BLE001 - shutdown must not raise
                pass
            self._task = None
        self.state = STATE_IDLE

    def async_reconnect(self) -> None:
        """Drop the current socket so the next loop iteration re-handshakes.

        Called after a token renewal: the running socket holds the *old*
        access token, and the cloud may invalidate it at any time. Only a flag
        is flipped - the read loop notices it within a few seconds and exits,
        which lets ``async with`` close the socket in the task that owns it.
        """
        self._attempt = 0
        self._logged_error = None
        self._reconnect_requested = True
        self._closed_by_us = True
        self._reconnect_at = time.time()
        self.reconnect_calls += 1

    async def _async_close_ws(self) -> None:
        ws = self._ws
        if ws is not None and not ws.closed:
            self._closed_by_us = True
            try:
                await ws.close()
            except Exception:  # noqa: BLE001 - closing is best effort
                pass
        # Only forget the socket we actually closed: a reconnect may already
        # have installed a new one while this task was waiting.
        if self._ws is ws:
            self._ws = None

    # -- main loop --------------------------------------------------------

    async def _async_run(self) -> None:
        while not self._closing:
            started = time.time()
            try:
                await self._async_session()
            except asyncio.CancelledError:
                raise
            except Exception as err:  # noqa: BLE001 - never let the task die
                self.last_error = str(err) or type(err).__name__
                if self.state != STATE_DISABLED:
                    self.state = STATE_ERROR
                self._notify()
                if time.time() - self._reconnect_at < WS_CHURN_WINDOW:
                    # We just replaced the token a moment ago; the cloud may
                    # still be tearing down the session we left behind, which
                    # closes the fresh one. Expected churn, not an outage.
                    _LOGGER.debug(
                        "OKP realtime churn right after reconnecting: %s",
                        self.last_error,
                    )
                else:
                    self._log_once(self.last_error)

            if self._closing:
                break
            if self._ended_by_request:
                # Give the cloud a moment to release the session we just left,
                # otherwise the fresh handshake can be closed by it.
                self._ended_by_request = False
                await asyncio.sleep(WS_RECONNECT_GRACE)
            # A connection that lasted a while resets the backoff; a socket
            # that dies right after the handshake backs off quickly instead of
            # reconnect-looping against the cloud.
            if time.time() - started > 120:
                self._attempt = 0
            delay = WS_RECONNECT_DELAYS[
                min(self._attempt, len(WS_RECONNECT_DELAYS) - 1)
            ]
            self._attempt += 1
            self.reconnects += 1
            if delay:
                await asyncio.sleep(delay)

    def _log_once(self, message: str) -> None:
        if message == self._logged_error:
            _LOGGER.debug("OKP realtime still unavailable: %s", message)
            return
        self._logged_error = message
        _LOGGER.warning(
            "OKP realtime unavailable (%s); the 180 s poll keeps the entities "
            "updated",
            message,
        )

    async def _async_session(self) -> None:
        """One connect / handshake / read cycle."""
        self._closed_by_us = False
        self._reconnect_requested = False
        self._ended_by_request = False
        if not self.api.coolkit_at or not self.api.coolkit_apikey:
            # Nothing to authenticate with yet. Not an error worth warning
            # about: the poll cycle is still working on it.
            self.state = STATE_DISABLED
            self._notify()
            raise RuntimeError("no CoolKit token/apikey to open a socket with")

        self.state = STATE_CONNECTING
        self._notify()
        # Renew first when the token is about to die, otherwise the handshake
        # is rejected and the socket looks broken for no good reason.
        #
        # v1.5.3: but never renew while *we* are the ones holding the session.
        # ``session_socket_at`` is cleared when a socket tears down, so on a
        # fresh start this call still renews if it must; during the reconnect
        # churn of a socket that is already registered it is a no-op, which is
        # exactly what the old code got wrong - each renewal rotated the
        # token, and the reconnect's own ``userOnline`` then invalidated it.
        if self.api.session_socket_at is None:
            # After handing the session back before expiry, wait long enough
            # for the poll to have renewed it - reconnecting immediately would
            # register the dying token again and defeat the handover.
            if self._handover_at and time.time() - self._handover_at < WS_HANDOVER_RETRY:
                self._handover_at = 0.0
                await asyncio.sleep(WS_HANDOVER_RETRY)
            await self.api.ensure_coolkit_token()
        dispatch = await self._async_dispatch()
        host = dispatch.get("domain") or dispatch.get("IP")
        if not host:
            raise RuntimeError("dispatch returned no host")
        port = int(dispatch.get("port") or 443)
        self.host = f"{host}:{port}"
        url = f"wss://{host}:{port}{WS_PATH}"

        async with self.api.session.ws_connect(
            url,
            heartbeat=None,  # the app uses its own text ping/pong
            timeout=aiohttp.ClientTimeout(total=WS_HANDSHAKE_TIMEOUT),
            max_msg_size=0,
        ) as ws:
            self._ws = ws
            try:
                hb_interval = await self._async_handshake(ws)
                ping_task = self.hass.async_create_background_task(
                    self._async_ping(ws, hb_interval),
                    f"{DOMAIN}_realtime_ping",
                    eager_start=False,
                )
                try:
                    await self._async_watch(ws, hb_interval)
                except asyncio.CancelledError:
                    raise
                except Exception:  # noqa: BLE001
                    # Closing a socket from another task does not always make
                    # the pending receive() return a CLOSE frame - depending on
                    # timing it surfaces as ConnectionResetError instead. Either
                    # way it is *our* close, so it must not be reported as a
                    # cloud-side drop.
                    if not (self._reconnect_requested or self._closing):
                        raise
                finally:
                    ping_task.cancel()
            finally:
                self._ws = None
                # v1.5.3: hand the session back so the poll may renew again.
                # Compare-and-clear: a newer socket may already own it.
                if self.api.session_socket_at == self.socket_at:
                    self.api.session_socket_at = None
                if self.state == STATE_CONNECTED:
                    self.state = STATE_DISCONNECTED
                    self._notify()

    # -- protocol steps ---------------------------------------------------

    def _dispatch_url(self) -> str:
        region = (self.api.coolkit_region or "cn").lower()
        if region in ("", "cn"):
            return WS_DISPATCH_URL
        return WS_DISPATCH_URL_TEMPLATE.format(region=region, suffix="cc")

    async def _async_dispatch(self) -> dict[str, Any]:
        """Ask the cloud which node this account belongs to."""
        headers = {
            "authorization": f"Bearer {self.api.coolkit_at}",
            "x-ck-appid": self.api.coolkit_appid,
            "domain-name": CK_DOMAIN,
            "content-type": "application/json; charset=utf-8",
            "user-agent": "okhttp/4.10.0",
        }
        try:
            async with self.api.session.get(
                self._dispatch_url(),
                headers=headers,
                timeout=aiohttp.ClientTimeout(total=WS_HANDSHAKE_TIMEOUT),
            ) as resp:
                body = await resp.json(content_type=None)
        except (aiohttp.ClientError, ValueError) as err:
            raise RuntimeError(f"dispatch failed: {err}") from err
        data = body.get("data") if isinstance(body.get("data"), dict) else body
        if not isinstance(data, dict):
            raise RuntimeError("dispatch returned an unexpected body")
        if data.get("error"):
            raise RuntimeError(
                f"dispatch error {data.get('error')}: {data.get('reason') or ''}".strip()
            )
        return data

    async def _async_handshake(self, ws: aiohttp.ClientWebSocketResponse) -> int:
        """Send userOnline and return the heartbeat interval in seconds."""
        now_ms = int(time.time() * 1000)
        await ws.send_json(
            {
                "action": "userOnline",
                "apikey": self.api.coolkit_apikey,
                "appid": self.api.coolkit_appid,
                "at": self.api.coolkit_at,
                # Official docs: 8-char alphanumeric random value, required.
                "nonce": "".join(random.choices(string.ascii_lowercase + string.digits, k=8)),
                "sequence": str(now_ms),
                "ts": int(time.time()),
                "userAgent": "app",
                "version": WS_USER_VERSION,
            }
        )
        msg = await ws.receive(timeout=WS_HANDSHAKE_TIMEOUT)
        if msg.type is not aiohttp.WSMsgType.TEXT:
            raise RuntimeError(
                f"socket closed during handshake ({msg.type.name})"
                + (f": {ws.exception()}" if ws.exception() else "")
            )
        try:
            reply = json.loads(msg.data)
        except ValueError as err:
            raise RuntimeError(f"unexpected handshake reply: {msg.data[:120]!r}") from err
        error = reply.get("error")
        if error:
            reason = reply.get("reason") or reply.get("msg") or ""
            raise RuntimeError(f"handshake rejected: {error} {reason}".strip())
        self.state = STATE_CONNECTED
        self.connected_since = time.time()
        self.last_message_at = self.connected_since
        self.last_error = None
        self._logged_error = None
        # v1.5.3: from here on this socket owns the account's single session.
        # Publishing it on the api object stops every other route (polling,
        # controls, renewal) from rotating the token underneath the socket.
        self.socket_at = self.api.coolkit_at
        self.api.session_socket_at = self.socket_at
        self._notify()
        config = reply.get("config") or {}
        try:
            hb = int(config.get("hbInterval") or WS_HB_INTERVAL_FALLBACK)
        except (TypeError, ValueError):
            hb = WS_HB_INTERVAL_FALLBACK
        _LOGGER.debug("OKP realtime connected to %s (hb %ss)", self.host, hb)
        return max(30, hb)

    async def _async_ping(
        self, ws: aiohttp.ClientWebSocketResponse, hb_interval: int
    ) -> None:
        """Send the app-level text ping the cloud expects."""
        interval = max(10, hb_interval // 2)
        while not self._closing and not ws.closed:
            await asyncio.sleep(interval)
            if ws.closed:
                return
            try:
                await ws.send_str("ping")
            except (aiohttp.ClientError, RuntimeError) as err:
                # v1.5.3: this used to return silently, which made the socket
                # go quiet *and* look healthy until the silence watchdog fired
                # a reconnect. Say it out loud so the diagnostic tells the
                # story instead of hiding it.
                self.last_error = f"heartbeat send failed: {err}"
                self._log_once(self.last_error)
                return

    async def _async_read(self, ws: aiohttp.ClientWebSocketResponse) -> None:
        """Read frames until the socket dies.

        Deliberately without a receive timeout: aiohttp's per-call timeout did
        not actually fire here (the loop sat in ``receive()`` for minutes), so
        nothing may depend on it. The caller watches this task instead - see
        ``_async_watch``.
        """
        while not self._closing:
            self.read_iterations += 1
            msg = await ws.receive()
            self.last_rx = time.monotonic()
            if msg.type is aiohttp.WSMsgType.TEXT:
                self._handle_text(msg.data)
            elif msg.type is aiohttp.WSMsgType.BINARY:
                continue
            elif msg.type in (
                aiohttp.WSMsgType.CLOSE,
                aiohttp.WSMsgType.CLOSING,
                aiohttp.WSMsgType.CLOSED,
            ):
                if self._closed_by_us or self._closing:
                    return
                extra = f" code={msg.data}" if msg.data else ""
                raise RuntimeError(f"socket closed by the cloud{extra}")
            elif msg.type is aiohttp.WSMsgType.ERROR:
                raise RuntimeError(f"socket error: {ws.exception()}")

    async def _async_watch(
        self, ws: aiohttp.ClientWebSocketResponse, hb_interval: int
    ) -> None:
        """Supervise the reader: honour reconnect requests, detect silence.

        This is the part that has to be independent of aiohttp: it wakes up on
        its own timer, so both "the token was renewed, drop the socket" and
        "the cloud went quiet" are noticed within WS_FLAG_POLL seconds even if
        the reader task is parked in ``receive()`` forever. Closing a socket
        from another task does not wake ``receive()`` reliably (aiohttp
        coordinates the close with the reader), but *cancelling* the task does.
        """
        reader = asyncio.create_task(self._async_read(ws))
        try:
            while True:
                done, _ = await asyncio.wait({reader}, timeout=WS_FLAG_POLL)
                if reader in done:
                    # Re-raise whatever the reader hit (close, error, ...).
                    reader.result()
                    return
                if self._reconnect_requested:
                    self._ended_by_request = True
                    return
                if self._closing:
                    return
                # No traffic for a full heartbeat interval: the TCP connection
                # may look alive while the cloud has already dropped it.
                if time.monotonic() - self.last_rx > hb_interval:
                    raise RuntimeError(f"no traffic for {hb_interval}s")
                # v1.5.3: the socket owns the session, so only it may decide to
                # give it up. Near expiry it closes deliberately: the poll then
                # renews with the refresh token (ownership released) and the
                # next handshake registers the fresh one. Waiting for the cloud
                # to reject the token would look identical to being kicked and
                # push the entry towards a reauth prompt.
                expire = self.api.coolkit_at_expire
                if expire and time.time() >= expire - WS_HANDOVER_SECONDS:
                    self._ended_by_request = True
                    self._closed_by_us = True
                    self._handover_at = time.time()
                    _LOGGER.debug(
                        "OKP realtime handing the session back before token "
                        "expiry (%ss left)",
                        int(expire - time.time()),
                    )
                    return
        finally:
            if not reader.done():
                reader.cancel()
                try:
                    await reader
                except (asyncio.CancelledError, Exception):  # noqa: BLE001
                    pass

    # -- frame handling ---------------------------------------------------

    def _handle_text(self, text: str) -> None:
        self.last_message_at = time.time()
        if text == "pong":
            return
        try:
            payload = json.loads(text)
        except ValueError:
            return
        if not isinstance(payload, dict):
            return
        self.messages += 1

        # Ack to a control write: {"error":0,"deviceid","apikey","sequence"}
        # carries no "action" field. Resolve the matching waiter before the
        # generic action branch below ignores it.
        sequence = payload.get("sequence")
        if sequence in self._ack_waiters:
            waiter = self._ack_waiters.pop(sequence)
            if not waiter.done():
                waiter.set_result(payload)
            return

        action = payload.get("action")
        if action is None:
            error = payload.get("error")
            if error:
                self.last_error = (
                    f"cloud error {error}: "
                    f"{payload.get('reason') or payload.get('msg') or ''}"
                ).strip()
            return
        if action == "sysmsg":
            # Official push for device online/offline transitions
            # ({"action":"sysmsg","deviceid":..,"params":{"online":false}}).
            self._handle_sysmsg(payload)
            return
        if action != "update":
            return

        device_id = payload.get("deviceid")
        params = payload.get("params")
        if not device_id or not isinstance(params, dict) or not params:
            return
        # "app" here means an echo of a write some client just sent (including
        # this integration's own WS writes). Only the device's own
        # notification is authoritative.
        if payload.get("userAgent") != "device":
            return
        coordinator = self._coordinators.get(str(device_id))
        if coordinator is None:
            return
        self.pushes += 1
        coordinator.async_apply_push(params)

    def _handle_sysmsg(self, payload: dict[str, Any]) -> None:
        """Forward a device online/offline push to its coordinator.

        Offline notifications are cloud-generated (no device frame follows
        them), so unlike ``update`` frames there is no userAgent filter here.
        """
        device_id = payload.get("deviceid")
        params = payload.get("params")
        if not device_id or not isinstance(params, dict) or "online" not in params:
            return
        coordinator = self._coordinators.get(str(device_id))
        if coordinator is None:
            return
        online = bool(params["online"])
        _LOGGER.debug("OKP realtime sysmsg: device %s %s", device_id, "online" if online else "offline")
        coordinator.async_apply_online(online)

    # -- diagnostics ------------------------------------------------------

    @property
    def is_open(self) -> bool:
        """Whether a socket object is currently established."""
        return self._ws is not None and not self._ws.closed

    # -- control writes ---------------------------------------------------

    async def send_update(
        self,
        device_id: str,
        device_apikey: str | None,
        params: dict[str, Any],
    ) -> dict[str, Any]:
        """Publish an ``update`` frame over the shared realtime socket.

        The account's single online session already owns this socket, so the
        control write reuses it rather than opening a second handshake. The
        cloud answers with an ack that carries the same ``sequence``; the reader
        resolves the waiter set up here.
        """
        ws = self._ws
        if ws is None or ws.closed:
            raise RuntimeError("realtime socket is not open")
        sequence = str(int(time.time() * 1000))
        future: asyncio.Future = self.hass.loop.create_future()
        self._ack_waiters[sequence] = future
        frame = {
            "action": "update",
            "apikey": device_apikey or self.api.coolkit_apikey,
            "deviceid": device_id,
            "params": params,
            "selfApikey": self.api.coolkit_apikey,
            "sequence": sequence,
            "userAgent": "app",
        }
        try:
            async with self._write_lock:
                await ws.send_json(frame)
            ack = await asyncio.wait_for(future, WS_HANDSHAKE_TIMEOUT)
        except asyncio.TimeoutError as err:
            raise RuntimeError("realtime socket ack timed out") from err
        finally:
            self._ack_waiters.pop(sequence, None)
        error = ack.get("error")
        if error:
            reason = ack.get("reason") or ack.get("msg") or "unknown"
            raise RuntimeError(f"coolkit socket update error {error}: {reason}")
        return ack

    def diagnostics(self) -> dict[str, Any]:
        return {
            "state": self.state,
            "host": self.host,
            "socket_open": self.is_open,
            "reconnect_pending": self._reconnect_requested,
            "reconnect_calls": self.reconnect_calls,
            "read_iterations": self.read_iterations,
            "connected_since": self.connected_since,
            "last_message_at": self.last_message_at,
            "messages_received": self.messages,
            "device_pushes": self.pushes,
            "reconnects": self.reconnects,
            "last_error": self.last_error,
        }
