"""Tests for the H5086 power notification decoder.

Packet fixtures for the AES-encrypted form are from
haileyok/govee-h5086-homeassistant (MIT, see NOTICE); the plaintext ones were
captured from a plug whose firmware sends the record unencrypted.

The integration directory name contains a hyphen, so it can't be imported as
a normal package; the modules are loaded from their file paths instead.
"""

from __future__ import annotations

import importlib.util
import pathlib
import sys
import types

import pytest
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

_PKG_DIR = (
    pathlib.Path(__file__).parent.parent / "custom_components" / "govee-ble-plugs"
)
_PKG = "govee_ble_plugs_under_test"


def _load(name: str) -> types.ModuleType:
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


const = _load("const")
power = _load("h5086_power")

# (hex packet, (time_on_s, accum_wh, voltage_v, current_a, power_w, power_factor_pct))
KNOWN_PACKETS = [
    # AES-encrypted firmware
    ("2e93d26cdde9ceeee2b88c2ad9e8d03368ee4034", (2459, 2.9, 119.91, 0.05, 4.26, 68)),
    (
        "39fbaa1dd8d048759bbf90517748e6e368ee4067",
        (12310, 731.1, 120.05, 0.37, 43.24, 96),
    ),
    ("c85b67fe6b8b434cff7363e21355b7ba68ee40ea", (1278, 0.0, 121.83, 0.0, 0.0, 0)),
    # plaintext firmware
    ("ee1900585f0000182ec10018000b3f6300000048", (22623, 2.4, 119.69, 0.24, 28.79, 99)),
    ("ee190058640000192ec10018000b46630000000b", (22628, 2.5, 119.69, 0.24, 28.86, 99)),
    # firmware 1.00.43: reply to an aa19 request, after session decryption (outlet off)
    ("aa1900003c0000012fb500000000000000000014", (60, 0.1, 122.13, 0.0, 0.0, 0)),
]


@pytest.mark.parametrize(("hex_packet", "expected"), KNOWN_PACKETS)
def test_decode_known_packets(hex_packet: str, expected: tuple) -> None:
    r = power.decode_h5086_notification(bytes.fromhex(hex_packet))
    time_on_s, accum_wh, voltage_v, current_a, power_w, pf = expected
    assert r.time_on_s == time_on_s
    assert r.accum_wh == pytest.approx(accum_wh, abs=0.1)
    assert r.voltage_v == pytest.approx(voltage_v, abs=0.01)
    assert r.current_a == pytest.approx(current_a, abs=0.01)
    assert r.power_w == pytest.approx(power_w, abs=0.01)
    assert r.power_factor_pct == pf


def test_rejects_wrong_length() -> None:
    with pytest.raises(power.InvalidPowerPacket, match="20-byte"):
        power.decode_h5086_notification(b"\x00" * 19)


def test_rejects_nudge_echo() -> None:
    """The all-zero frame the plug echoes after our nudge write isn't a reading."""
    with pytest.raises(power.InvalidPowerPacket, match="!= ee19"):
        power.decode_h5086_notification(b"\x00" * 20)


def test_plaintext_needs_valid_checksum() -> None:
    """A plaintext-looking frame with a bad checksum isn't trusted as plaintext."""
    good = bytearray.fromhex("ee1900585f0000182ec10018000b3f6300000048")
    good[19] ^= 0x01
    with pytest.raises(power.InvalidPowerPacket):
        power.decode_h5086_notification(bytes(good))


def test_rejects_implausible_voltage() -> None:
    plaintext = (
        b"\xee\x19"
        + (0).to_bytes(3, "big")  # time on
        + (0).to_bytes(3, "big")  # energy
        + (65000).to_bytes(2, "big")  # 650.00 V
        + (0).to_bytes(2, "big")  # current
        + (0).to_bytes(3, "big")  # power
        + b"\x00"  # power factor
    )
    encryptor = Cipher(algorithms.AES(const.GOVEE_H5086_PSK), modes.ECB()).encryptor()
    packet = encryptor.update(plaintext) + encryptor.finalize() + b"\x68\xee\x40\x00"
    with pytest.raises(power.InvalidPowerPacket, match="implausible voltage"):
        power.decode_h5086_notification(packet)
