# Govee BLE Smart Plug Integration for HomeAssistant

![Govee Logo](assets/govee-logo.png)

Control your Govee Smart Plugs via BLE directly from HomeAssistant!

## Features

- 🚀 **Direct BLE Control**: No need for middlewares or bridges. Connect and control your Govee devices directly through Bluetooth Low Energy.

Supported devices:

* H5080 Smart Plug
* H5082 Dual Smart Plug
* H5083 Smart Plug
* H5086 Smart Plug with Energy Monitoring (on/off plus voltage, current, power, energy and power factor sensors)

## Configuration

### What is needed

For Direct BLE Control:
- Before you begin, make certain HomeAssistant can access BLE on your platform. Ensure your HomeAssistant instance is granted permissions to utilize the Bluetooth Low Energy of your host machine.

## Usage

With the integration setup, your Govee devices will appear as entities within HomeAssistant. All you need to do is select your device model when adding it.

## Installation

* The installation is done inside [HACS](https://hacs.xyz/) (Home Assistant Community Store). If you don't have HACS, you must install it before adding this integration. [Installation instructions here.](https://hacs.xyz/docs/setup/download)
* At the present moment this integration has not been published to HACS, but you can still install it as a custom integration. See https://www.hacs.xyz/docs/faq/custom_repositories/ for details

### H5083 pairing

The H5083 encrypts its Bluetooth traffic. When the pairing screen appears, Home Assistant connects
to the plug and its light starts flashing; press the plug's button, then click Submit. Each pairing
issues a new auth key, so pairing in Home Assistant stops the Govee app from controlling the plug
over Bluetooth (and re-pairing in the app stops Home Assistant).

### H5086 pairing

H5086 plugs ship with two firmware flavours, and pairing detects which one it is talking to:

* **Older firmware** takes plaintext frames. Pairing works like the H5080/H5082.
* **Newer firmware** ignores plaintext frames and only answers the encrypted H5083-style
  handshake. After the handshake the plug waits for its button: when the pairing screen appears,
  press the plug's button, then click Submit. On/off commands use the same encrypted session.

The result is stored in the config entry, so it is only detected once. As with the H5083, pairing in
Home Assistant issues a new auth key, which stops the Govee app from controlling the plug over
Bluetooth (Wi-Fi/cloud control is not affected).

If an older version of this integration failed to pair an H5086 with
`Characteristic 00010203-0405-0607-0809-0a0b0c0d2b11 was not found`, that was this newer firmware.
Connections now also refresh a stale Bluetooth GATT cache once when that characteristic is missing.

### H5086 energy monitoring

H5086 plugs also get five sensors: voltage (V), current (A), power (W), power factor (%) and
energy (Wh). Energy is a `total_increasing` sensor, so it can be added to the Energy dashboard.

The plug only reports these over a BLE notification, so the integration connects, captures one
reading and disconnects every 30 seconds. Reading power data doesn't need the pairing key, but
on/off commands and power polls share the plug's single Bluetooth connection, so a toggle made
during a poll can take a couple of seconds to apply.

## Troubleshooting for BLE

If you're facing issues with the integration, consider the following steps:

1. **Check BLE Connection**: 
   
   Ensure that the Govee device is within the Bluetooth range of your HomeAssistant host machine.

2. **Model Check**:

   Check that you are using a supported device

3. **Logs**:

   HomeAssistant logs can provide insights into any issues. Navigate to `Configuration > Logs` to review any error messages related to the Govee integration.

---

## Support & Contribution

- **Found an Issue?**

   Raise it in the [Issues section](https://github.com/virtuald/govee_ble_plugs/issues) of this repository.

- **Device support**:

   I do not plan to add support for devices that I do not own, but I'm happy to accept support for new devices.

- **Contributions**:

   I am happy to accept contributions to improve this integration or add new local-only devices. I will not accept cloud-based integrations.


Credit
------

H5080 and H5086 support would not have been possible without the scripts from https://github.com/egold555/Govee-Reverse-Engineering (and if you want to add support for more devices then this is a good place to start!).

This integration was inspired by https://github.com/Beshelmek/govee_ble_lights/ and I started writing this based on its code, but I eventually just copied a bunch of code from the [keymitt_ble integration](https://github.com/home-assistant/core/tree/dev/homeassistant/components/keymitt_ble) since it was much closer to what actually needed to be accomplished.

H5086 energy monitoring is ported from [govee-h5086-homeassistant](https://github.com/haileyok/govee-h5086-homeassistant) by Hailey Elizabeth (MIT license, see [NOTICE](NOTICE)), which worked out how to decode the plug's power notifications.

This integration is available under the Apache 2.0 license.
