"""Конфигурация станционного узла АГЗС (АСКА-02 + УЗГС-01)."""

from __future__ import annotations

import os
import urllib.parse
from dataclasses import dataclass, field
from pathlib import Path
from uuid import UUID, uuid5

_DEFAULT_DISPENSER_NS = UUID("6ba7b811-9dad-11d1-80b4-00c04fd430c8")
MIN_PUMP_ADDRESS = 1
MAX_PUMP_ADDRESS = 8
_LOCAL_HTTP_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})


def load_dotenv(path: Path) -> None:
    """Читает ключ=значение из .env в переменные окружения, не перезаписывая уже заданные."""
    if not path.is_file():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


def resolve_preferred_port(configured: str) -> str:
    """Предпочитает стабильный /dev/serial/by-id/ для FTDI, если он есть."""
    import glob

    if configured.startswith("/dev/serial/by-id/"):
        return configured
    by_id = sorted(glob.glob("/dev/serial/by-id/*FTDI*") + glob.glob("/dev/serial/by-id/*A5069RR4*"))
    if by_id:
        return by_id[0]
    if Path(configured).exists() or configured.upper().startswith("COM"):
        return configured
    return configured


_resolve_preferred_port = resolve_preferred_port


def _parse_bool(raw: str | None, *, default: bool = False) -> bool:
    if raw is None:
        return default
    token = raw.strip().lower()
    if not token:
        return default
    if token in {"1", "true", "yes", "on"}:
        return True
    if token in {"0", "false", "no", "off"}:
        return False
    return default


def validate_vps_url(url: str, *, allow_insecure_http: bool = False) -> str:
    """Проверяет URL центрального сервера: для X-Device-Token требуется https:// (или явный флаг стенда)."""
    cleaned = (url or "").strip().rstrip("/")
    if not cleaned:
        raise ValueError("Укажите AGZS_VPS_BASE_URL")
    parsed = urllib.parse.urlsplit(cleaned)
    scheme = parsed.scheme.lower()
    host = (parsed.hostname or "").lower()
    if scheme not in {"https", "http"} or not host:
        raise ValueError(f"Некорректный URL VPS '{url}': ожидается https://<host>")
    if parsed.username or parsed.password:
        raise ValueError("URL VPS не должен содержать встроенные учётные данные (user:pass@)")
    if scheme == "http" and host not in _LOCAL_HTTP_HOSTS and not allow_insecure_http:
        raise ValueError(
            "Открытый http:// запрещён для передачи X-Device-Token: "
            "используйте https:// или AGZS_ALLOW_INSECURE_HTTP=1 на стенде"
        )
    return cleaned


def _parse_addresses(raw: str) -> tuple[int, ...]:
    items: list[int] = []
    for part in raw.split(","):
        token = part.strip()
        if not token:
            continue
        addr = int(token)
        if addr < MIN_PUMP_ADDRESS or addr > MAX_PUMP_ADDRESS:
            raise ValueError(
                f"Адрес колонки Искра 1.72 должен быть в диапазоне {MIN_PUMP_ADDRESS}..{MAX_PUMP_ADDRESS}, получено: {addr}"
            )
        if addr not in items:
            items.append(addr)
    if not items:
        raise ValueError(
            f"Укажите хотя бы один адрес колонки в AGZS_PUMP_ADDRESSES ({MIN_PUMP_ADDRESS}..{MAX_PUMP_ADDRESS})"
        )
    return tuple(items)


