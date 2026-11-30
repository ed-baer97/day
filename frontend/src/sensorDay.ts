import { api, type LevelReading } from "./api/client";
import type { TimeRange } from "./period";

export type SensorDay = {
  /** Газ, который уже был на первом замере срока. Это не поставка. */
  opening: number | null;
  closing: number | null;
  /** Поставок нет — приход не считаем из остатка, который уже был. */
  inflow: number;
  /** На сколько последний остаток срока ниже первого. Скачки датчика туда-обратно не складываются. */
  outflow: number;
  /** Последний известный остаток в часе или в дне. Текущий интервал, если срок включает сейчас, — тот же остаток, что и на остальных экранах. */
  series: (number | null)[];
  labels: string[];
  bucketStart: number[];
  bucketEnd: number[];
  includesNow: boolean;
};

export function emptySensorDay(range: TimeRange): SensorDay {
  return {
    opening: null,
    closing: null,
    inflow: 0,
    outflow: 0,
    series: Array(range.labels.length).fill(null),
    labels: range.labels,
    bucketStart: range.buckets.map((bucket) => bucket.startMs),
    bucketEnd: range.buckets.map((bucket) => bucket.endMs),
    includesNow: range.includesNow,
  };
}

function inRange(row: LevelReading, range: TimeRange): boolean {
  const time = new Date(row.recorded_at).getTime();
  return time >= range.start.getTime() && time < range.end.getTime();
}

function carrySeries(values: (number | null)[], range: TimeRange, now: Date): (number | null)[] {
  const series = values.slice();
  const current = range.indexAt(now.getTime());
  const lastIndex = range.includesNow && current >= 0 ? current : series.length - 1;
  let carry: number | null = null;
  for (let index = 0; index <= lastIndex && index < series.length; index++) {
    if (series[index] != null) carry = series[index];
    else if (carry != null) series[index] = carry;
  }
  return series;
}

export function spanFromReadings(rows: LevelReading[], range: TimeRange, now = new Date()): SensorDay {
  const ordered = [...rows].filter((row) => inRange(row, range)).sort(
    (a, b) => new Date(a.recorded_at).getTime() - new Date(b.recorded_at).getTime()
  );
  const base = emptySensorDay(range);
  if (ordered.length === 0) return base;
  const raw = base.series.slice();
  for (const row of ordered) {
    const index = range.indexAt(new Date(row.recorded_at).getTime());
    if (index >= 0) raw[index] = row.remainder_liters;
  }
  const series = carrySeries(raw, range, now);
  const opening = ordered[0].remainder_liters;
  const closing = ordered[ordered.length - 1].remainder_liters;
  return {
    ...base,
    opening,
    closing,
    outflow: Math.max(0, opening - closing),
    series,
  };
}

/** Текущий интервал и расход берутся из того же остатка, что карточки и карта. */
export function withLiveRemainder(day: SensorDay, remainder: number | null, now = new Date()): SensorDay {
  if (!day.includesNow || remainder == null) return day;
  const index = day.bucketStart.findIndex((start, place) => {
    const time = now.getTime();
    return time >= start && time < day.bucketEnd[place];
  });
  if (index < 0) return day;
  const series = day.series.slice();
  series[index] = remainder;
  return {
    ...day,
    closing: remainder,
    outflow: day.opening == null ? day.outflow : Math.max(0, day.opening - remainder),
    series,
  };
}

export function chartOf(
  series: (number | null)[],
  labels: string[],
  opening: number | null = null,
  live = false,
) {
  const start = series.findIndex((value) => value != null);
  if (start < 0) return { labels: [] as string[], values: [] as number[] };
  let end = series.length - 1;
  while (end > start && series[end] == null) end -= 1;
  const shownLabels = labels.slice(start, end + 1);
  const values = series.slice(start, end + 1).map((value) => value ?? 0);
  // Один день в начавшейся неделе — это последний замер. Без первого замера
  // линия рисуется нулём на всю ширину, хотя утром в резервуаре ещё был газ.
  if (values.length === 1 && opening != null && Math.abs(opening - values[0]) >= 1) {
    return {
      labels: [shownLabels[0], live ? "сейчас" : shownLabels[0]],
      values: [opening, values[0]],
    };
  }
  return { labels: shownLabels, values };
}

const HISTORY_BUCKET: Record<TimeRange["preset"], "hour" | "day"> = {
  today: "hour",
  day: "hour",
  week: "day",
  month: "day",
};

/** Один запрос на всю сеть: последний замер часа или дня, приход уже внутри ответа. */
export async function loadNetworkSpan(range: TimeRange): Promise<Map<string, SensorDay>> {
  const rows = await api.levelSeries({
    since: range.start.toISOString(),
    until: range.end.toISOString(),
    bucket: HISTORY_BUCKET[range.preset],
    offsetMinutes: -range.start.getTimezoneOffset(),
  });
  const now = new Date();
  const map = new Map<string, SensorDay>();
  for (const station of rows) {
    const inflow = station.inflow_liters || 0;
    const series: (number | null)[] = Array(range.labels.length).fill(null);
    let opening = 0;
    let closing = 0;
    let outflow = 0;
    let any = false;
    for (const tank of station.tanks ?? []) {
      const part: (number | null)[] = Array(range.labels.length).fill(null);
      for (const bucket of tank.buckets ?? []) {
        const index = range.indexAt(new Date(bucket.start).getTime());
        if (index >= 0) part[index] = bucket.liters;
      }
      const carried = carrySeries(part, range, now);
      if (tank.opening_liters == null || tank.closing_liters == null) continue;
      any = true;
      opening += tank.opening_liters;
      closing += tank.closing_liters;
      outflow += Math.max(0, tank.opening_liters - tank.closing_liters);
      carried.forEach((value, index) => {
        if (value == null) return;
        series[index] = (series[index] ?? 0) + value;
      });
    }
    if (!any) {
      map.set(station.station_id, { ...emptySensorDay(range), inflow });
      continue;
    }
    map.set(station.station_id, {
      opening,
      closing,
      inflow,
      outflow,
      series,
      labels: range.labels,
      bucketStart: range.buckets.map((bucket) => bucket.startMs),
      bucketEnd: range.buckets.map((bucket) => bucket.endMs),
      includesNow: range.includesNow,
    });
  }
  return map;
}
