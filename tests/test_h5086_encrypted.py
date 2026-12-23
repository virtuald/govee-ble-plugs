"""Tests for H5086 plugs whose firmware speaks the encrypted (H5083-style) protocol.

Some H5086 plugs (BLE name GVH5086xxxx, seen on four units in one home) ignore
the plaintext ``aa b1`` pairing request entirely. They answer the H5083 ``e7``
handshake instead, then reply ``aa b1 00`` until the plug's button is pressed.
The on/off commands are still the H5086 ones (``33 01 00`` / ``33 01 01``),
just encrypted with the session key.

The integration directory name contains a hyphen, so modules are loaded from
their file paths; ``homeassistant.exceptions`` is stubbed so plugs.py imports
without Home Assistant installed.
"""

from __future__ import annotations

import asyncio
import importlib.util
import os
import pathlib
import sys
import types

import pytest

_PKG_DIR = (
    pathlib.Path(__file__).parent.parent / "custom_components" / "govee-ble-plugs"
)
_PKG = "govee_ble_plugs_under_test"


def _load(name: str) -> types.ModuleType:
    if "homeassistant.exceptions" not in sys.modules:
        ha = types.ModuleType("homeassistant")
        exc = types.ModuleType("homeassistant.exceptions")
        exc.ConfigEntryError = type("ConfigEntryError", (Exception,), {})
        ha.exceptions = exc
        sys.modules.setdefault("homeassistant", ha)
        sys.modules["homeassistant.exceptions"] = exc
    if _PKG not in sys.modules:
        pkg = types.ModuleType(_PKG)
        pkg.__path__ = [str(_PKG_DIR)]
        sys.modules[_PKG] = pkg
    full = f"{_PKG}.{name}"
    if full not in sys.modules:
        spec = importlib.util.spec_from_file_location(full, _PKG_DIR / f"{name}.py")
        module = importlib.util.module_from_spec(spec)
        module.__package__ = _PKG
        sys.modules[full] = module
        spec.loader.exec_module(module)
    return sys.modules[full]


plugs = _load("plugs")

# Raw power notifications captured from an encrypted-firmware H5086. Unlike the
# older "AES first block only" reading, the whole 20 bytes are an H5083 frame:
# the 4-byte tail is RC4 and the frame checksum is valid.
CAPTURED_FRAMES = [
    "29f347b268f13bf0daf72acae24d8d7968ee406c",
    "9314b996a86948768bb62356ceaa4a5268ee4032",
]


@pytest.mark.parametrize("hex_frame", CAPTURED_FRAMES)
def test_captured_frames_are_h5083_frames(hex_frame: str) -> None:
    p = plugs._h5083_decrypt(plugs.H5083_STATIC_KEY, bytes.fromhex(hex_frame))
    assert plugs._valid(p)
    assert p[:2] == b"\xee\x19"


def test_h5086_pairer_selected_for_h5086() -> None:
    async def run():
        return plugs.get_pair_by_model("H5086", object())

    pairer = asyncio.run(run())
    assert isinstance(pairer, plugs.GoveePlugH5086Pairer)
    assert pairer.encrypted is False


def test_api_carries_encrypted_flag() -> None:
    assert plugs.get_api_by_model("H5086", object(), "00", True)._encrypted is True
    assert plugs.get_api_by_model("H5086", object(), "00")._encrypted is False


class _FakeDevice:
    name = "GVH5086TEST"
    address = "98:17:3C:00:00:00"


