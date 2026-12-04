"""LPG Local Token Vault — локальное зашифрованное хранилище токенов с GUI и MCP-доступом."""

__version__ = "0.1.0"

CATEGORIES: tuple[tuple[str, str], ...] = (
    ("central_server", "Центральный сервер"),
    ("station_edge", "Заправка (station-edge)"),
    ("shelly", "Датчики Shelly"),
    ("vps_ssh", "VPS / SSH"),
    ("other", "Другое"),
)

CATEGORY_LABELS: dict[str, str] = dict(CATEGORIES)
VALID_CATEGORIES: frozenset[str] = frozenset(CATEGORY_LABELS.keys())
