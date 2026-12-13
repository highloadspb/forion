from homeassistant.components.button import ButtonEntity
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from .const import (
    DOMAIN,
    CMD_ARM,
    CMD_DISARM,
    CMD_CONTROL_ON,
    CMD_CONTROL_OFF,
)


async def async_setup_entry(hass, entry, async_add_entities):
    coordinator = hass.data[DOMAIN][entry.entry_id]
    entities = []

    for part_modbus, part_orion in sorted(coordinator.parts_map.items()):
        entities.extend([
            ForionPartCmdButton(coordinator, entry.entry_id, part_modbus, part_orion, CMD_ARM, "Взять", "mdi:shield-check"),
            ForionPartCmdButton(coordinator, entry.entry_id, part_modbus, part_orion, CMD_DISARM, "Снять", "mdi:shield-off"),
            ForionPartCmdButton(coordinator, entry.entry_id, part_modbus, part_orion, CMD_CONTROL_ON, "Включить", "mdi:check-circle-outline"),
            ForionPartCmdButton(coordinator, entry.entry_id, part_modbus, part_orion, CMD_CONTROL_OFF, "Отключить", "mdi:cancel"),
            ForionPartResetButton(coordinator, entry.entry_id, part_modbus, part_orion),
        ])

    for n_sh in sorted(coordinator.zones_meta.keys()):
        entities.extend([
            ForionZoneCmdButton(coordinator, entry.entry_id, n_sh, CMD_ARM, "Взять", "mdi:shield-check"),
            ForionZoneCmdButton(coordinator, entry.entry_id, n_sh, CMD_DISARM, "Снять", "mdi:shield-off"),
            ForionZoneCmdButton(coordinator, entry.entry_id, n_sh, CMD_CONTROL_ON, "Включить", "mdi:check-circle-outline"),
            ForionZoneCmdButton(coordinator, entry.entry_id, n_sh, CMD_CONTROL_OFF, "Отключить", "mdi:cancel"),
            ForionZoneResetButton(coordinator, entry.entry_id, n_sh),
        ])

    async_add_entities(entities)


def _part_label(part_orion: int, part_modbus: int) -> str:
    return (
        f"Раздел {part_orion}"
        if part_orion == part_modbus
        else f"Раздел {part_orion} (Modbus {part_modbus})"
    )


class ForionPartCmdButton(CoordinatorEntity, ButtonEntity):
    """Безусловная команда разделу (проходит по всем входящим зонам как в Орионе)."""

    def __init__(self, coordinator, entry_id: str, part_modbus: int, part_orion: int, cmd: int, title: str, icon: str):
        super().__init__(coordinator)
        self._part_modbus = part_modbus
        self._cmd = cmd
        self._attr_unique_id = f"{entry_id}_part_cmd_{part_modbus}_{cmd}"
        self._attr_name = f"{coordinator.name} {_part_label(part_orion, part_modbus)} {title}"
        self._attr_device_info = coordinator.device_info
        self._attr_icon = icon

    async def async_press(self) -> None:
        await self.coordinator.async_send_part_command(self._part_modbus, self._cmd)


class ForionPartResetButton(CoordinatorEntity, ButtonEntity):
    """Сброс тревоги по всем зонам раздела."""

    _attr_icon = "mdi:alarm-light-off"

    def __init__(self, coordinator, entry_id: str, part_modbus: int, part_orion: int):
        super().__init__(coordinator)
        self._part_modbus = part_modbus
        self._attr_unique_id = f"{entry_id}_part_reset_{part_modbus}"
        self._attr_name = f"{coordinator.name} {_part_label(part_orion, part_modbus)} Сброс тревоги"
        self._attr_device_info = coordinator.device_info

    async def async_press(self) -> None:
        await self.coordinator.async_reset_part(self._part_modbus)


class ForionZoneCmdButton(CoordinatorEntity, ButtonEntity):
    """Безусловная команда отдельной зоне."""

    def __init__(self, coordinator, entry_id: str, n_sh: int, cmd: int, title: str, icon: str):
        super().__init__(coordinator)
        self._n_sh = n_sh
        self._cmd = cmd
        self._attr_unique_id = f"{entry_id}_zone_cmd_{n_sh}_{cmd}"
        self._attr_name = f"{coordinator.name} Зона {n_sh} {title}"
        self._attr_device_info = coordinator.device_info
        self._attr_icon = icon

    async def async_press(self) -> None:
        await self.coordinator.async_send_zone_command(self._n_sh, self._cmd)


class ForionZoneResetButton(CoordinatorEntity, ButtonEntity):
    """Сброс тревоги по отдельной зоне."""

    _attr_icon = "mdi:fire-off"

    def __init__(self, coordinator, entry_id: str, n_sh: int):
        super().__init__(coordinator)
        self._n_sh = n_sh
        self._attr_unique_id = f"{entry_id}_zone_reset_{n_sh}"
        self._attr_name = f"{coordinator.name} Зона {n_sh} Сброс тревоги"
        self._attr_device_info = coordinator.device_info

    async def async_press(self) -> None:
        await self.coordinator.async_reset_zone(self._n_sh)
