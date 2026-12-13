import time
from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.const import (
    PERCENTAGE,
    UnitOfElectricPotential,
    UnitOfTemperature,
)
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from .const import (
    DOMAIN,
    STATE_NAMES,
    EVENT_PRIORITY,
    DISARMED_STATES,
    TECHNO_THRESHOLD_NUM,
    TECHNO_THRESHOLD_LABEL,
    ADC_PROFILE_NONE,
    ADC_PROFILE_RESISTANCE,
    ADC_PROFILE_TECHNO,
    ADC_PROFILE_DIP34,
    ADC_PROFILE_VOLTAGE,
    ADC_PROFILE_TEMP,
    ADC_PROFILE_HUMIDITY,
)

PART_DEBOUNCE_SEC = 1.5


async def async_setup_entry(hass, entry, async_add_entities):
    coordinator = hass.data[DOMAIN][entry.entry_id]
    entities = [ForionLastEventSensor(coordinator, entry.entry_id)]
    for part_modbus, part_orion in sorted(coordinator.parts_map.items()):
        entities.append(ForionPartStatusSensor(coordinator, entry.entry_id, part_modbus, part_orion))
    for n_sh in sorted(coordinator.zones_meta.keys()):
        entities.append(ForionZoneStatusSensor(coordinator, entry.entry_id, n_sh))
        profile = coordinator.zone_profiles.get(n_sh, ADC_PROFILE_NONE)
        if profile == ADC_PROFILE_TECHNO:
            entities.append(ForionZoneTechnoThresholdSensor(coordinator, entry.entry_id, n_sh))
        if profile != ADC_PROFILE_NONE:
            entities.append(ForionZoneAdcSensor(coordinator, entry.entry_id, n_sh, profile))
    async_add_entities(entities)


class ForionPartStatusSensor(CoordinatorEntity, SensorEntity):
    """Текстовый статус раздела."""

    def __init__(self, coordinator, entry_id: str, part_modbus: int, part_orion: int):
        super().__init__(coordinator)
        self._part_modbus = part_modbus
        self._attr_unique_id = f"{entry_id}_part_status_{part_modbus}"
        label = (
            f"Раздел {part_orion}"
            if part_orion == part_modbus
            else f"Раздел {part_orion} (Modbus {part_modbus})"
        )
        self._attr_name = f"{coordinator.name} {label} Статус"
        self._attr_device_info = coordinator.device_info
        self._attr_icon = "mdi:shield-home"

        self._stable_state: str | None = None
        self._pending_state: str | None = None
        self._pending_since: float = 0.0

    def _compute_raw_state(self) -> tuple[str, bool]:
        data = self.coordinator.data or {}
        zones_dict = data.get("zones", {})
        part_zones = self.coordinator.parts_zones.get(self._part_modbus, ())
        states = [zones_dict.get(z, 0) for z in part_zones if zones_dict.get(z, 0) not in (0, 251)]

        if not states:
            part_code = data.get("parts", {}).get(self._part_modbus, 0)
            is_crit = EVENT_PRIORITY.get(part_code, 254) < 50
            return STATE_NAMES.get(part_code, f"Код {part_code}"), is_crit

        best_code = min(states, key=lambda c: EVENT_PRIORITY.get(c, 254))
        if EVENT_PRIORITY.get(best_code, 254) < 50:
            return STATE_NAMES.get(best_code, f"Код {best_code}"), True

        has_armed = any(s in (23, 24) for s in states)
        has_disarmed_or_off = any(s in DISARMED_STATES for s in states)

        if has_armed and has_disarmed_or_off:
            return "Взят частично", False
        if all(s == 112 for s in states):
            return "Отключен", False
        if all(s in DISARMED_STATES for s in states):
            return "Снят", False
        if all(s == 24 for s in states):
            return "Взят", False

        return STATE_NAMES.get(best_code, f"Код {best_code}"), False

    @property
    def native_value(self):
        raw_state, is_critical = self._compute_raw_state()
        now = time.monotonic()

        if self._stable_state is None or is_critical:
            self._stable_state = raw_state
            self._pending_state = None
            return self._stable_state

        if raw_state == self._stable_state:
            self._pending_state = None
            return self._stable_state

        if raw_state != self._pending_state:
            self._pending_state = raw_state
            self._pending_since = now
            return self._stable_state

        if (now - self._pending_since) >= PART_DEBOUNCE_SEC:
            self._stable_state = raw_state
            self._pending_state = None

        return self._stable_state
