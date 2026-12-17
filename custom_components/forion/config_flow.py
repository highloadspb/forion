import asyncio
import inspect
import logging
import voluptuous as vol
from pymodbus.client import AsyncModbusSerialClient, AsyncModbusTcpClient
from pymodbus.framer import FramerType
from homeassistant import config_entries
from homeassistant.components.file_upload import process_uploaded_file
from homeassistant.const import CONF_NAME
from homeassistant.core import callback
from homeassistant.helpers.selector import FileSelector, FileSelectorConfig

from .cnu_parser import parse_cnu_text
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
    CONF_CNU_FILE,
    CONF_PARSED_CNU,
    CONF_POLL_INTERVAL,
    DEFAULT_POLL_INTERVAL,
    CONF_ZONE_PROFILES,
    ADC_PROFILE_NONE,
    ADC_PROFILE_DIP34,
    ADC_PROFILE_RESISTANCE,
    ADC_PROFILES_LABELS,
    REG_DEVICE_TYPE,
)

_LOGGER = logging.getLogger(__name__)


def _read_cnu_from_upload(hass, uploaded_file_id: str) -> dict:
    with process_uploaded_file(hass, uploaded_file_id) as file_path:
        raw = file_path.read_bytes()
    for enc in ("cp1251", "utf-8", "latin1"):
        try:
            return parse_cnu_text(raw.decode(enc))
        except UnicodeDecodeError:
            continue
    raise ValueError("Не удалось декодировать файл .cnu")


async def _test_connection(data: dict) -> bool:
    if data[CONF_CONN_TYPE] == CONN_SERIAL:
        client = AsyncModbusSerialClient(
            port=data[CONF_PORT],
            framer=FramerType.RTU,
            baudrate=data[CONF_BAUDRATE],
            bytesize=8,
            parity=data.get(CONF_PARITY, "N"),
            stopbits=1,
            timeout=1.0,
            retries=0,
        )
    else:
        client = AsyncModbusTcpClient(
            host=data[CONF_HOST],
            port=data[CONF_TCP_PORT],
            timeout=2.0,
            retries=0,
        )

    try:
        connected = await client.connect()
        if not connected:
            return False

        sig = inspect.signature(client.read_holding_registers)
        id_kwarg = "device_id" if "device_id" in sig.parameters else "slave"

        for _ in range(3):
            await asyncio.sleep(0.3)
            try:
                res = await client.read_holding_registers(
                    address=REG_DEVICE_TYPE,
                    count=2,
                    **{id_kwarg: data[CONF_SLAVE_ID]},
                )
            except Exception:
                continue

            if not res.isError() and len(res.registers) >= 2:
                dev_type, dev_ver = tuple(res.registers[:2])
                return dev_type == 36 and dev_ver > 0

        return False
    except Exception:
        return False
    finally:
        client.close()


def _build_default_profiles(parsed_cnu: dict) -> dict[str, str]:
    """Автоматический подбор профиля АЦП по типу зоны из .cnu."""
    profiles: dict[str, str] = {}
    zones = parsed_cnu.get("zones", {})
    for k, meta in zones.items():
        sh_type = meta.get("type", 0)
        if sh_type == 6:
            profiles[str(k)] = ADC_PROFILE_DIP34
        elif sh_type in (1, 2, 3, 4, 5):
            profiles[str(k)] = ADC_PROFILE_RESISTANCE
        else:
            profiles[str(k)] = ADC_PROFILE_NONE
    return profiles


class ForionConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Мастер настройки С2000-ПП с загрузкой .cnu и выбором типов АЦП."""

    VERSION = 3

    def __init__(self):
        self._base_data = {}
        self._parsed_cnu = {}
        self._conn_data = {}

    async def async_step_user(self, user_input=None):
        errors = {}
        if user_input is not None:
            try:
                self._parsed_cnu = await self.hass.async_add_executor_job(
                    _read_cnu_from_upload, self.hass, user_input[CONF_CNU_FILE]
                )
                self._base_data = {
                    CONF_NAME: user_input[CONF_NAME],
                    CONF_CONN_TYPE: user_input[CONF_CONN_TYPE],
                    CONF_PARSED_CNU: self._parsed_cnu,
                }
                if user_input[CONF_CONN_TYPE] == CONN_SERIAL:
                    return await self.async_step_serial()
                return await self.async_step_tcp()
            except Exception as err:
                _LOGGER.error("Forion: ошибка разбора .cnu: %s", err)
                errors["base"] = "invalid_cnu"

        schema = vol.Schema(
            {
                vol.Required(CONF_NAME, default="С2000-ПП №1"): str,
                vol.Required(CONF_CNU_FILE): FileSelector(
                    FileSelectorConfig(accept=".cnu,.CNU")
                ),
                vol.Required(CONF_CONN_TYPE, default=CONN_SERIAL): vol.In(
                    {CONN_SERIAL: "Serial / USB (/dev/ttyUSB...)", CONN_TCP: "Modbus TCP"}
                ),
            }
        )
        return self.async_show_form(step_id="user", data_schema=schema, errors=errors)

    async def async_step_serial(self, user_input=None):
        errors = {}
        if user_input is not None:
            data = {**self._base_data, **user_input}
            if await _test_connection(data):
                self._conn_data = data
                return await self.async_step_zones()
            errors["base"] = "cannot_connect"

        default_baud = self._parsed_cnu.get("baudrate", 9600)
        default_parity = self._parsed_cnu.get("parity", "N")
        default_addr = self._parsed_cnu.get("slave_id", 1)

        schema = vol.Schema(
            {
                vol.Required(CONF_PORT, default="/dev/ttyUSB0"): str,
                vol.Required(CONF_BAUDRATE, default=default_baud): vol.In(
                    (1200, 2400, 9600, 19200, 38400, 57600, 115200)
                ),
                vol.Required(CONF_PARITY, default=default_parity): vol.In(
                    {"N": "None (нет)", "E": "Even (чётный)", "O": "Odd (нечётный)"}
                ),
                vol.Required(CONF_SLAVE_ID, default=default_addr): vol.All(
                    int, vol.Range(min=1, max=247)
                ),
                vol.Required(CONF_POLL_INTERVAL, default=DEFAULT_POLL_INTERVAL): vol.All(
                    vol.Coerce(float), vol.Range(min=1.0, max=30.0)
                ),
            }
        )
        return self.async_show_form(step_id="serial", data_schema=schema, errors=errors)

    async def async_step_tcp(self, user_input=None):
        errors = {}
        if user_input is not None:
            data = {**self._base_data, **user_input}
            if await _test_connection(data):
                self._conn_data = data
                return await self.async_step_zones()
            errors["base"] = "cannot_connect"

        default_addr = self._parsed_cnu.get("slave_id", 1)
        schema = vol.Schema(
            {
                vol.Required(CONF_HOST): str,
                vol.Required(CONF_TCP_PORT, default=502): vol.All(int, vol.Range(min=1, max=65535)),
                vol.Required(CONF_SLAVE_ID, default=default_addr): vol.All(
                    int, vol.Range(min=1, max=247)
                ),
                vol.Required(CONF_POLL_INTERVAL, default=DEFAULT_POLL_INTERVAL): vol.All(
                    vol.Coerce(float), vol.Range(min=1.0, max=30.0)
                ),
            }
        )
        return self.async_show_form(step_id="tcp", data_schema=schema, errors=errors)

    async def async_step_zones(self, user_input=None):
        """Шаг выбора типа АЦП для каждой зоны из .cnu."""
        zones = self._parsed_cnu.get("zones", {})
        defaults = _build_default_profiles(self._parsed_cnu)

        if user_input is not None:
            full_data = {
                **self._conn_data,
                CONF_ZONE_PROFILES: user_input,
            }
            return self.async_create_entry(title=full_data[CONF_NAME], data=full_data)

        fields = {}
        for k in sorted(zones.keys(), key=int):
            fields[vol.Required(str(k), default=defaults.get(str(k), ADC_PROFILE_NONE))] = vol.In(
                ADC_PROFILES_LABELS
            )

        return self.async_show_form(step_id="zones", data_schema=vol.Schema(fields))

    @staticmethod
    @callback
    def async_get_options_flow(config_entry):
        return ForionOptionsFlowHandler(config_entry)


class ForionOptionsFlowHandler(config_entries.OptionsFlow):
    """Перезагрузка .cnu, изменение профилей зон и параметров подключения."""

    def __init__(self, config_entry):
        self._entry = config_entry

    async def async_step_init(self, user_input=None):
        errors = {}
        cnu = self._entry.data.get(CONF_PARSED_CNU, {})
        zones = cnu.get("zones", {})
        saved_profiles = {
            **_build_default_profiles(cnu),
            **self._entry.data.get(CONF_ZONE_PROFILES, {}),
            **self._entry.options.get(CONF_ZONE_PROFILES, {}),
        }
        cur_poll = float(self._entry.options.get(
            CONF_POLL_INTERVAL, self._entry.data.get(CONF_POLL_INTERVAL, DEFAULT_POLL_INTERVAL)
        ))

        if user_input is not None:
            uploaded_cnu = user_input.pop(CONF_CNU_FILE, None)
            poll_val = user_input.pop(CONF_POLL_INTERVAL)

            if uploaded_cnu:
                try:
                    new_cnu = await self.hass.async_add_executor_job(
                        _read_cnu_from_upload, self.hass, uploaded_cnu
                    )
                    new_defaults = _build_default_profiles(new_cnu)
                    # Сохраняем ранее выбранные профили для зон, которые остались в новом конфиге
                    merged_profiles = {
                        k: user_input.get(k, saved_profiles.get(k, default_prof))
                        for k, default_prof in new_defaults.items()
                    }
                    new_data = {
                        **self._entry.data,
                        CONF_PARSED_CNU: new_cnu,
                        CONF_ZONE_PROFILES: merged_profiles,
                    }
                    self.hass.config_entries.async_update_entry(self._entry, data=new_data)
                    return self.async_create_entry(
                        title="",
                        data={
                            CONF_POLL_INTERVAL: poll_val,
                            CONF_ZONE_PROFILES: merged_profiles,
                        },
                    )
                except Exception as err:
                    _LOGGER.error("Forion: ошибка обновления .cnu: %s", err)
                    errors["base"] = "invalid_cnu"
            else:
                return self.async_create_entry(
                    title="",
                    data={
                        CONF_POLL_INTERVAL: poll_val,
                        CONF_ZONE_PROFILES: user_input,
                    },
                )

        fields = {
            vol.Optional(CONF_CNU_FILE): FileSelector(
                FileSelectorConfig(accept=".cnu,.CNU")
            ),
            vol.Required(CONF_POLL_INTERVAL, default=cur_poll): vol.All(
                vol.Coerce(float), vol.Range(min=1.0, max=30.0)
            ),
        }
        for k in sorted(zones.keys(), key=int):
            fields[vol.Required(str(k), default=saved_profiles.get(str(k), ADC_PROFILE_NONE))] = vol.In(
                ADC_PROFILES_LABELS
            )

        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema(fields),
            errors=errors,
        )
