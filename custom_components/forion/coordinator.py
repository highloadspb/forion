import asyncio
from datetime import timedelta
import inspect
import logging
from pymodbus.client import AsyncModbusSerialClient, AsyncModbusTcpClient
from pymodbus.framer import FramerType
from pymodbus.pdu import ExceptionResponse
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_NAME
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import (
    DOMAIN,
    CONF_CONN_TYPE,
    CONN_SERIAL,
    CONN_TCP,
    CONF_PORT,
    CONF_BAUDRATE,
    CONF_PARITY,
    CONF_HOST,
    CONF_TCP_PORT,
    CONF_SLAVE_ID,
    CONF_PARSED_CNU,
    CONF_PART_TO_ZONES,
    CONF_ZONE_PROFILES,
    ADC_PROFILE_NONE,
    ADC_PROFILE_RESISTANCE,
    ADC_PROFILE_TECHNO,
    ADC_PROFILE_DIP34,
    ADC_PROFILE_VOLTAGE,
    ADC_PROFILE_TEMP,
    ADC_PROFILE_HUMIDITY,
    ADC_PROFILE_UDP,
    ADC_PROFILE_IPR,
    REG_MAX_VALUES,
    REG_DEVICE_TYPE,
    REG_EVENT_COUNT,
    REG_EVENT_ACK,
    REG_EVENT_BUF,
    REG_SET_ADC_ZONE,
    REG_GET_ADC_VAL,
    OFFSET_RELAYS,
    OFFSET_ADC,
    OFFSET_ZONES,
    OFFSET_PARTS,
    EVENT_NAMES,
    EVENT_PRIORITY,
    CMD_ARM,
    CMD_CONTROL_OFF,
)

_LOGGER = logging.getLogger(__name__)
logging.getLogger("pymodbus").setLevel(logging.CRITICAL)

STEP_DELAY = 0.04
ADC_POLL_INTERVAL = 600.0
FULL_SYNC_INTERVAL = 300.0
CMD_PACING_DELAY = 0.75
RESET_PAUSE_SEC = 1.5
CMD_CONTROL_ON = 111

NO_ADC_PROFILES = {ADC_PROFILE_NONE, ADC_PROFILE_UDP, ADC_PROFILE_IPR}
ENABLE_INSTEAD_OF_ARM_PROFILES = {ADC_PROFILE_UDP, ADC_PROFILE_TECHNO}


def _group_contiguous(numbers: list[int], max_gap: int = 8, max_span: int = 64) -> list[tuple[int, int]]:
    if not numbers:
        return []
    sorted_nums = sorted(set(numbers))
    ranges: list[tuple[int, int]] = []
    start = prev = sorted_nums[0]
    for n in sorted_nums[1:]:
        if (n - prev) <= max_gap and (n - start + 1) <= max_span:
            prev = n
        else:
            ranges.append((start, prev - start + 1))
            start = prev = n
    ranges.append((start, prev - start + 1))
    return ranges


