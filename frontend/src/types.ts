export type MapPointKind = "factory" | "truck" | "station";

export interface MapPoint {
  id: string;
  kind: MapPointKind;
  name: string;
  lat: number;
  lon: number;
  status?: string | null;
  meta?: Record<string, unknown> | null;
}

export type LinkQuality = "good" | "fair" | "weak";
export type SensorStatus = "ok" | "warn" | "offline";

export interface Tank {
  id: string;
  code: string;
  capacity_liters: number;
  has_electronic_sensor: boolean;
  actual_remainder_liters?: number | null;
  calculated_remainder_liters?: number | null;
  /** Цифровой уровень: Rochester Junior снимает SRG-1-WAVE */
  level_source: string;
  last_measured_at?: string | null;
  temperature_c: number;
  /** Смартфон АГЗС, через который уходит замер */
  phone_label: string;
  link_quality: LinkQuality;
}

export interface StationDetail {
  id: string;
  code: string;
  name: string;
  address?: string | null;
  lat: number;
  lon: number;
  is_active: boolean;
  tanks: Tank[];
  /** Остаток на начало суток (книга) */
  opening_remainder_liters: number;
  remainder_liters?: number | null;
  capacity_liters?: number | null;
  /** Доставлено газовозами за сутки */
  receipts_day_liters: number;
  /** Прошло через колонки (продажи) за сутки */
  consumption_day_liters: number;
  consumption_week_liters: number;
  consumption_month_liters: number;
  sales_day_count: number;
  /** Сколько раз газовоз слил на АГЗС за сутки */
  delivery_count_day: number;
  /** Средний объём одной заправки клиента, л */
  avg_fill_liters: number;
  recent_fills: FillEvent[];
  recent_deliveries: { plate: string; liters: number; occurred_at: string }[];
  active_trucks: { plate: string; status: string }[];
  balance_status: string;
  calculated_vs_actual_delta?: number | null;
  price_kzt_per_liter: number;
  pumps: PumpFiscal[];
}

/**
 * Колонка (ТРК) и её онлайн-ККМ.
 * Цепочка: счётчик ТРК → чек на ККМ → ОФД → КГД.
 */
export interface FillEvent {
  liters: number;
  occurred_at: string;
  pump_code: string;
  price_kzt_per_liter: number;
}

export interface PumpFiscal {
  id: string;
  code: string;
  kkm_serial: string;
  /** false — ККМ в автономном режиме, чеки копятся и не уходят в ОФД */
  kkm_online: boolean;
  /** Связь Topaz-119-28M → RS-232 → LTE-шлюз */
  link_status: SensorStatus;
  counter_liters: number;
  /** незавершённая заправка: уже на счётчике, чек ещё не пробит */
  pouring_liters: number;
  fills: number;
  /** пробито на ККМ */
  kkm_liters: number;
  kkm_receipts: number;
  kkm_amount_kzt: number;
  /** получено ОФД и передано в КГД */
  ofd_liters: number;
  ofd_receipts: number;
  ofd_last_at: string;
}

export interface BatchTrailEvent {
  id: string;
  node_type: string;
  occurred_at: string;
  title: string;
  description?: string | null;
  volume_liters?: number | null;
}

export interface BatchTrail {
  batch: {
    id: string;
    trail_code: string;
    status: string;
    volume_liters: number;
  };
  chain: string[];
  events: BatchTrailEvent[];
}

export interface DiscrepancyEvent {
  id: string;
  station_id: string;
  event_type: string;
  severity: string;
  delta_liters?: number | null;
  title: string;
  description?: string | null;
  is_resolved: boolean;
  detected_at: string;
}