def _parse_dispenser_map(raw: str, station_id: str, station_code: str = "") -> dict[int, str]:
    mapping: dict[int, str] = {}
    for pair in raw.split(","):
        item = pair.strip()
        if not item or ":" not in item:
            continue
        addr_str, disp_uuid = item.split(":", 1)
        addr = int(addr_str.strip())
        if addr < MIN_PUMP_ADDRESS or addr > MAX_PUMP_ADDRESS:
            raise ValueError(
                f"Адрес колонки в AGZS_DISPENSER_MAP должен быть в диапазоне {MIN_PUMP_ADDRESS}..{MAX_PUMP_ADDRESS}, получено: {addr}"
            )
        UUID(disp_uuid.strip())  # валидация UUID
        mapping[addr] = disp_uuid.strip()
    base_seed = str(UUID(station_id)) if station_id else (station_code.strip() or "local")
    for addr in range(MIN_PUMP_ADDRESS, MAX_PUMP_ADDRESS + 1):
        if addr not in mapping:
            mapping[addr] = str(uuid5(_DEFAULT_DISPENSER_NS, f"{base_seed}:pump:{addr}"))
    return mapping


@dataclass(frozen=True)
class FrameLayout:
    """Калибровочная раскладка 23-байтного ответного кадра «Искра 1.72»."""

    frame_length: int = 23
    soh_byte: int = 0x01
    etx_offset: int = 21
    etx_byte: int = 0x03
    bcc_offset: int = 22
    addr_offset: int = 1
    cmd_offset: int = 3
    state_slice: tuple[int, int] = (19, 21)
    error_slice: tuple[int, int] = (17, 19)
    price_slice: tuple[int, int] = (5, 11)
    volume_slice: tuple[int, int] = (11, 17)
    flags_slice: tuple[int, int] = (19, 21)
    checksum_mode: str = "xor"  # xor | sum7 | sum8 | any

    @property
    def tx_checksum_mode(self) -> str:
        """Фактический режим КС для исходящих кадров (для 'any' используется 'xor')."""
        return "xor" if self.checksum_mode == "any" else self.checksum_mode


