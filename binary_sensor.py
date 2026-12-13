from homeassistant.components.binary_sensor import BinarySensorEntity, BinarySensorDeviceClass
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from .const import (
    DOMAIN,
    FIRE_AND_ALARM_CODES,
    TECHNO_VIOLATION_CODES,
    TECHNO_THRESHOLD_NUM,
    FAULT_CODES,
    ADC_PROFILE_TECHNO,
)


async def async_setup_entry(hass, entry, async_add_entities):
    coordinator = hass.data[DOMAIN][entry.entry_id]
    entities = [ForionObjectFaultSensor(coordinator, entry.entry_id)]
    for n_sh in sorted(coordinator.zones_meta.keys()):
        profile = coordinator.zone_profiles.get(n_sh, "")
        if profile == ADC_PROFILE_TECHNO:
            entities.append(ForionZoneTechnoSensor(coordinator, entry.entry_id, n_sh))
        else:
            entities.append(ForionZoneFireSensor(coordinator, entry.entry_id, n_sh))
        entities.append(ForionZoneFaultSensor(coordinator, entry.entry_id, n_sh))
    async_add_entities(entities)


class ForionObjectFaultSensor(CoordinatorEntity, BinarySensorEntity):
    """Сводный датчик наличия любых неисправностей по объекту."""

    _attr_device_class = BinarySensorDeviceClass.PROBLEM

    def __init__(self, coordinator, entry_id: str):
        super().__init__(coordinator)
        self._attr_unique_id = f"{entry_id}_object_fault"
        self._attr_name = f"{coordinator.name} Неисправности"
        self._attr_device_info = coordinator.device_info

    @property
    def is_on(self) -> bool:
        zones = (self.coordinator.data or {}).get("zones", {})
        return any(code in FAULT_CODES for code in zones.values())


class ForionZoneFireSensor(CoordinatorEntity, BinarySensorEntity):
    """Датчик пожара / тревоги зоны."""

    _attr_device_class = BinarySensorDeviceClass.SMOKE

    def __init__(self, coordinator, entry_id: str, n_sh: int):
        super().__init__(coordinator)
        self._n_sh = n_sh
        meta = coordinator.zones_meta.get(n_sh, {})
        self._attr_unique_id = f"{entry_id}_zone_fire_{n_sh}"
        self._attr_name = f"{coordinator.name} Зона {n_sh} ({meta.get('dev', '?')}/{meta.get('num', '?')}) Пожар"
        self._attr_device_info = coordinator.device_info

    @property
    def is_on(self) -> bool | None:
        zones = (self.coordinator.data or {}).get("zones", {})
        if self._n_sh not in zones:
            return None
        return zones[self._n_sh] in FIRE_AND_ALARM_CODES


class ForionZoneTechnoSensor(CoordinatorEntity, BinarySensorEntity):
    """Датчик технологического ШС: В норме / Нарушен."""

    _attr_icon = "mdi:state-machine"

    def __init__(self, coordinator, entry_id: str, n_sh: int):
        super().__init__(coordinator)
        self._n_sh = n_sh
        meta = coordinator.zones_meta.get(n_sh, {})
        self._attr_unique_id = f"{entry_id}_zone_techno_{n_sh}"
        self._attr_name = f"{coordinator.name} Зона {n_sh} ({meta.get('dev', '?')}/{meta.get('num', '?')}) Нарушение"
        self._attr_device_info = coordinator.device_info

    @property
    def is_on(self) -> bool | None:
        zones = (self.coordinator.data or {}).get("zones", {})
        if self._n_sh not in zones:
            return None
        return zones[self._n_sh] in TECHNO_VIOLATION_CODES

    @property
    def extra_state_attributes(self):
        code = (self.coordinator.data or {}).get("zones", {}).get(self._n_sh, 0)
        return {"threshold_num": TECHNO_THRESHOLD_NUM.get(code, 0)}


class ForionZoneFaultSensor(CoordinatorEntity, BinarySensorEntity):
    """Датчик неисправности зоны."""

    _attr_device_class = BinarySensorDeviceClass.PROBLEM

    def __init__(self, coordinator, entry_id: str, n_sh: int):
        super().__init__(coordinator)
        self._n_sh = n_sh
        meta = coordinator.zones_meta.get(n_sh, {})
        self._attr_unique_id = f"{entry_id}_zone_fault_{n_sh}"
        self._attr_name = f"{coordinator.name} Зона {n_sh} ({meta.get('dev', '?')}/{meta.get('num', '?')}) Неисправность"
        self._attr_device_info = coordinator.device_info

    @property
    def is_on(self) -> bool | None:
        zones = (self.coordinator.data or {}).get("zones", {})
        if self._n_sh not in zones:
            return None
        return zones[self._n_sh] in FAULT_CODES
