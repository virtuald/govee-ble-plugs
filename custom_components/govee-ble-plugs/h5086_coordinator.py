"""Active-Bluetooth coordinator that polls a Govee H5086 for power data.

Ported from haileyok/govee-h5086-homeassistant
(https://github.com/haileyok/govee-h5086-homeassistant), MIT licensed,
Copyright (c) 2026 Hailey Elizabeth. See NOTICE for the full license text.

The H5086 only emits power data via GATT notifications - there is no
on-demand read. To approximate polling without holding a connection open:

1. Wait for HA's Bluetooth integration to surface a fresh advertisement
   (proving the device is in range), or for the fallback timer to fire.
2. ``establish_connection`` to the plug.
3. ``start_notify`` on the RECV characteristic.
4. Wait up to ``H5086_NOTIFY_TIMEOUT_S`` for the next valid ``ee19`` packet
   (the plug pushes one every ~5 seconds).
5. Disconnect.

Reading power data needs no pairing token - unlike on/off writes in plugs.py.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import Callable
from datetime import timedelta
from typing import TYPE_CHECKING

from bleak import BleakError
from bleak.backends.device import BLEDevice
from bleak_retry_connector import BleakClientWithServiceCache, establish_connection
from homeassistant.components import bluetooth
from homeassistant.components.bluetooth.active_update_coordinator import (
    ActiveBluetoothDataUpdateCoordinator,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import CoreState, HomeAssistant, callback
from homeassistant.helpers.event import async_track_time_interval

from .const import (
    CONF_H5086_SCAN_INTERVAL,
    H5086_DEFAULT_SCAN_INTERVAL,
    H5086_NOTIFY_TIMEOUT_S,
    H5086_POLL_TIMEOUT_S,
)
from .h5086_power import (
    H5086PowerReading,
    InvalidPowerPacket,
    decode_h5086_notification,
)
from .plugs import GoveePlugH5086, _H5083Session, _h5083_encrypt, auth_accepted

if TYPE_CHECKING:
    from homeassistant.components.bluetooth import BluetoothServiceInfoBleak

_LOGGER = logging.getLogger(__package__)

# Sensors stay available for this many scan intervals after the last good poll,
# so a single missed poll doesn't blank the UI.
AVAILABILITY_WINDOW_MULTIPLIER = 3


class H5086PowerCoordinator(
    ActiveBluetoothDataUpdateCoordinator[H5086PowerReading | None]
):
    """Coordinator that connect-polls a Govee H5086 plug for power data."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        ble_device: BLEDevice,
        api: GoveePlugH5086,
    ) -> None:
        self.entry = entry
        self.address: str = ble_device.address
        self._last_reading: H5086PowerReading | None = None
        self._last_successful_poll: float | None = None
        # The plug object owns the token, the current protocol and the shared
        # connection lock, which serializes the advertisement-driven poll, the
        # fallback timer poll and on/off writes.
        self._api = api
        self._connection_lock = api.connection_lock
        # Consecutive plaintext polls that got no power frame; two in a row on a
        # plug that is advertising suggests it moved to encrypted firmware.
        self._empty_plaintext_polls = 0
        self._unsub_fallback: Callable[[], None] | None = None
        super().__init__(
            hass=hass,
            logger=_LOGGER,
            address=self.address,
            needs_poll_method=self._govee_needs_poll,
            poll_method=self._govee_poll,
            mode=bluetooth.BluetoothScanningMode.ACTIVE,
            connectable=True,
        )

    async def async_init(self) -> None:
        """Register the fallback polling timer.

        The parent class only polls in response to advertisements. If those
        stop arriving, polling silently stalls - this timer forces a poll if
        the parent hasn't done one recently.
        """
        self._unsub_fallback = async_track_time_interval(
            self.hass,
            self._fallback_tick,
            timedelta(seconds=self.scan_interval),
        )

    @callback
    def async_stop_fallback(self) -> None:
        """Cancel the fallback timer (registered for unload)."""
        if self._unsub_fallback is not None:
            self._unsub_fallback()
            self._unsub_fallback = None

    @property
    def scan_interval(self) -> int:
        return int(
            self.entry.options.get(
                CONF_H5086_SCAN_INTERVAL, H5086_DEFAULT_SCAN_INTERVAL
            )
        )

    @property
    def last_reading(self) -> H5086PowerReading | None:
        return self._last_reading

    @property
    def seconds_since_last_poll(self) -> float | None:
        if self._last_successful_poll is None:
            return None
        return time.monotonic() - self._last_successful_poll

    @property
    def is_recently_polled(self) -> bool:
        age = self.seconds_since_last_poll
        if age is None:
            return False
        return age < self.scan_interval * AVAILABILITY_WINDOW_MULTIPLIER

    # Prefixed with ``_govee_`` on purpose: ActiveBluetoothDataUpdateCoordinator
    # has its own internal ``_async_poll``/``_needs_poll``; reusing those names
    # would hijack the parent's debouncer callback via MRO.
    def _govee_needs_poll(
        self,
        service_info: BluetoothServiceInfoBleak,
        seconds_since_last_poll: float | None,
    ) -> bool:
        if self.hass.state != CoreState.running:
            return False
        # The parent's seconds_since_last_poll only counts its own
        # advertisement-driven polls, not the fallback timer's, so a plug that
        # advertises often got polled by both. Use our own age, which counts
        # every successful poll.
        age = self.seconds_since_last_poll
        return age is None or age >= self.scan_interval

    async def _govee_poll(
        self, service_info: BluetoothServiceInfoBleak
    ) -> H5086PowerReading | None:
        ble_device = service_info.device or bluetooth.async_ble_device_from_address(
            self.hass, self.address, connectable=True
        )
        self._log_if_lock_busy("adv")
        async with self._connection_lock:
            # A timer poll may have finished while we waited for the lock.
            if self._covered_by_recent_poll():
                return self._last_reading
            return await self._poll_once(ble_device, source="adv")

    def _covered_by_recent_poll(self) -> bool:
        # Age is measured from when a poll *finished*, a few seconds after the
        # timer tick that started it, so comparing against the full interval
        # would skip every other tick. Half the interval still dedupes against
        # a recent advertisement-driven poll.
        age = self.seconds_since_last_poll
        return age is not None and age < self.scan_interval / 2

    def _log_if_lock_busy(self, source: str) -> None:
        if self._connection_lock.locked():
            _LOGGER.debug(
                "H5086 poll [%s] (%s): plug connection busy, waiting",
                self.address,
                source,
            )

    async def _fallback_tick(self, _now) -> None:
        if self.hass.state != CoreState.running:
            return
        if self._covered_by_recent_poll():
            return

        ble_device = bluetooth.async_ble_device_from_address(
            self.hass, self.address, connectable=True
        )
        self._log_if_lock_busy("timer")
        async with self._connection_lock:
            # An advertisement-driven poll may have finished while we waited.
            if self._covered_by_recent_poll():
                return
            await self._poll_once(ble_device, source="timer")
        # The parent notifies listeners after its own poll path; the timer path
        # doesn't go through that, so notify explicitly.
        self.async_update_listeners()

    async def _poll_once(
        self, ble_device: BLEDevice | None, *, source: str
    ) -> H5086PowerReading | None:
        """Connect, read one notification, disconnect, update state.

        Returns the cached reading on any failure so sensor values don't flap.
        """
        if ble_device is None:
            _LOGGER.debug(
                "H5086 poll [%s] (%s): skipped, no connectable BLE device",
                self.address,
                source,
            )
            return self._last_reading

        try:
            # Bounded so a hung connect or disconnect can't hold the plug's
            # connection lock (and block on/off commands) indefinitely.
            encrypted = self._api.encrypted
            if encrypted:
                read = _read_one_notification_encrypted(ble_device, self._api)
            else:
                read = _read_one_notification(ble_device)
            reading = await asyncio.wait_for(read, timeout=H5086_POLL_TIMEOUT_S)
        except TimeoutError:
            _LOGGER.debug(
                "H5086 poll [%s] (%s): gave up after %ss",
                self.address,
                source,
                H5086_POLL_TIMEOUT_S,
            )
            return self._last_reading
        except Exception as err:  # noqa: BLE001 - any BLE failure just skips this poll
            _LOGGER.debug(
                "H5086 poll [%s] (%s): failed (%s)", self.address, source, err
            )
            return self._last_reading

        if reading is None:
            _LOGGER.debug(
                "H5086 poll [%s] (%s): no notification within %.1fs",
                self.address,
                source,
                H5086_NOTIFY_TIMEOUT_S,
            )
            if not encrypted:
                self._empty_plaintext_polls += 1
                if self._empty_plaintext_polls >= 2:
                    await self._api.maybe_switch_to_encrypted()
            return self._last_reading

        self._empty_plaintext_polls = 0
        self._last_reading = reading
        self._last_successful_poll = time.monotonic()
        _LOGGER.debug(
            "H5086 poll [%s] (%s): V=%.2f I=%.3f P=%.2f E=%.1fWh PF=%d%%",
            self.address,
            source,
            reading.voltage_v,
            reading.current_a,
            reading.power_w,
            reading.accum_wh,
            reading.power_factor_pct,
        )
        return self._last_reading


