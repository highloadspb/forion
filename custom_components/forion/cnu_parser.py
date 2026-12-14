"""Парсер файлов конфигурации .cnu для С2000-ПП (по алгоритму ConfigC2000PP Кузьминова)."""

from __future__ import annotations

SPEED_MAP = {
    0: 1200,
    1: 2400,
    2: 9600,
    3: 19200,
    4: 38400,
    5: 57600,
    6: 115200,
}

PARITY_MAP = {
    0: "N",
    1: "E",
    2: "O",
}


def parse_cnu_text(content: str) -> dict:
    """Разбор текстового содержимого файла .cnu из UProg."""
    device_type = 0
    device_version = 0
    length_config = 0
    data_config: list[int] = []

    for raw_line in content.splitlines():
        line = raw_line.strip()
        if not line:
            continue

        if line.startswith("LineCount="):
            continue
        elif line.startswith("Line"):
            parts = line.split("=", 1)
            if len(parts) == 2 and parts[0][4:].isdigit():
                row = int(parts[0][4:])
                if row > 0:
                    row -= 1
                    vals = parts[1].split()
                    for col, val_str in enumerate(vals):
                        idx = 32 * row + col
                        if idx < len(data_config):
                            data_config[idx] = int(val_str) & 0xFF
        elif line.startswith("DeviceType="):
            device_type = int(line.split("=", 1)[1].strip())
        elif line.startswith("DeviceVersion="):
            device_version = int(line.split("=", 1)[1].strip())
        elif line.startswith("LengthConfiguration="):
            length_config = int(line.split("=", 1)[1].strip())
            if length_config < 4223:
                raise ValueError("Неверная длина конфигурации в файле .cnu")
            data_config = [0] * (length_config + 1)

    if device_type != 36:
        raise ValueError(f"Неверный тип прибора в .cnu: {device_type} (ожидался 36 — С2000-ПП)")
    if len(data_config) <= 4223:
        raise ValueError("Файл .cnu повреждён или не содержит полную таблицу трансляции")

    baudrate = SPEED_MAP.get(data_config[8], 9600)
    parity = PARITY_MAP.get(data_config[9], "N")
    slave_id = data_config[11] if data_config[11] > 0 else 1
    auto_adc = bool(data_config[44] & 2)

    zones: dict[int, dict] = {}
    parts_zones: dict[int, list[int]] = {}
    adc_zones: list[int] = []

    for n_sh in range(1, 513):
        base = 507 + n_sh * 5
        dev = data_config[base]
        num = data_config[base + 1]
        part = data_config[base + 2]
        sh_type = data_config[base + 4]

        if dev != 0xFF and num != 0xFF and part not in (0, 0xFF) and sh_type not in (0, 0xFF):
            zones[n_sh] = {
                "dev": dev,
                "num": num,
                "part": part,
                "type": sh_type,
            }
            parts_zones.setdefault(part, []).append(n_sh)
            if sh_type == 6:
                adc_zones.append(n_sh)

    relays: list[int] = []
    for n_rl in range(1, 256):
        base = 3070 + n_rl * 2
        dev = data_config[base]
        num = data_config[base + 1]
        if dev not in (0, 0xFF) and num not in (0, 0xFF):
            relays.append(n_rl)

    parts: dict[int, int] = {}
    for n_part in range(1, 65):
        base = 4095 + n_part * 2
        orion_part = (data_config[base] << 8) | data_config[base - 1]
        if orion_part not in (0, 0xFFFF):
            parts[n_part] = orion_part

    # Если разделы в таблице разделов не заполнены явно, берём их из привязки зон
    for part_idx in parts_zones:
        parts.setdefault(part_idx, part_idx)

    return {
        "device_version": device_version,
        "baudrate": baudrate,
        "parity": parity,
        "slave_id": slave_id,
        "auto_adc": auto_adc,
        "zones": zones,               # {n_sh (1..512): {"dev", "num", "part", "type"}}
        "adc_zones": adc_zones,       # [n_sh, ...] (шлейфы типа 6)
        "parts": parts,               # {n_part_modbus (1..64): n_part_orion}
        "parts_zones": parts_zones,   # {n_part_modbus: [n_sh, ...]}
        "relays": relays,             # [n_rl (1..255), ...]
    }