class _FakeClient:
    """Minimal BleakClient stand-in that can play either firmware flavour."""

    def __init__(self, encrypted_firmware: bool, button_pressed: bool = True) -> None:
        self.encrypted_firmware = encrypted_firmware
        self.button_pressed = button_pressed
        self.is_connected = True
        self.callback = None
        self.writes: list[bytes] = []
        self.session_key = os.urandom(16)
        self.token = bytes(range(16))

    async def start_notify(self, _uuid, callback) -> None:
        self.callback = callback

    async def stop_notify(self, _uuid) -> None:
        self.callback = None

    async def disconnect(self) -> None:
        self.is_connected = False

    def _reply(self, key: bytes, *head: int) -> None:
        frame = plugs._h5083_encrypt(key, plugs._frame(*head))
        asyncio.get_running_loop().call_soon(self.callback, None, bytearray(frame))

    async def write_gatt_char(self, _uuid, data: bytes, response=None) -> None:
        if not self.is_connected:
            raise OSError("not connected")
        data = bytes(data)
        self.writes.append(data)
        if not self.encrypted_firmware:
            return  # stays silent, like an older plug that wants a plaintext flow
        for key in (plugs.H5083_STATIC_KEY, self.session_key):
            p = plugs._h5083_decrypt(key, data)
            if plugs._valid(p):
                break
        else:
            return  # plaintext frame: encrypted firmware ignores it
        if p[:2] == b"\xe7\x01":
            self._reply(plugs.H5083_STATIC_KEY, 0xE7, 0x01, *self.session_key)
        elif p[:2] == b"\xe7\x02":
            self._reply(plugs.H5083_STATIC_KEY, 0xE7, 0x02)
        elif p[:2] == b"\xaa\xb1":
            if self.button_pressed:
                self._reply(self.session_key, 0xAA, 0xB1, 0x01, *self.token)
            else:
                self._reply(self.session_key, 0xAA, 0xB1, 0x00)


async def _pair(monkeypatch, client: _FakeClient, connects: list | None = None):
    async def fake_connect(_device, _uuid):
        if connects is not None:
            connects.append(client)
        client.is_connected = True
        return client

    monkeypatch.setattr(plugs, "_connect", fake_connect)
    monkeypatch.setattr(plugs.GoveePlugH5083Pairer, "PAIR_POLL_S", 0.05)
    pairer = plugs.GoveePlugH5086Pairer(_FakeDevice())
    await pairer.begin()
    return pairer


def test_encrypted_firmware_pairs_with_handshake(monkeypatch) -> None:
    async def run():
        client = _FakeClient(encrypted_firmware=True)
        pairer = await _pair(monkeypatch, client)
        token = await asyncio.wait_for(pairer.finish(), 5)
        return pairer, client, token

    pairer, client, token = asyncio.run(run())
    assert pairer.encrypted is True
    assert token == client.token.hex()


def test_plaintext_firmware_falls_back(monkeypatch) -> None:
    async def run():
        client = _FakeClient(encrypted_firmware=False)
        pairer = await _pair(monkeypatch, client)
        return pairer, client

    pairer, client = asyncio.run(run())
    assert pairer.encrypted is False
    # the last write is the plaintext get-auth-key request
    assert client.writes[-1] == plugs.GoveePlugH5086.MSG_GET_AUTH_KEY


def test_pairing_survives_a_dropped_connection(monkeypatch) -> None:
    """The plug drops the link while waiting for the button; pairing reconnects."""

    async def run():
        client = _FakeClient(encrypted_firmware=True, button_pressed=False)
        connects: list = []
        pairer = await _pair(monkeypatch, client, connects)
        await asyncio.sleep(0.2)
        client.is_connected = False  # link lost before the button press
        client.button_pressed = True
        token = await asyncio.wait_for(pairer.finish(), 5)
        return client, connects, token

    client, connects, token = asyncio.run(run())
    assert len(connects) >= 2
    assert token == client.token.hex()


def test_finish_times_out_then_retry_succeeds(monkeypatch) -> None:
    """No button press: finish() returns None (form shows an error) and the
    pairer keeps asking, so pressing the button and submitting again works."""

    async def run():
        monkeypatch.setattr(plugs.GoveePlugH5083Pairer, "PAIR_FINISH_TIMEOUT_S", 0.3)
        client = _FakeClient(encrypted_firmware=True, button_pressed=False)
        pairer = await _pair(monkeypatch, client)
        first = await pairer.finish()
        client.button_pressed = True
        second = await pairer.finish()
        return client, first, second

    client, first, second = asyncio.run(run())
    assert first is None
    assert second == client.token.hex()


def test_cancel_stops_polling(monkeypatch) -> None:
    async def run():
        client = _FakeClient(encrypted_firmware=True, button_pressed=False)
        pairer = await _pair(monkeypatch, client)
        await asyncio.sleep(0.2)
        pairer.cancel()
        await asyncio.sleep(0.05)
        n = len(client.writes)
        await asyncio.sleep(0.3)
        return n, len(client.writes)

    before, after = asyncio.run(run())
    assert before == after