async def _read_one_notification_encrypted(
    ble_device: BLEDevice, api: GoveePlugH5086
) -> H5086PowerReading | None:
    """Newer firmware: open the encrypted e7 session, authenticate, and capture
    the next ee19 frame (decrypted by the session)."""
    client = await establish_connection(
        BleakClientWithServiceCache,
        ble_device,
        ble_device.name or ble_device.address,
        max_attempts=3,
        use_services_cache=True,
    )
    done: asyncio.Future[H5086PowerReading] = asyncio.get_running_loop().create_future()

    async def on_message(_sender, msg: bytearray) -> None:
        raw = bytes(msg)
        if done.done():
            return
        try:
            reading = decode_h5086_notification(raw)
        except InvalidPowerPacket:
            _LOGGER.debug(
                "H5086 %s encrypted session, non-power message: %s",
                ble_device.address,
                raw.hex(),
            )
            return
        done.set_result(reading)

    session = _H5083Session(client)
    session.on_message = on_message
    try:
        await session.start()
        if not auth_accepted(await session.auth(api.token)):
            api.report_auth_rejected()
            return None
        # Unlike older firmware, the plug only sends power data on request.
        # Re-ask every couple of seconds in case a request or reply is lost.
        request = _h5083_encrypt(session.key, GoveePlugH5086.MSG_GET_POWER)
        deadline = time.monotonic() + H5086_NOTIFY_TIMEOUT_S
        while not done.done() and time.monotonic() < deadline:
            await client.write_gatt_char(session.SEND, request, response=False)
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(asyncio.shield(done), timeout=2)
        return done.result() if done.done() else None
    finally:
        with contextlib.suppress(Exception):
            await client.stop_notify(GoveePlugH5086.RECV_CHARACTERISTIC_UUID)
        with contextlib.suppress(Exception):
            await client.disconnect()


