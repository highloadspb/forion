from homeassistant.components.binary_sensor import BinarySensorEntity, BinarySensorDeviceClass
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from .const import (
    DOMAIN,
    FIRE_AND_ALARM_CODES,
    TECHNO_VIOLATION_CODES,
    FAULT_CODES,
    STATE_NAMES,
    ADC_PROFILE_NONE,
    ADC_PROFILE_RESISTANCE,
    ADC_PROFILE_TECHNO,
    ADC_PROFILE_DIP34,
    ADC_PROFILE_VOLTAGE,
    ADC_PROFILE_TEMP,
    ADC_PROFILE_HUMIDITY,
)


def _build_zone_adc_attrs(coordinator, n_sh: int) -> dict:
    """Формирует атрибуты АЦП с понятной подписью типа (Запылённость ДИП-34А, кОм, В и т.д.)."""
    zones = coordinator.data.get("zones", {})
    meta = coordinator.zones_meta.get(n_sh, {})
    code = zones.get(n_sh, 0)
    profile = coordinator.zone_profiles.get(n_sh, ADC_PROFILE_NONE)
    adc_val = coordinator.data.get("adc", {}).get(n_sh)

    unit = ""
    title = ""
    if profile == ADC_PROFILE_DIP34:
        title = "Запылённость (ДИП-34А)"
        unit = "%"
    elif profile in (ADC_PROFILE_RESISTANCE, ADC_PROFILE_TECHNO):
        title = "Сопротивление ШС"
        unit = "кОм"
    elif profile == ADC_PROFILE_VOLTAGE:
        title = "Напряжение"
        unit = "В"
    elif profile == ADC_PROFILE_TEMP:
        title = "Температура"
        unit = "°C"
    elif profile == ADC_PROFILE_HUMIDITY:
        title = "Влажность"
        unit = "%"

    adc_text = f"{title}: {adc_val} {unit}".strip() if (title and adc_val is not None) else None

    return {
        "zone_modbus": n_sh,
        "orion_device": meta.get("dev"),
        "orion_zone": meta.get("num"),
        "part_modbus": meta.get("part"),
        "zone_type": meta.get("type"),
        "raw_code": code,
        "status_text": STATE_NAMES.get(code, f"Код {code}"),
        "adc_value": adc_val,
        "adc_unit": unit or None,
        "adc_text": adc_text,
    }


async def async_setup_entry(hass, entry, async_add_entities):
    coordinator = hass.data[DOMAIN][entry.entry_id]
    entities = []
    for n_sh in sorted(coordinator.zones_meta.keys()):
        profile = coordinator.zone_profiles.get(n_sh, "")
        if profile == ADC_PROFILE_TECHNO:
            entities.append(ForionZoneTechnoSensor(coordinator, entry.entry_id, n_sh))
        else:
            entities.append(ForionZoneFireSensor(coordinator, entry.entry_id, n_sh))
        entities.append(ForionZoneFaultSensor(coordinator, entry.entry_id, n_sh))
    async_add_entities(entities)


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
        zones = self.coordinator.data.get("zones", {})
        if self._n_sh not in zones:
            return None
        return zones[self._n_sh] in FIRE_AND_ALARM_CODES

    @property
    def extra_state_attributes(self):
        return _build_zone_adc_attrs(self.coordinator, self._n_sh)


class ForionZoneTechnoSensor(CoordinatorEntity, BinarySensorEntity):
    """Датчик технологического ШС: В норме (35) / Нарушен (36, 38, 119)."""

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
        zones = self.coordinator.data.get("zones", {})
        if self._n_sh not in zones:
            return None
        return zones[self._n_sh] in TECHNO_VIOLATION_CODES

    @property
    def extra_state_attributes(self):
        return _build_zone_adc_attrs(self.coordinator, self._n_sh)


class ForionZoneFaultSensor(CoordinatorEntity, BinarySensorEntity):
    """Датчик неисправности зоны (обрыв, КЗ, потеря связи, обслуживание)."""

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
        zones = self.coordinator.data.get("zones", {})
        if self._n_sh not in zones:
            return None
        return zones[self._n_sh] in FAULT_CODES

    @property
    def extra_state_attributes(self):
        return _build_zone_adc_attrs(self.coordinator, self._n_sh)
