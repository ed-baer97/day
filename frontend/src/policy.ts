import policy from "../../backend/app/domain/level_policy.json";

/** Те же числа, что в backend/app/domain/level_policy.json. */
export const LOW_FILL_PERCENT = policy.low_fill_percent;
export const SAFE_FILL_PERCENT = policy.safe_fill_percent;
export const POLL_MS = policy.poll_seconds * 1000;
export const SENSOR_POLL_SECONDS = policy.sensor_poll_seconds;
export const SENSOR_FLOOR_VOLTS = policy.sensor_floor_volts;
export const SENSOR_ONE_PERCENT_VOLTS = policy.sensor_one_percent_volts;
export const SENSOR_STALE_SECONDS = policy.sensor_stale_seconds;

/** «10 мин» или «45 сек» — как написано в подписи к порогу связи. */
export function staleAfterLabel(seconds: number = SENSOR_STALE_SECONDS): string {
  if (seconds >= 60 && seconds % 60 === 0) return `${seconds / 60} мин`;
  return `${seconds} сек`;
}
/** 0,07 В → 0 %, 0,70 В → 1 %. Выше 0,70 В возвращает null: там работает прямая калибровки. */
export function fineFillPercent(volts: number | null | undefined): number | null {
  if (volts == null || !Number.isFinite(volts) || volts >= SENSOR_ONE_PERCENT_VOLTS) return null;
  if (volts <= SENSOR_FLOOR_VOLTS) return 0;
  const span = SENSOR_ONE_PERCENT_VOLTS - SENSOR_FLOOR_VOLTS;
  return Math.round(((volts - SENSOR_FLOOR_VOLTS) / span) * 10) / 10;
}

export const DIAL_MIN_PERCENT = policy.dial_min_percent;
export const DIAL_MAX_PERCENT = policy.dial_max_percent;

/** Свободный объём до полной ёмкости резервуара. */
export function freeVolumeLiters(
  capacity: number,
  remainder: number | null | undefined,
): number | null {
  if (remainder == null || capacity <= 0) return null;
  return Math.max(0, capacity - remainder);
}

/** Свободный объём безопасного слива до предельного уровня заполнения (из level_policy.json). */
export function safeRefillLiters(
  capacity: number,
  remainder: number | null | undefined,
  maxFillPercent: number = SAFE_FILL_PERCENT,
): number | null {
  if (remainder == null || capacity <= 0) return null;
  return Math.max(0, Math.round((capacity * maxFillPercent) / 100) - remainder);
}