async def _read_one_notification(ble_device: BLEDevice) -> H5086PowerReading | None:
    """Connect, capture the next valid ee19 notification, disconnect."""
    client = await establish_connection(
        BleakClientWithServiceCache,
        ble_device,
        ble_device.name or ble_device.address,
        max_attempts=3,
        use_services_cache=True,
    )

    done: asyncio.Future[H5086PowerReading] = asyncio.get_running_loop().create_future()

    def on_notify(_char, data: bytearray) -> None:
        if done.done():
            return
        try:
            reading = decode_h5086_notification(bytes(data))
        except InvalidPowerPacket as err:
            _LOGGER.debug(
                "Discarding undecodable notification from %s: %s (%s)",
                ble_device.address,
                err,
                bytes(data).hex(),
            )
            return
        done.set_result(reading)

    try:
        await client.start_notify(GoveePlugH5086.RECV_CHARACTERISTIC_UUID, on_notify)
        # A zero-filled write nudges the plug to push a notification sooner.
        with contextlib.suppress(BleakError):
            await client.write_gatt_char(
                GoveePlugH5086.SEND_CHARACTERISTIC_UUID, bytes(20), response=False
            )
        try:
            return await asyncio.wait_for(done, timeout=H5086_NOTIFY_TIMEOUT_S)
        except TimeoutError:
            return None
    finally:
        with contextlib.suppress(Exception):
            await client.stop_notify(GoveePlugH5086.RECV_CHARACTERISTIC_UUID)
        with contextlib.suppress(Exception):
            await client.disconnect()