class ForionCoordinator(DataUpdateCoordinator):
    """Оптимизированный координатор С2000-ПП с гарантированным подтверждением команд и блочным опросом."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry):
        config = dict(entry.data)
        options = dict(entry.options)
        super().__init__(
            hass,
            _LOGGER,
            name=config[CONF_NAME],
            update_interval=timedelta(milliseconds=1500),
        )
        self.entry_id = entry.entry_id
        self.slave_id = config[CONF_SLAVE_ID]
        self.part_to_zones: bool = bool(
            options.get(CONF_PART_TO_ZONES, config.get(CONF_PART_TO_ZONES, True))
        )

        cnu = config.get(CONF_PARSED_CNU, {})
        self.auto_adc: bool = bool(cnu.get("auto_adc", True))
        self.zones_meta: dict[int, dict] = {int(k): v for k, v in cnu.get("zones", {}).items()}
        self.parts_map: dict[int, int] = {int(k): int(v) for k, v in cnu.get("parts", {}).items()}
        self.parts_zones: dict[int, list[int]] = {
            int(k): [int(z) for z in v] for k, v in cnu.get("parts_zones", {}).items()
        }
        self.relays_list: list[int] = sorted(int(x) for x in cnu.get("relays", ()))

        raw_profiles = {
            **config.get(CONF_ZONE_PROFILES, {}),
            **options.get(CONF_ZONE_PROFILES, {}),
        }
        self.zone_profiles: dict[int, str] = {}
        for n_sh, meta in self.zones_meta.items():
            default_p = ADC_PROFILE_DIP34 if meta.get("type") == 6 else ADC_PROFILE_NONE
            self.zone_profiles[n_sh] = raw_profiles.get(str(n_sh), default_p)

        self.adc_zones: list[int] = sorted(
            n_sh for n_sh, prof in self.zone_profiles.items() if prof not in NO_ADC_PROFILES
        )

        self._zone_ranges = _group_contiguous(list(self.zones_meta.keys()))
        self._relay_ranges = _group_contiguous(self.relays_list, max_gap=16, max_span=128)

        self._is_serial = config[CONF_CONN_TYPE] == CONN_SERIAL
        self._conn_target = (
            config[CONF_PORT]
            if self._is_serial
            else f"{config[CONF_HOST]}:{config[CONF_TCP_PORT]}"
        )

        if self._is_serial:
            self.client = AsyncModbusSerialClient(
                port=config[CONF_PORT],
                framer=FramerType.RTU,
                baudrate=config[CONF_BAUDRATE],
                bytesize=8,
                parity=config.get(CONF_PARITY, "N"),
                stopbits=1,
                timeout=1.2,
                retries=1,
            )
        else:
            self.client = AsyncModbusTcpClient(
                host=config[CONF_HOST],
                port=config[CONF_TCP_PORT],
                timeout=1.5,
                retries=1,
            )

        sig = inspect.signature(self.client.read_holding_registers)
        self._id_kwarg = "device_id" if "device_id" in sig.parameters else "slave"

        self._bus_lock = asyncio.Lock()
        self._busy_command = False
        self._connected_pp = False
        self._fail_streak = 0
        self.device_ver = 0
        self.half_max_len_events = 17
        self.last_num_event = 0xFFFF

        self._zones: dict[int, int] = {n_sh: 0 for n_sh in self.zones_meta}
        self._adc: dict[int, float | int | None] = {n_sh: None for n_sh in self.adc_zones}
        self._parts: dict[int, int] = {n_part: 0 for n_part in self.parts_map}
        self._relays: dict[int, bool] = {n_rl: False for n_rl in self.relays_list}
        self._last_event: str = "Ожидание событий"

        self._adc_poll_cursor = 0
        self._adc_cycle_done_at = 0.0
        self._last_full_sync = 0.0
        self._logbook_dedup: dict[str, float] = {}

    @property
    def device_info(self) -> DeviceInfo:
        ver_str = f"v{self.device_ver / 100:.2f}" if self.device_ver else "v3.01"
        return DeviceInfo(
            identifiers={(DOMAIN, self.entry_id)},
            name=self.name,
            manufacturer="НВП Болид",
            model=f"С2000-ПП ({ver_str})",
        )

    def _decode_adc_by_profile(self, n_sh: int, raw: int) -> float | int | None:
        if raw == 0xFFFF:
            return None
        profile = self.zone_profiles.get(n_sh, ADC_PROFILE_NONE)
        low_byte = raw & 0xFF
        hi_byte = (raw >> 8) & 0xFF
        signed_16 = raw - 65536 if raw >= 32768 else raw

        if profile in (ADC_PROFILE_RESISTANCE, ADC_PROFILE_TECHNO):
            val = hi_byte if low_byte == 0 and raw > 255 else raw
            return round(val / 10.0, 1)

        if profile == ADC_PROFILE_DIP34:
            val = hi_byte if low_byte == 0 else (raw / 256.0)
            return int(round(val))

        if profile in (ADC_PROFILE_VOLTAGE, ADC_PROFILE_HUMIDITY):
            if low_byte == 0:
                return hi_byte
            return round(raw / 256.0, 1)

        if profile == ADC_PROFILE_TEMP:
            if low_byte == 0:
                return hi_byte - 256 if hi_byte >= 128 else hi_byte
            return round(signed_16 / 256.0, 1)

        return raw

    def _decode_zone_reg(self, raw: int) -> int:
        st1 = (raw >> 8) & 0xFF
        st2 = raw & 0xFF
        if st1 == 0:
            return st2
        if st2 != 0 and EVENT_PRIORITY.get(st2, 254) < EVENT_PRIORITY.get(st1, 254):
            return st2
        return st1

    async def _read_holding(self, address: int, count: int = 1) -> list[int] | None:
        async with self._bus_lock:
            await asyncio.sleep(STEP_DELAY)
            try:
                res = await self.client.read_holding_registers(
                    address=address, count=count, **{self._id_kwarg: self.slave_id}
                )
                if res.isError() or isinstance(res, ExceptionResponse):
                    return None
                return res.registers
            except Exception:
                return None

    async def _read_coils(self, address: int, count: int = 1) -> list[bool] | None:
        async with self._bus_lock:
            await asyncio.sleep(STEP_DELAY)
            try:
                res = await self.client.read_coils(
                    address=address, count=count, **{self._id_kwarg: self.slave_id}
                )
                if res.isError() or isinstance(res, ExceptionResponse):
                    return None
                return res.bits[:count]
            except Exception:
                return None

    async def _write_holding(self, address: int, value: int) -> bool:
        async with self._bus_lock:
            await asyncio.sleep(STEP_DELAY)
            try:
                res = await self.client.write_register(
                    address=address, value=value, **{self._id_kwarg: self.slave_id}
                )
                return not res.isError() and not isinstance(res, ExceptionResponse)
            except Exception:
                return False

    async def _write_coil(self, address: int, state: bool) -> bool:
        async with self._bus_lock:
            await asyncio.sleep(STEP_DELAY)
            try:
                res = await self.client.write_coil(
                    address=address, value=state, **{self._id_kwarg: self.slave_id}
                )
                return not res.isError() and not isinstance(res, ExceptionResponse)
            except Exception:
                return False

    async def _read_single_adc(self, n_sh: int):
        sh_type = self.zones_meta.get(n_sh, {}).get("type", 0)
        if self.auto_adc and sh_type == 6:
            a_reg = await self._read_holding(OFFSET_ADC + n_sh - 1, 1)
            if a_reg:
                val = self._decode_adc_by_profile(n_sh, next(iter(a_reg)))
                if val is not None:
                    self._adc[n_sh] = val
        else:
            if await self._write_holding(REG_SET_ADC_ZONE, n_sh):
                await asyncio.sleep(0.4)
                a_reg = await self._read_holding(REG_GET_ADC_VAL, 1)
                if a_reg:
                    raw = next(iter(a_reg))
                    if (raw & 0xFF) == 1:
                        raw &= 0xFF00
                    val = self._decode_adc_by_profile(n_sh, raw)
                    if val is not None:
                        self._adc[n_sh] = val

    async def _poll_zones_and_relays(self):
        for start_sh, count in self._zone_ranges:
            regs = await self._read_holding(OFFSET_ZONES + start_sh - 1, count)
            if regs and len(regs) >= count:
                for offset, raw in enumerate(regs):
                    n_sh = start_sh + offset
                    if n_sh in self.zones_meta:
                        decoded = self._decode_zone_reg(raw)
                        if decoded not in (0, 251):
                            self._zones[n_sh] = decoded
            else:
                for offset in range(count):
                    n_sh = start_sh + offset
                    if n_sh in self.zones_meta:
                        z_reg = await self._read_holding(OFFSET_ZONES + n_sh - 1, 1)
                        if z_reg:
                            decoded = self._decode_zone_reg(next(iter(z_reg)))
                            if decoded not in (0, 251):
                                self._zones[n_sh] = decoded

        for start_rl, count in self._relay_ranges:
            bits = await self._read_coils(OFFSET_RELAYS + start_rl - 1, count)
            if bits and len(bits) >= count:
                for offset, state in enumerate(bits):
                    n_rl = start_rl + offset
                    if n_rl in self._relays:
                        self._relays[n_rl] = bool(state)
            else:
                for offset in range(count):
                    n_rl = start_rl + offset
                    if n_rl in self._relays:
                        r_bit = await self._read_coils(OFFSET_RELAYS + n_rl - 1, 1)
                        if r_bit:
                            self._relays[n_rl] = bool(next(iter(r_bit)))

    async def _handshake_and_sync(self):
        dev_type, dev_ver = 0, 0
        for _ in range(3):
            await asyncio.sleep(0.2)
            dev_info = await self._read_holding(REG_DEVICE_TYPE, 2)
            if dev_info and len(dev_info) >= 2:
                dev_type, dev_ver = tuple(dev_info[:2])
                if dev_type == 36 and dev_ver > 0:
                    break

        if dev_type != 36 or dev_ver == 0:
            raise UpdateFailed(
                f"С2000-ПП не подтвердил тип прибора (получено type={dev_type}, ver={dev_ver})"
            )

        self.device_ver = dev_ver

        max_vals = await self._read_holding(REG_MAX_VALUES, 7)
        if max_vals and len(max_vals) >= 7:
            *_, last_val = tuple(max_vals[:7])
            self.half_max_len_events = max(2, last_val >> 1)

        await self._poll_zones_and_relays()
        now = asyncio.get_running_loop().time()
        self._last_full_sync = now
        self._adc_cycle_done_at = 0.0
        self._connected_pp = True
        self._fail_streak = 0

    def _build_snapshot(self) -> dict:
        return {
            "zones": dict(self._zones),
            "adc": dict(self._adc),
            "parts": dict(self._parts),
            "relays": dict(self._relays),
            "last_event": self._last_event,
        }

    async def _async_update_data(self):
        if self._busy_command and self.data:
            return self.data

        if not self.client.connected:
            connected = await self.client.connect()
            if not connected:
                raise UpdateFailed(f"Не удалось открыть порт {self._conn_target}")
            await asyncio.sleep(0.2)

        try:
            if not self._connected_pp:
                await self._handshake_and_sync()

            cnt_reg = None
            for _ in range(3):
                cnt_reg = await self._read_holding(REG_EVENT_COUNT, 1)
                if cnt_reg is not None:
                    break
                await asyncio.sleep(0.2)

            if cnt_reg is None:
                self._fail_streak += 1
                if self._fail_streak < 3 and self.data:
                    return self.data
                self._connected_pp = False
                raise UpdateFailed("Потеряна связь с С2000-ПП (3 пропуска 46162 подряд)")

            self._fail_streak = 0

            event_count = next(iter(cnt_reg), 0)
            if event_count > 0:
                await self._process_events(min(event_count, 5))

            now = asyncio.get_running_loop().time()

            if self.adc_zones and (now - self._adc_cycle_done_at) >= ADC_POLL_INTERVAL:
                n_sh = self.adc_zones[self._adc_poll_cursor]
                await self._read_single_adc(n_sh)
                self._adc_poll_cursor += 1
                if self._adc_poll_cursor >= len(self.adc_zones):
                    self._adc_poll_cursor = 0
                    self._adc_cycle_done_at = now

            if (now - self._last_full_sync) >= FULL_SYNC_INTERVAL:
                self._last_full_sync = now
                await self._poll_zones_and_relays()

            return self._build_snapshot()
        except UpdateFailed:
            raise
        except Exception as err:
            self._connected_pp = False
            self.client.close()
            raise UpdateFailed(f"Сбой связи с {self.name}: {err}") from err

    def _resolve_modbus_part(self, raw_part: int) -> int | None:
        if raw_part == 0:
            return None
        if raw_part in self.parts_map:
            return raw_part
        for modbus_idx, orion_num in self.parts_map.items():
            if orion_num == raw_part:
                return modbus_idx
        return None

    async def _write_with_retry(self, address: int, value: int, attempts: int = 8) -> bool:
        for _ in range(attempts):
            if await self._write_holding(address, value):
                return True
            await asyncio.sleep(0.35)
        return False

    async def _process_events(self, max_batch: int):
        now = asyncio.get_running_loop().time()
        for _ in range(max_batch):
            regs = await self._read_holding(REG_EVENT_BUF, self.half_max_len_events)
            if not regs or len(regs) < 2:
                break

            num_event, word1 = tuple(regs[:2])
            event_code = word1 & 0xFF
            if event_code == 0 or num_event == self.last_num_event:
                break

            self.last_num_event = num_event

            n_user = 0
            n_part = 0
            n_sh = 0
            n_rl = 0
            i = 2
            while i + 1 < len(regs):
                tag_word, val_word = tuple(regs[i : i + 2])
                cod = (tag_word >> 8) & 0xFF
                length = tag_word & 0xFF
                if cod == 1:
                    n_user = val_word
                elif cod == 2:
                    n_part = val_word & 0xFF
                elif cod == 3:
                    n_sh = val_word
                elif cod == 5:
                    n_rl = val_word & 0xFF

                if length == 0:
                    i += 2
                else:
                    i += 1 + (length >> 1)

            part_modbus = self._resolve_modbus_part(n_part)
            part_orion = self.parts_map.get(part_modbus, n_part) if part_modbus else n_part
# aallmm
#            text = EVENT_NAMES.get(event_code, f"Событие {event_code}")
#            msg = f"{text} | Раздел: {part_orion}, Зона: {n_sh}, Реле: {n_rl}, Польз.: {n_user}"
            msg = f"{event_code}:{part_orion}:{n_sh}:{n_rl}:{n_user}"
            self._last_event = msg

            dedup_key = f"{event_code}_{part_orion}_{n_sh}_{n_rl}"
            if (now - self._logbook_dedup.get(dedup_key, 0.0)) >= 15.0:
                self._logbook_dedup[dedup_key] = now
                self.hass.bus.async_fire(
                    "logbook_entry",
                    {"name": self.name, "message": msg, "domain": DOMAIN},
                )

            await self._write_holding(REG_EVENT_ACK, num_event)

            if part_modbus is not None:
                self._parts[part_modbus] = event_code
                if event_code in (109, 242):
                    for z in self.parts_zones.get(part_modbus, ()):
                        self._zones[z] = event_code
                elif event_code in (24, 241):
                    for z in self.parts_zones.get(part_modbus, ()):
                        self._zones[z] = CMD_ARM
                elif event_code in (111, 112):
                    for z in self.parts_zones.get(part_modbus, ()):
                        self._zones[z] = event_code

            if n_sh in self.zones_meta:
                if event_code in (24, 241):
                    self._zones[n_sh] = CMD_ARM
                elif event_code in EVENT_NAMES:
                    self._zones[n_sh] = event_code

            if n_rl in self.relays_list:
                if event_code in (113, 137):
                    self._relays[n_rl] = True
                elif event_code == 114:
                    self._relays[n_rl] = False
                else:
                    r_bit = await self._read_coils(OFFSET_RELAYS + n_rl - 1, 1)
                    if r_bit:
                        self._relays[n_rl] = bool(next(iter(r_bit)))

    def _effective_zone_cmd(self, n_sh: int, cmd: int) -> int:
        if cmd == CMD_ARM:
            profile = self.zone_profiles.get(n_sh, ADC_PROFILE_NONE)
            if profile in ENABLE_INSTEAD_OF_ARM_PROFILES:
                return CMD_CONTROL_ON
        return cmd

    def _is_zone_cmd_confirmed(self, n_sh: int, decoded: int, effective_cmd: int) -> bool:
        if decoded in (0, 251):
            return False
        if effective_cmd == CMD_CONTROL_OFF:
            return decoded == CMD_CONTROL_OFF
        if effective_cmd == CMD_CONTROL_ON:
            return decoded in (10, 24, 35, 72, 78, 80, 83, 111, 158)
        if effective_cmd == CMD_ARM:
            # Код 23 ("Идёт взятие") не считаем финалом — ждём завершения взятия (24) или переход в норму
            return decoded in (10, 24, 35, 72, 78, 80, 83, 111, 158)
        return True

    async def _refresh_zones_block(self, zones: list[int]):
        """Быстрое чтение актуального состояния указанного списка зон по блокам."""
        for start_sh, count in _group_contiguous(zones, max_gap=8, max_span=64):
            regs = await self._read_holding(OFFSET_ZONES + start_sh - 1, count)
            if regs and len(regs) >= count:
                for offset, raw in enumerate(regs):
                    n_sh = start_sh + offset
                    if n_sh in self.zones_meta:
                        decoded = self._decode_zone_reg(raw)
                        if decoded not in (0, 251):
                            self._zones[n_sh] = decoded
            else:
                for offset in range(count):
                    n_sh = start_sh + offset
                    if n_sh in self.zones_meta:
                        z_reg = await self._read_holding(OFFSET_ZONES + n_sh - 1, 1)
                        if z_reg:
                            decoded = self._decode_zone_reg(next(iter(z_reg)))
                            if decoded not in (0, 251):
                                self._zones[n_sh] = decoded

    async def _send_and_verify_zones(self, zones: list[int], cmd: int):
        """
        Отправляет команду по всем зонам с выдержкой для буфера С2000-ПП и проверяет подтверждение.
        При первом проходе посылает команду каждой зоне безусловно, затем добивает неподтверждённые.
        """
        if not zones:
            return

        target_cmds = {z: self._effective_zone_cmd(z, cmd) for z in zones}
        pending = set(zones)

        for attempt in range(4):
            if not pending:
                break

            pacing = CMD_PACING_DELAY * (1.0 + 0.4 * attempt)
            for z in sorted(pending):
                # Начиная со 2-й попытки сначала проверяем, не дошла ли предыдущая команда с задержкой
                if attempt > 0:
                    z_reg = await self._read_holding(OFFSET_ZONES + z - 1, 1)
                    if z_reg:
                        decoded = self._decode_zone_reg(next(iter(z_reg)))
                        if self._is_zone_cmd_confirmed(z, decoded, target_cmds[z]):
                            self._zones[z] = decoded
                            pending.remove(z)
                            continue

                await self._write_with_retry(OFFSET_ZONES + z - 1, target_cmds[z])
                await asyncio.sleep(pacing)

            # Ждём отработки команд на шине ДПЛС/RS-485 и проверяем подтверждение по всем зонам
            for _poll in range(12):
                if not pending:
                    break
                await asyncio.sleep(0.6)
                await self._refresh_zones_block(list(pending))
                for z in list(pending):
                    decoded = self._zones.get(z, 0)
                    if self._is_zone_cmd_confirmed(z, decoded, target_cmds[z]):
                        pending.remove(z)

        if pending:
            await self._refresh_zones_block(list(pending))
            _LOGGER.warning(
                "Forion (%s): зоны %s не подтвердили команду %s (текущие коды: %s)",
                self.name,
                sorted(pending),
                cmd,
                {z: self._zones.get(z) for z in sorted(pending)},
            )

    async def async_send_part_command(self, part_modbus: int, cmd: int):
        part_zones = sorted(self.parts_zones.get(part_modbus, ()))
        self._busy_command = True
        try:
            # Для многодатчиковых разделов всегда идём позонно: общий регистр раздела 44096+
            # в С2000-ПП при постановке 5+ датчиков часто переполняет внутреннюю очередь Ориона
            await self._send_and_verify_zones(part_zones, cmd)
            self._parts[part_modbus] = cmd
        finally:
            self._busy_command = False

        self.async_set_updated_data(self._build_snapshot())

    async def async_send_zone_command(self, n_sh: int, cmd: int):
        self._busy_command = True
        try:
            await self._send_and_verify_zones([n_sh], cmd)
        finally:
            self._busy_command = False

        self.async_set_updated_data(self._build_snapshot())

    async def async_reset_part(self, part_modbus: int):
        part_zones = sorted(self.parts_zones.get(part_modbus, ()))
        self._busy_command = True
        try:
            await self._send_and_verify_zones(part_zones, CMD_CONTROL_OFF)
            await asyncio.sleep(RESET_PAUSE_SEC)
            await self._send_and_verify_zones(part_zones, CMD_ARM)
            self._parts[part_modbus] = CMD_ARM
        finally:
            self._busy_command = False

        self.async_set_updated_data(self._build_snapshot())

    async def async_reset_zone(self, n_sh: int):
        self._busy_command = True
        try:
            await self._send_and_verify_zones([n_sh], CMD_CONTROL_OFF)
            await asyncio.sleep(RESET_PAUSE_SEC)
            await self._send_and_verify_zones([n_sh], CMD_ARM)
        finally:
            self._busy_command = False

        self.async_set_updated_data(self._build_snapshot())

    async def async_set_relay(self, n_rl: int, state: bool):
        await self._write_coil(OFFSET_RELAYS + n_rl - 1, state)
        await asyncio.sleep(0.35)
        r_bit = await self._read_coils(OFFSET_RELAYS + n_rl - 1, 1)
        if r_bit:
            self._relays[n_rl] = bool(next(iter(r_bit)))
        self.async_set_updated_data(self._build_snapshot())
