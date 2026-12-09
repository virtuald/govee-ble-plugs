DOMAIN = "govee-ble-plugs"
MANUFACTURER = "Govee"

# Config entry flag: the plug answered the encrypted e7 key exchange when it was
# paired (newer Govee firmware), so control must go through an encrypted session.
CONF_ENCRYPTED = "encrypted"

# --- H5086 power-monitoring (ported from haileyok/govee-h5086-homeassistant, MIT) ---
#
# AES-128-ECB pre-shared key used by every H5086 to encrypt its periodic power
# status notification. This is the *same* 16-byte string as H5083_STATIC_KEY in
# plugs.py - confirmed to be a real Govee-wide constant, not a coincidence - but
# the two are kept as separate named constants on purpose: H5083 only uses it to
# *bootstrap* a per-connection session key (see _H5083Session in plugs.py), while
# H5086 uses it directly, forever, as the permanent key for every status frame.
# Conflating the two would be a correctness bug even though the bytes match.
GOVEE_H5086_PSK = b"MakingLifeSmarte"

# How long to wait for the first valid power notification after subscribing.
# The plug pushes one roughly every 5s, so 8s buys a full cycle plus margin.
H5086_NOTIFY_TIMEOUT_S = 8.0

# Upper bound for one whole poll (connect with retries, read, disconnect).
H5086_POLL_TIMEOUT_S = 90

# Default/min/max power-sensor poll cadence (seconds), configurable via options flow.
H5086_DEFAULT_SCAN_INTERVAL = 30
H5086_MIN_SCAN_INTERVAL = 10
H5086_MAX_SCAN_INTERVAL = 3600
CONF_H5086_SCAN_INTERVAL = "h5086_scan_interval"
