from __future__ import annotations
from datetime import timedelta
from homeassistant.components import bluetooth
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_ACCESS_TOKEN, CONF_ADDRESS, CONF_MODEL, Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers.event import async_track_time_interval
from .const import CONF_ENCRYPTED, DOMAIN
from .coordinator import GoveePlugDataUpdateCoordinator
from .h5086_coordinator import H5086PowerCoordinator

from .plugs import GoveePlugApi, GoveePlugH5086, GoveePlugH5080Encrypted, get_api_by_model

PLATFORMS: list[str] = [Platform.SWITCH, Platform.SENSOR]


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    hass.data.setdefault(DOMAIN, {})
    model: str = entry.data[CONF_MODEL]
    token: str = entry.data[CONF_ACCESS_TOKEN]
    bdaddr: str = entry.data[CONF_ADDRESS]
    ble_device = bluetooth.async_ble_device_from_address(hass, bdaddr, connectable=True)
    if not ble_device:
        raise ConfigEntryNotReady(f"Could not find Govee {model} with address {bdaddr}")

    api: GoveePlugApi = get_api_by_model(
        model, ble_device, token, entry.data.get(CONF_ENCRYPTED, False)
    )

    coordinator = GoveePlugDataUpdateCoordinator(hass, api=api, ble_device=ble_device)

    if model == GoveePlugH5086.MODEL:
        assert isinstance(api, GoveePlugH5086)
        power = H5086PowerCoordinator(hass, entry, ble_device, api)

        def _protocol_changed(encrypted: bool) -> None:
            # Persist so the plug keeps using the right protocol after a restart.
            hass.config_entries.async_update_entry(
                entry, data={**entry.data, CONF_ENCRYPTED: encrypted}
            )

        api.on_protocol_change = _protocol_changed
        api.on_auth_rejected = lambda: entry.async_start_reauth(hass)
        await power.async_init()
        coordinator.power_coordinator = power
        entry.async_on_unload(power.async_start())
        entry.async_on_unload(power.async_stop_fallback)

    hass.data[DOMAIN][entry.entry_id] = coordinator

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(coordinator.async_start())

    if isinstance(api, GoveePlugH5080Encrypted):
        async def _poll_h5080(_now):
            if await api.async_query_status():
                coordinator.async_update_listeners()

        entry.async_on_unload(
            async_track_time_interval(
                hass, _poll_h5080, timedelta(seconds=15)
            )
        )

    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Handle removal of an entry."""
    if unload_ok := await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        hass.data[DOMAIN].pop(entry.entry_id)

    return unload_ok