class ForionZoneTechnoThresholdSensor(CoordinatorEntity, SensorEntity):
    """Текущий порог (1..4) программируемого технологического ШС."""

    _attr_icon = "mdi:stairs"

    def __init__(self, coordinator, entry_id: str, n_sh: int):
        super().__init__(coordinator)
        self._n_sh = n_sh
        self._attr_unique_id = f"{entry_id}_zone_threshold_{n_sh}"
        self._attr_name = f"{coordinator.name} Зона {n_sh} Порог"
        self._attr_device_info = coordinator.device_info

    @property
    def native_value(self):
        data = self.coordinator.data or {}
        code = data.get("zones", {}).get(self._n_sh, 0)
        return TECHNO_THRESHOLD_LABEL.get(code, STATE_NAMES.get(code, f"Код {code}"))

    @property
    def extra_state_attributes(self):
        data = self.coordinator.data or {}
        code = data.get("zones", {}).get(self._n_sh, 0)
        return {
            "threshold_num": TECHNO_THRESHOLD_NUM.get(code, 0),
            "raw_code": code,
        }


class ForionZoneAdcSensor(CoordinatorEntity, SensorEntity):
    """Аналоговый/цифровой датчик зоны."""

    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, coordinator, entry_id: str, n_sh: int, profile: str):
        super().__init__(coordinator)
        self._n_sh = n_sh
        self._attr_unique_id = f"{entry_id}_zone_adc_{n_sh}"
        self._attr_device_info = coordinator.device_info

        if profile in (ADC_PROFILE_RESISTANCE, ADC_PROFILE_TECHNO):
            self._attr_name = f"{coordinator.name} Зона {n_sh} Сопротивление"
            self._attr_native_unit_of_measurement = "кОм"
            self._attr_icon = "mdi:omega"
        elif profile == ADC_PROFILE_DIP34:
            self._attr_name = f"{coordinator.name} Зона {n_sh} Запылённость (ДИП-34А)"
            self._attr_native_unit_of_measurement = PERCENTAGE
            self._attr_icon = "mdi:smoke-detector"
        elif profile == ADC_PROFILE_VOLTAGE:
            self._attr_name = f"{coordinator.name} Зона {n_sh} Напряжение"
            self._attr_device_class = SensorDeviceClass.VOLTAGE
            self._attr_native_unit_of_measurement = UnitOfElectricPotential.VOLT
        elif profile == ADC_PROFILE_TEMP:
            self._attr_name = f"{coordinator.name} Зона {n_sh} Температура"
            self._attr_device_class = SensorDeviceClass.TEMPERATURE
            self._attr_native_unit_of_measurement = UnitOfTemperature.CELSIUS
        elif profile == ADC_PROFILE_HUMIDITY:
            self._attr_name = f"{coordinator.name} Зона {n_sh} Влажность"
            self._attr_device_class = SensorDeviceClass.HUMIDITY
            self._attr_native_unit_of_measurement = PERCENTAGE
        else:
            self._attr_name = f"{coordinator.name} Зона {n_sh} АЦП"

    @property
    def native_value(self):
        data = self.coordinator.data or {}
        return data.get("adc", {}).get(self._n_sh)


class ForionZoneStatusSensor(CoordinatorEntity, SensorEntity):
    """Текстовый статус зоны с атрибутами АЦП."""

    def __init__(self, coordinator, entry_id: str, n_sh: int):
        super().__init__(coordinator)
        self._n_sh = n_sh
        self._attr_unique_id = f"{entry_id}_zone_status_{n_sh}"
        self._attr_name = f"{coordinator.name} Зона {n_sh} Статус"
        self._attr_device_info = coordinator.device_info

    @property
    def native_value(self):
        data = self.coordinator.data or {}
        code = data.get("zones", {}).get(self._n_sh, 0)
        return STATE_NAMES.get(code, f"Код {code}")

    @property
    def extra_state_attributes(self):
        data = self.coordinator.data or {}
        zones = data.get("zones", {})
        meta = self.coordinator.zones_meta.get(self._n_sh, {})
        code = zones.get(self._n_sh, 0)
        profile = self.coordinator.zone_profiles.get(self._n_sh, ADC_PROFILE_NONE)
        adc_val = data.get("adc", {}).get(self._n_sh)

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
            "zone_modbus": self._n_sh,
            "orion_device": meta.get("dev"),
            "orion_zone": meta.get("num"),
            "part_modbus": meta.get("part"),
            "raw_code": code,
            "adc_value": adc_val,
            "adc_unit": unit or None,
            "adc_text": adc_text,
        }


class ForionLastEventSensor(CoordinatorEntity, SensorEntity):
    """Последнее событие из системного журнала С2000-ПП."""

    def __init__(self, coordinator, entry_id: str):
        super().__init__(coordinator)
        self._attr_unique_id = f"{entry_id}_last_event"
        self._attr_name = f"{coordinator.name} Последнее событие"
        self._attr_device_info = coordinator.device_info

    @property
    def native_value(self):
        data = self.coordinator.data or {}
        return data.get("last_event")
