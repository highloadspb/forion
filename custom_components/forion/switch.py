from homeassistant.components.switch import SwitchEntity
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from .const import DOMAIN


async def async_setup_entry(hass, entry, async_add_entities):
    coordinator = hass.data[DOMAIN][entry.entry_id]
    async_add_entities(
        [ForionRelaySwitch(coordinator, entry.entry_id, n_rl) for n_rl in sorted(coordinator.relays_list)]
    )


class ForionRelaySwitch(CoordinatorEntity, SwitchEntity):
    """Управление реле С2000-ПП."""

    def __init__(self, coordinator, entry_id: str, n_rl: int):
        super().__init__(coordinator)
        self._n_rl = n_rl
        self._attr_unique_id = f"{entry_id}_relay_{n_rl}"
        self._attr_name = f"{coordinator.name} Реле {n_rl}"
        self._attr_device_info = coordinator.device_info

    @property
    def is_on(self) -> bool:
        return bool(self.coordinator.data.get("relays", {}).get(self._n_rl, False))

    async def async_turn_on(self, **kwargs) -> None:
        await self.coordinator.async_set_relay(self._n_rl, True)

    async def async_turn_off(self, **kwargs) -> None:
        await self.coordinator.async_set_relay(self._n_rl, False)
