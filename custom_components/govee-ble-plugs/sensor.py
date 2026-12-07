"""Power-monitoring sensor entities for the Govee H5086.

Sensor descriptions ported from haileyok/govee-h5086-homeassistant
(https://github.com/haileyok/govee-h5086-homeassistant), MIT licensed,
Copyright (c) 2026 Hailey Elizabeth. See NOTICE for the full license text.

Only H5086 entries get these entities; other plug models have no power
metering hardware.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Callable

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    PERCENTAGE,
    UnitOfElectricCurrent,
    UnitOfElectricPotential,
    UnitOfEnergy,
    UnitOfPower,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN, MANUFACTURER
from .coordinator import GoveePlugDataUpdateCoordinator
from .h5086_coordinator import H5086PowerCoordinator
from .h5086_power import H5086PowerReading


@dataclasses.dataclass(frozen=True, kw_only=True)
class H5086SensorDescription(SensorEntityDescription):
    """Describes one H5086 sensor and how to pull its value from a reading."""

    value_fn: Callable[[H5086PowerReading], float | int]


SENSORS: tuple[H5086SensorDescription, ...] = (
    H5086SensorDescription(
        key="voltage",
        device_class=SensorDeviceClass.VOLTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfElectricPotential.VOLT,
        suggested_display_precision=2,
        value_fn=lambda r: r.voltage_v,
    ),
    H5086SensorDescription(
        key="current",
        device_class=SensorDeviceClass.CURRENT,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfElectricCurrent.AMPERE,
        suggested_display_precision=3,
        value_fn=lambda r: r.current_a,
    ),
    H5086SensorDescription(
        key="power",
        device_class=SensorDeviceClass.POWER,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfPower.WATT,
        suggested_display_precision=2,
        value_fn=lambda r: r.power_w,
    ),
    H5086SensorDescription(
        key="energy",
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL_INCREASING,
        native_unit_of_measurement=UnitOfEnergy.WATT_HOUR,
        suggested_display_precision=1,
        value_fn=lambda r: r.accum_wh,
    ),
    H5086SensorDescription(
        key="power_factor",
        device_class=SensorDeviceClass.POWER_FACTOR,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=PERCENTAGE,
        suggested_display_precision=0,
        value_fn=lambda r: r.power_factor_pct,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    """Set up H5086 power sensors, if this entry has a power coordinator."""
    coordinator: GoveePlugDataUpdateCoordinator = hass.data[DOMAIN][entry.entry_id]
    power = coordinator.power_coordinator
    if power is None:
        return
    async_add_entities(
        H5086PowerSensor(power, entry, coordinator.api.MODEL, description)
        for description in SENSORS
    )


class H5086PowerSensor(SensorEntity):
    """A single sensor pulling its value off the latest H5086PowerReading.

    Bound to the coordinator manually rather than via ``CoordinatorEntity``:
    ``ActiveBluetoothDataUpdateCoordinator`` has no ``last_update_success``,
    which ``CoordinatorEntity`` expects.
    """

    entity_description: H5086SensorDescription
    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(
        self,
        coordinator: H5086PowerCoordinator,
        config_entry: ConfigEntry,
        model: str,
        description: H5086SensorDescription,
    ) -> None:
        self._coordinator = coordinator
        self.entity_description = description
        self._attr_unique_id = f"{coordinator.address}-{description.key}"
        self._attr_device_info = DeviceInfo(
            connections={(dr.CONNECTION_BLUETOOTH, coordinator.address)},
            identifiers={(DOMAIN, coordinator.address)},
            manufacturer=MANUFACTURER,
            model=model,
            name=config_entry.title,
        )

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(
            self._coordinator.async_add_listener(self._handle_coordinator_update)
        )

    @callback
    def _handle_coordinator_update(self) -> None:
        self.async_write_ha_state()

    @property
    def available(self) -> bool:
        # Tied to poll success, not advertisement presence: the fallback timer
        # can refresh data even when advertisements are sparse.
        return (
            self._coordinator.last_reading is not None
            and self._coordinator.is_recently_polled
        )

    @property
    def native_value(self) -> float | int | None:
        reading = self._coordinator.last_reading
        if reading is None:
            return None
        return self.entity_description.value_fn(reading)
