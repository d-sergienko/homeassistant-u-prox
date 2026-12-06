"""Sensors: health, battery and radio signal of controllers and doors."""

from __future__ import annotations

from dataclasses import dataclass, replace
from enum import IntEnum

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .api import BatteryLevel, HealthStatus, ItemKind, SignalStrength
from .coordinator import UProxConfigEntry
from .entity import UProxDescribedEntity, UProxEntityDescription, async_add_dynamic_entities

PARALLEL_UPDATES = 0


def _option(member: IntEnum) -> str:
    return member.name.lower()


def _options(enum: type[IntEnum]) -> list[str]:
    return [_option(member) for member in enum]


@dataclass(frozen=True, kw_only=True)
class UProxSensorDescription(SensorEntityDescription, UProxEntityDescription):
    """Description of a sensor whose value is a member of an enum."""


CONTROLLER_HEALTH = UProxSensorDescription(
    key="health",
    translation_key="health",
    kind=ItemKind.CONTROLLER,
    options=_options(HealthStatus),
    value_fn=lambda item: item.health,
)

SENSORS: tuple[UProxSensorDescription, ...] = (
    CONTROLLER_HEALTH,
    UProxSensorDescription(
        key="battery",
        translation_key="battery_level",
        kind=ItemKind.CONTROLLER,
        options=_options(BatteryLevel),
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda controller: controller.battery_level,
        exists_fn=lambda controller: controller.battery_controlled,
    ),
    UProxSensorDescription(
        key="signal",
        translation_key="signal_strength",
        kind=ItemKind.CONTROLLER,
        options=_options(SignalStrength),
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value_fn=lambda controller: controller.signal_strength,
        exists_fn=lambda controller: controller.signal_strength is not SignalStrength.UNKNOWN,
    ),
    replace(CONTROLLER_HEALTH, kind=ItemKind.DOOR, entity_category=EntityCategory.DIAGNOSTIC),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: UProxConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up sensors."""
    coordinator = entry.runtime_data.coordinator
    async_add_dynamic_entities(
        entry,
        async_add_entities,
        lambda snapshot: UProxEnumSensor.build(coordinator, snapshot, SENSORS),
    )


class UProxEnumSensor(UProxDescribedEntity, SensorEntity):
    """A sensor of a controller or of a door."""

    _attr_device_class = SensorDeviceClass.ENUM
    entity_description: UProxSensorDescription

    @property
    def native_value(self) -> str:
        return _option(self.value)