@dataclass
class EdgeSettings:
    serial_port: str = "COM7"
    serial_baudrate: int = 9600
    serial_timeout_sec: float = 1.0
    pump_addresses: tuple[int, ...] = (1, 2)
    poll_interval_sec: float = 0.5
    source_mode: str = "serial"  # serial | emulator
    protocol: str = "iskra_172"  # только подтверждённые: iskra_172
    checksum_mode: str = "xor"
    read_only: bool = False
    auto_stop_on_finish: bool = True
    auto_reset_on_stop: bool = True
    auto_reset_delay_sec: float = 15.0
    auto_reset_stopped_delay_sec: float = 0.0
    inter_frame_delay_sec: float = 0.05
    counter_reconcile_interval_sec: float = 0.0
    db_path: Path = field(default_factory=lambda: Path("station_edge.db"))
    save_raw_frames: bool = False
    trace_frames: bool = False
    vps_base_url: str = ""
    allow_insecure_http: bool = False
    device_token: str = ""
    station_code: str = ""
    station_id: str = ""
    tank_id: str = ""
    dispenser_map: dict[int, str] = field(default_factory=dict)
    sync_enabled: bool = True
    sync_interval_sec: float = 5.0
    tank_poll_interval_sec: float = 30.0
    tank_capacity_liters: float | None = None
    shift_start_hour: int = 8
    shift_hours: int = 12
    monitor_refresh_sec: float = 2.0
    monitor_recent_limit: int = 8
    monitor_kiosk: bool = False
    currency_symbol: str = "₸"
    update_channel: str = "stable"
    releases_dir: Path = field(default_factory=lambda: Path("releases"))
    update_idle_quiet_sec: float = 60.0
    lock_buttons_on_update: bool = False
    pump_buttons_mode: str = "enable"
    release_public_key: str = ""
    release_signing_key: str = ""
    require_release_signature: bool = True
    layout: FrameLayout = field(default_factory=FrameLayout)

    def __post_init__(self) -> None:
        if self.read_only:
            self.auto_reset_on_stop = False
            self.auto_stop_on_finish = False

    def validate_vps_binding(self, *, require_tank: bool = True) -> None:
        """Проверяет явную привязку к станции и VPS перед сетевой синхронизацией/OTA."""
        validate_vps_url(self.vps_base_url, allow_insecure_http=self.allow_insecure_http)
        if not self.device_token.strip():
            raise ValueError("Укажите AGZS_DEVICE_TOKEN")
        if not self.station_code.strip():
            raise ValueError("Укажите AGZS_STATION_CODE")
        if not self.station_id.strip():
            raise ValueError("Укажите AGZS_STATION_ID (UUID)")
        UUID(self.station_id.strip())
        if require_tank:
            if not self.tank_id.strip():
                raise ValueError("Укажите AGZS_TANK_ID (UUID)")
            UUID(self.tank_id.strip())

    @classmethod
    def from_env(cls, dotenv_path: Path | None = None) -> "EdgeSettings":
        load_dotenv(dotenv_path or Path(".env"))
        serial_port = os.environ.get("AGZS_SERIAL_PORT", "COM7").strip() or "COM7"
        serial_baudrate = int(os.environ.get("AGZS_SERIAL_BAUDRATE", "9600").strip() or "9600")
        if serial_baudrate <= 0:
            raise ValueError("AGZS_SERIAL_BAUDRATE должен быть больше 0")
        serial_timeout_sec = float(os.environ.get("AGZS_SERIAL_TIMEOUT_SEC", "1.5").strip() or "1.5")
        if serial_timeout_sec <= 0:
            raise ValueError("AGZS_SERIAL_TIMEOUT_SEC должен быть больше 0")
        pump_addresses = _parse_addresses(os.environ.get("AGZS_PUMP_ADDRESSES", "1,2"))
        poll_interval_sec = float(os.environ.get("AGZS_POLL_INTERVAL_SEC", "0.5").strip() or "0.5")
        if poll_interval_sec < 0:
            raise ValueError("AGZS_POLL_INTERVAL_SEC должен быть >= 0")
        source_mode = os.environ.get("AGZS_SOURCE_MODE", "serial").strip().lower() or "serial"
        if source_mode not in {"serial", "emulator"}:
            raise ValueError("AGZS_SOURCE_MODE должен быть 'serial' или 'emulator'")

        protocol = os.environ.get("AGZS_PROTOCOL", "iskra_172").strip().lower() or "iskra_172"
        if protocol not in {"iskra_172"}:
            raise ValueError(
                "AGZS_PROTOCOL: разрешён только iskra_172. "
                "aska02_native не активирован — нет подтверждённой спецификации прошивки АСКА-02 07.2026"
            )
        read_only = _parse_bool(os.environ.get("AGZS_READ_ONLY"), default=False)
        auto_stop_on_finish = _parse_bool(os.environ.get("AGZS_AUTO_STOP_ON_FINISH"), default=True)
        auto_reset_on_stop = _parse_bool(os.environ.get("AGZS_AUTO_RESET"), default=True)
        auto_reset_delay_sec = float(os.environ.get("AGZS_AUTO_RESET_DELAY_SEC", "15.0").strip() or "15.0")
        if auto_reset_delay_sec < 0:
            raise ValueError("AGZS_AUTO_RESET_DELAY_SEC должен быть >= 0")
        auto_reset_stopped_delay_sec = float(
            os.environ.get("AGZS_AUTO_RESET_STOPPED_DELAY_SEC", "0").strip() or "0"
        )
        if auto_reset_stopped_delay_sec < 0:
            raise ValueError("AGZS_AUTO_RESET_STOPPED_DELAY_SEC должен быть >= 0")
        inter_frame_delay_sec = float(os.environ.get("AGZS_INTER_FRAME_DELAY_SEC", "0.05").strip() or "0.05")
        if inter_frame_delay_sec < 0:
            raise ValueError("AGZS_INTER_FRAME_DELAY_SEC должен быть >= 0")
        counter_reconcile_interval_sec = float(
            os.environ.get("AGZS_COUNTER_RECONCILE_INTERVAL_SEC", "0").strip() or "0"
        )
        if counter_reconcile_interval_sec < 0:
            raise ValueError("AGZS_COUNTER_RECONCILE_INTERVAL_SEC должен быть >= 0")
        if read_only:
            auto_reset_on_stop = False
            auto_stop_on_finish = False

        checksum_mode = os.environ.get("AGZS_ISKRA_CHECKSUM_MODE", "xor").strip().lower() or "xor"
        if checksum_mode not in {"xor", "sum7", "sum8", "any"}:
            raise ValueError("AGZS_ISKRA_CHECKSUM_MODE должен быть xor, sum7, sum8 или any")

        db_path = Path(os.environ.get("AGZS_DB_PATH", "station_edge.db").strip() or "station_edge.db")
        save_raw = _parse_bool(os.environ.get("AGZS_SAVE_RAW_FRAMES"), default=False)
        trace_frames = _parse_bool(os.environ.get("AGZS_TRACE_FRAMES"), default=False)
        vps_base_url = os.environ.get("AGZS_VPS_BASE_URL", "").strip().rstrip("/")
        allow_insecure_http = _parse_bool(os.environ.get("AGZS_ALLOW_INSECURE_HTTP"), default=False)
        device_token = os.environ.get("AGZS_DEVICE_TOKEN", "").strip()
        station_code = os.environ.get("AGZS_STATION_CODE", "").strip()
        station_id = os.environ.get("AGZS_STATION_ID", "").strip()
        tank_id = os.environ.get("AGZS_TANK_ID", "").strip()
        if station_id:
            UUID(station_id)
        if tank_id:
            UUID(tank_id)

        dispenser_map = _parse_dispenser_map(
            os.environ.get("AGZS_DISPENSER_MAP", ""),
            station_id,
            station_code,
        )
        sync_enabled = _parse_bool(os.environ.get("AGZS_SYNC_ENABLED"), default=True)
        sync_interval_sec = float(os.environ.get("AGZS_SYNC_INTERVAL_SEC", "5.0").strip() or "5.0")
        if sync_interval_sec < 0:
            raise ValueError("AGZS_SYNC_INTERVAL_SEC должен быть >= 0")

        tank_poll_interval_sec = float(
            os.environ.get("AGZS_TANK_POLL_INTERVAL_SEC", "30.0").strip() or "30.0"
        )
        if tank_poll_interval_sec < 0:
            raise ValueError("AGZS_TANK_POLL_INTERVAL_SEC должен быть >= 0")

        raw_tank_cap = os.environ.get("AGZS_TANK_CAPACITY_LITERS", "").strip()
        tank_capacity_liters: float | None = None
        if raw_tank_cap:
            tank_capacity_liters = float(raw_tank_cap)
            if tank_capacity_liters <= 0:
                raise ValueError("AGZS_TANK_CAPACITY_LITERS должен быть больше 0")

        shift_start_hour = int(os.environ.get("AGZS_SHIFT_START_HOUR", "8").strip() or "8")
        if shift_start_hour < 0 or shift_start_hour > 23:
            raise ValueError("AGZS_SHIFT_START_HOUR должен быть в диапазоне 0..23")

        shift_hours = int(os.environ.get("AGZS_SHIFT_HOURS", "12").strip() or "12")
        if shift_hours < 1 or shift_hours > 24:
            raise ValueError("AGZS_SHIFT_HOURS должен быть в диапазоне 1..24")

        monitor_refresh_sec = float(os.environ.get("AGZS_MONITOR_REFRESH_SEC", "2.0").strip() or "2.0")
        if monitor_refresh_sec <= 0:
            raise ValueError("AGZS_MONITOR_REFRESH_SEC должен быть больше 0")

        monitor_recent_limit = int(os.environ.get("AGZS_MONITOR_RECENT_LIMIT", "8").strip() or "8")
        if monitor_recent_limit < 0:
            raise ValueError("AGZS_MONITOR_RECENT_LIMIT должен быть >= 0")

        monitor_kiosk = _parse_bool(os.environ.get("AGZS_MONITOR_KIOSK"), default=False)
        currency_symbol = os.environ.get("AGZS_CURRENCY", "₸").strip() or "₸"
        update_channel = os.environ.get("AGZS_UPDATE_CHANNEL", "stable").strip().lower() or "stable"
        if update_channel not in {"stable", "canary", "ring0", "ring1", "ring2"}:
            raise ValueError("AGZS_UPDATE_CHANNEL должен быть 'ring0', 'ring1', 'ring2', 'canary' или 'stable'")
        releases_dir = Path(os.environ.get("AGZS_RELEASES_DIR", "releases").strip() or "releases")
        update_idle_quiet_sec = float(
            os.environ.get("AGZS_UPDATE_IDLE_QUIET_SEC", "60.0").strip() or "60.0"
        )
        if update_idle_quiet_sec < 0:
            raise ValueError("AGZS_UPDATE_IDLE_QUIET_SEC должен быть >= 0")
        lock_buttons_on_update = _parse_bool(os.environ.get("AGZS_LOCK_BUTTONS_ON_UPDATE"), default=False)
        pump_buttons_mode = os.environ.get("AGZS_PUMP_BUTTONS_MODE", "enable").strip().lower() or "enable"
        if pump_buttons_mode not in {"lock-reset", "enable"}:
            raise ValueError("AGZS_PUMP_BUTTONS_MODE должен быть 'lock-reset' или 'enable'")
        release_public_key = os.environ.get("AGZS_RELEASE_PUBLIC_KEY", "").strip()
        release_signing_key = os.environ.get("AGZS_RELEASE_SIGNING_KEY", "").strip()
        require_release_signature = _parse_bool(
            os.environ.get("AGZS_REQUIRE_RELEASE_SIGNATURE"), default=True
        )

        layout = FrameLayout(checksum_mode=checksum_mode)
        if serial_port.startswith("/dev/ttyUSB"):
            serial_port = resolve_preferred_port(serial_port)

        return cls(
            serial_port=serial_port,
            serial_baudrate=serial_baudrate,
            serial_timeout_sec=serial_timeout_sec,
            pump_addresses=pump_addresses,
            poll_interval_sec=poll_interval_sec,
            source_mode=source_mode,
            protocol=protocol,
            checksum_mode=checksum_mode,
            read_only=read_only,
            auto_stop_on_finish=auto_stop_on_finish,
            auto_reset_on_stop=auto_reset_on_stop,
            auto_reset_delay_sec=auto_reset_delay_sec,
            auto_reset_stopped_delay_sec=auto_reset_stopped_delay_sec,
            inter_frame_delay_sec=inter_frame_delay_sec,
            counter_reconcile_interval_sec=counter_reconcile_interval_sec,
            db_path=db_path,
            save_raw_frames=save_raw,
            trace_frames=trace_frames,
            vps_base_url=vps_base_url,
            allow_insecure_http=allow_insecure_http,
            device_token=device_token,
            station_code=station_code,
            station_id=station_id,
            tank_id=tank_id,
            dispenser_map=dispenser_map,
            sync_enabled=sync_enabled,
            sync_interval_sec=sync_interval_sec,
            tank_poll_interval_sec=tank_poll_interval_sec,
            tank_capacity_liters=tank_capacity_liters,
            shift_start_hour=shift_start_hour,
            shift_hours=shift_hours,
            monitor_refresh_sec=monitor_refresh_sec,
            monitor_recent_limit=monitor_recent_limit,
            monitor_kiosk=monitor_kiosk,
            currency_symbol=currency_symbol,
            update_channel=update_channel,
            releases_dir=releases_dir,
            update_idle_quiet_sec=update_idle_quiet_sec,
            lock_buttons_on_update=lock_buttons_on_update,
            pump_buttons_mode=pump_buttons_mode,
            release_public_key=release_public_key,
            release_signing_key=release_signing_key,
            require_release_signature=require_release_signature,
            layout=layout,
        )

    def dispenser_uuid(self, address: int) -> str:
        if address in self.dispenser_map:
            return self.dispenser_map[address]
        base_seed = self.station_id.strip() or self.station_code.strip() or "local"
        return str(uuid5(_DEFAULT_DISPENSER_NS, f"{base_seed}:pump:{address}"))
