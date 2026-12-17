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
    ADC_PROFILE_NONE,
    ADC_PROFILE_RESISTANCE,
    ADC_PROFILE_TECHNO,
    ADC_PROFILE_DIP34,
    ADC_PROFILE_IPR,
    ADC_PROFILE_UDP,
    ADC_PROFILE_VOLTAGE,
    ADC_PROFILE_TEMP,
    ADC_PROFILE_HUMIDITY,
    NO_ADC_PROFILES,
    ARMED_OR_ACTIVE_CODES,
)

PART_DEBOUNCE_SEC = 1.5


async def async_setup_entry(hass, entry, async_add_entities):
    coordinator = hass.data[DOMAIN][entry.entry_id]
    entities = [
        ForionLastEventSensor(coordinator, entry.entry_id),
        ForionDustAvgSensor(coordinator, entry.entry_id),
        ForionDustMaxSensor(coordinator, entry.entry_id),
        ForionArmedPercentSensor(coordinator, entry.entry_id),
    ]
    for part_modbus, part_orion in sorted(coordinator.parts_map.items()):
        entities.append(ForionPartStatusSensor(coordinator, entry.entry_id, part_modbus, part_orion))
    for n_sh in sorted(coordinator.zones_meta.keys()):
        entities.append(ForionZoneStatusSensor(coordinator, entry.entry_id, n_sh))
        profile = coordinator.zone_profiles.get(n_sh, ADC_PROFILE_NONE)
        if profile not in NO_ADC_PROFILES:
            entities.append(ForionZoneAdcSensor(coordinator, entry.entry_id, n_sh, profile))
    async_add_entities(entities)


class ForionDustAvgSensor(CoordinatorEntity, SensorEntity):
    """Средняя запылённость ДИП-34А по объекту (%)."""

    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_icon = "mdi:blur"

    def __init__(self, coordinator, entry_id: str):
        super().__init__(coordinator)
        self._attr_unique_id = f"{entry_id}_dust_avg"
        self._attr_name = f"{coordinator.name} Запылённость (средняя)"
        self._attr_device_info = coordinator.device_info

    @property
    def native_value(self) -> int | None:
        adc = (self.coordinator.data or {}).get("adc", {})
        vals = [
            v for n_sh, v in adc.items()
            if v is not None and self.coordinator.zone_profiles.get(n_sh) == ADC_PROFILE_DIP34
        ]
        return int(round(sum(vals) / len(vals))) if vals else None


class ForionDustMaxSensor(CoordinatorEntity, SensorEntity):
    """Максимальная запылённость ДИП-34А по объекту (%)."""

    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_icon = "mdi:alert-decagram-outline"

    def __init__(self, coordinator, entry_id: str):
        super().__init__(coordinator)
        self._attr_unique_id = f"{entry_id}_dust_max"
        self._attr_name = f"{coordinator.name} Запылённость (максимум)"
        self._attr_device_info = coordinator.device_info

    @property
    def native_value(self) -> int | None:
        adc = (self.coordinator.data or {}).get("adc", {})
        vals = [
            v for n_sh, v in adc.items()
            if v is not None and self.coordinator.zone_profiles.get(n_sh) == ADC_PROFILE_DIP34
        ]
        return int(max(vals)) if vals else None


class ForionArmedPercentSensor(CoordinatorEntity, SensorEntity):
    """Процент взятых под охрану / включённых датчиков по объекту (%)."""

    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_icon = "mdi:shield-check"

    def __init__(self, coordinator, entry_id: str):
        super().__init__(coordinator)
        self._attr_unique_id = f"{entry_id}_armed_percent"
        self._attr_name = f"{coordinator.name} Взято под охрану"
        self._attr_device_info = coordinator.device_info

    @property
    def native_value(self) -> int:
        zones = (self.coordinator.data or {}).get("zones", {})
        valid = [code for code in zones.values() if code not in (0, 251)]
        if not valid:
            return 0
        armed = sum(1 for code in valid if code in ARMED_OR_ACTIVE_CODES)
        return int(round(armed * 100 / len(valid)))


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

        has_armed = any(s in ARMED_OR_ACTIVE_CODES for s in states)
        has_disarmed_or_off = any(s in DISARMED_STATES for s in states)

        if has_armed and has_disarmed_or_off:
            return "Взят частично", False
        if all(s == 112 for s in states):
            return "Отключен", False
        if all(s in DISARMED_STATES for s in states):
            return "Снят", False
        if all(s in ARMED_OR_ACTIVE_CODES for s in states):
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


class ForionZoneAdcSensor(CoordinatorEntity, SensorEntity):
    """Аналоговый/цифровой датчик зоны с фильтром дребезга (гистерезисом)."""

    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, coordinator, entry_id: str, n_sh: int, profile: str):
        super().__init__(coordinator)
        self._n_sh = n_sh
        self._profile = profile
        self._last_reported: float | int | None = None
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
        val = (self.coordinator.data or {}).get("adc", {}).get(self._n_sh)
        if val is None:
            return None
        if self._last_reported is None:
            self._last_reported = val
            return val
        threshold = 2 if self._profile == ADC_PROFILE_DIP34 else (
            0.2 if self._profile in (ADC_PROFILE_RESISTANCE, ADC_PROFILE_TECHNO) else 0.5
        )
        if abs(val - self._last_reported) >= threshold:
            self._last_reported = val
        return self._last_reported


class ForionZoneStatusSensor(CoordinatorEntity, SensorEntity):
    """Текстовый статус зоны (только статические метаданные, без дублирования АЦП)."""

    def __init__(self, coordinator, entry_id: str, n_sh: int):
        super().__init__(coordinator)
        self._n_sh = n_sh
        meta = coordinator.zones_meta.get(n_sh, {})
        self._attr_unique_id = f"{entry_id}_zone_status_{n_sh}"
        self._attr_name = f"{coordinator.name} Зона {n_sh} Статус"
        self._attr_device_info = coordinator.device_info
        self._attr_extra_state_attributes = {
            "zone_modbus": n_sh,
            "orion_device": meta.get("dev"),
            "orion_zone": meta.get("num"),
            "part_modbus": meta.get("part"),
        }

    @property
    def native_value(self):
        code = (self.coordinator.data or {}).get("zones", {}).get(self._n_sh, 0)
        return STATE_NAMES.get(code, f"Код {code}")


class ForionLastEventSensor(CoordinatorEntity, SensorEntity):
    """Последнее событие из системного журнала С2000-ПП."""

    def __init__(self, coordinator, entry_id: str):
        super().__init__(coordinator)
        self._attr_unique_id = f"{entry_id}_last_event"
        self._attr_name = f"{coordinator.name} Последнее событие"
        self._attr_device_info = coordinator.device_info

    @property
    def native_value(self):
        return (self.coordinator.data or {}).get("last_event")
