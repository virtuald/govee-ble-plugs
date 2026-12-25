"""Decode Govee H5086 BLE status notifications into power readings.

Ported from haileyok/govee-h5086-homeassistant
(https://github.com/haileyok/govee-h5086-homeassistant), MIT licensed,
Copyright (c) 2026 Hailey Elizabeth. See NOTICE for the full license text.

Each H5086 plug emits a 20-byte notification on the RECV characteristic every
~5 seconds while connected. The first 16 bytes are an AES-128-ECB block; the
trailing 4 bytes are a plaintext marker plus a one-byte tag.

Decrypted plaintext follows the documented H5080 ``ee19`` format:

    ee19 <time_on:3B BE> <accum_0.1Wh:3B BE> <volt_0.01V:2B BE>
         <amp_0.01A:2B BE> <pow_0.01W:3B BE> <pf_pct:1B>

The AES key is the fixed pre-shared key shared by every H5086 - there's no
per-device key derivation (see GOVEE_H5086_PSK in const.py).

Some firmware sends the same ``ee19`` record unencrypted instead, as a normal
Govee frame whose last byte is the XOR checksum of the first 19. Both forms
are accepted.

Newer firmware (seen on 1.00.43) only reports power when asked: it answers an
``aa19`` request, sent through the encrypted session, with ``aa19`` plus the
same payload. Decrypted by the session, that is a plaintext frame too.
"""

from __future__ import annotations

import dataclasses

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from .const import GOVEE_H5086_PSK


@dataclasses.dataclass(frozen=True)
class H5086PowerReading:
    """Decoded power-monitoring sample from an H5086 plug.

    Units:
    - ``time_on_s``: seconds, integer
    - ``accum_wh``: watt-hours, float (resolution 0.1 Wh)
    - ``voltage_v``: volts RMS, float (resolution 0.01 V)
    - ``current_a``: amps RMS, float (resolution 0.01 A)
    - ``power_w``: watts (real power), float (resolution 0.01 W)
    - ``power_factor_pct``: integer percent, 0-100
    """

    time_on_s: int
    accum_wh: float
    voltage_v: float
    current_a: float
    power_w: float
    power_factor_pct: int


class InvalidPowerPacket(ValueError):
    """Raised when a notification can't be decoded as an ee19 power record."""


# ee19: power record pushed by older firmware (plaintext or AES under the PSK).
# aa19: reply to the aa19 power request on newer firmware (seen on 1.00.43),
# delivered through the encrypted session; same payload layout.
_PLAINTEXT_HEADERS = (b"\xee\x19", b"\xaa\x19")


def _xor_checksum(data: bytes) -> int:
    checksum = 0
    for b in data:
        checksum ^= b
    return checksum


def _decrypt_first_block(ciphertext: bytes) -> bytes:
    decryptor = Cipher(algorithms.AES(GOVEE_H5086_PSK), modes.ECB()).decryptor()
    return decryptor.update(ciphertext) + decryptor.finalize()


def decode_h5086_notification(raw: bytes) -> H5086PowerReading:
    """Decode a 20-byte H5086 BLE notification into an ``H5086PowerReading``.

    Raises ``InvalidPowerPacket`` if the input is the wrong length or the
    decrypted plaintext does not begin with the ``ee19`` marker. Sanity-checks
    the decoded fields against physically plausible ranges - voltage 50-300 V,
    current 0-20 A, power-factor 0-100 - because a wrong key or a torn packet
    typically produces wild values rather than a clean decode error.
    """
    if len(raw) != 20:
        raise InvalidPowerPacket(f"expected 20-byte packet, got {len(raw)}")

    if raw[:2] in _PLAINTEXT_HEADERS and _xor_checksum(raw[:19]) == raw[19]:
        plaintext = raw[:16]
    else:
        plaintext = _decrypt_first_block(raw[:16])
    if plaintext[:2] not in _PLAINTEXT_HEADERS:
        raise InvalidPowerPacket(
            f"decrypted header {plaintext[:2].hex()} != ee19; key wrong or packet corrupt"
        )

    reading = H5086PowerReading(
        time_on_s=int.from_bytes(plaintext[2:5], "big"),
        accum_wh=int.from_bytes(plaintext[5:8], "big") / 10.0,
        voltage_v=int.from_bytes(plaintext[8:10], "big") / 100.0,
        current_a=int.from_bytes(plaintext[10:12], "big") / 100.0,
        power_w=int.from_bytes(plaintext[12:15], "big") / 100.0,
        power_factor_pct=plaintext[15],
    )

    # Defence against silent miscoding: a plausible-shape header with garbage
    # bytes shouldn't propagate as a "reading" to HA's energy dashboard.
    if not (50.0 <= reading.voltage_v <= 300.0):
        raise InvalidPowerPacket(f"implausible voltage {reading.voltage_v} V")
    if not (0.0 <= reading.current_a <= 20.0):
        raise InvalidPowerPacket(f"implausible current {reading.current_a} A")
    if not (0 <= reading.power_factor_pct <= 100):
        raise InvalidPowerPacket(f"implausible PF {reading.power_factor_pct}%")
    return reading
