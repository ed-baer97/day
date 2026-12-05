import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { api, type PublicStation, type PublicTank } from "./api/client";
import { useAuth } from "./auth";
import { useCatalog } from "./catalog";
import { periodFromKey, periodKey, resolveRange, todayPeriod, type TimeRange, type ViewPeriod } from "./period";
import { LOW_FILL_PERCENT, POLL_MS } from "./policy";
import { emptySensorDay, loadNetworkSpan, withLiveRemainder, type SensorDay } from "./sensorDay";

export { LOW_FILL_PERCENT };

export function isLowFill(fill: number | null | undefined): boolean {
  return fill != null && fill < LOW_FILL_PERCENT;
}

/** Ниже 1 % — шаг 0,1. Выше — целый процент. Пол в 1 % больше не держим. */
export function gaugePercent(fill: number | null | undefined): number | null {
  if (fill == null || Number.isNaN(fill)) return null;
  const clamped = Math.max(0, Math.min(100, fill));
  if (clamped > 0 && clamped < 1) return Math.round(clamped * 10) / 10;
  return Math.round(clamped);
}

export type LiveLevel = {
  code: string;
  tanks: PublicTank[];
  remainder: number | null;
  capacity: number;
  fill: number | null;
  hasReading: boolean;
  measuredAt: string | null;
};

export function summarizeLevel(station: PublicStation): LiveLevel {
  const tanks = station.tanks;
  const capacity = tanks.reduce((sum, tank) => sum + (tank.capacity_liters || 0), 0);
  const known = tanks.filter((tank) => tank.remainder_liters != null);
  const remainder = known.length
    ? known.reduce((sum, tank) => sum + (tank.remainder_liters ?? 0), 0)
    : null;
  const rawFill = remainder != null && capacity > 0 ? (remainder / capacity) * 100 : null;
  const fill = gaugePercent(rawFill);
  const measuredAt =
    tanks
      .map((tank) => tank.measured_at)
      .filter((stamp): stamp is string => !!stamp)
      .sort()
      .at(-1) ?? null;
  return {
    code: station.code,
    tanks,
    remainder,
    capacity,
    fill,
    hasReading: remainder != null,
    measuredAt,
  };
}

export function sensorLabel(level: LiveLevel): string {
  if (!level.hasReading) return "замера нет";
  const known = level.tanks.filter((tank) => tank.remainder_liters != null);
  const online = known.filter((tank) => tank.online === true).length;
  if (online === known.length) return "датчик работает";
  if (online === 0) return "нет связи";
  return "нет связи у части";
}

export function sensorBadge(level: LiveLevel): "ok" | "warn" | "danger" {
  if (!level.hasReading) return "warn";
  const known = level.tanks.filter((tank) => tank.remainder_liters != null);
  const online = known.filter((tank) => tank.online === true).length;
  if (online === known.length) return "ok";
  if (online === 0) return "danger";
  return "warn";
}

export function tankSensorLabel(tank: PublicTank): string {
  if (tank.remainder_liters == null) return "замера нет";
  return tank.online === true ? "датчик работает" : "нет связи";
}

export function tankSensorBadge(tank: PublicTank): "ok" | "warn" | "danger" {
  if (tank.remainder_liters == null) return "warn";
  return tank.online === true ? "ok" : "danger";
}

export function SensorStatusBadge({ level }: { level: LiveLevel }) {
  return <span className={`badge ${sensorBadge(level)}`}>{sensorLabel(level)}</span>;
}

type LevelsApi = {
  byCode: Map<string, LiveLevel>;
  stations: PublicStation[];
  updatedAt: Date | null;
  loading: boolean;
  error: string | null;
  historyLoading: boolean;
  dayById: Map<string, SensorDay>;
  period: ViewPeriod;
  setPeriod: (period: ViewPeriod) => void;
  range: TimeRange;
  reloadLevels: () => Promise<void>;
};

const LevelsContext = createContext<LevelsApi | null>(null);
export function LevelsProvider({ children }: { children: ReactNode }) {
  const { session } = useAuth();
  const catalog = useCatalog();
  const [stations, setStations] = useState<PublicStation[]>([]);
  const [updatedAt, setUpdatedAt] = useState<Date | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [historyLoading, setHistoryLoading] = useState(false);
  const [rawDay, setRawDay] = useState<Map<string, SensorDay>>(new Map());
  const [rawKey, setRawKey] = useState("");
  const [period, setPeriodState] = useState<ViewPeriod>(() => todayPeriod());
  const [now, setNow] = useState(() => new Date());
  const stationKey = session ? catalog.stations.map((row) => row.id).sort().join("|") : "";
  const selectedKey = periodKey(period);
  const range = useMemo(() => resolveRange(periodFromKey(selectedKey, now), now), [selectedKey, now]);

  const setPeriod = useCallback((next: ViewPeriod) => {
    const today = todayPeriod();
    if (next.preset === "today") {
      setPeriodState(today);
      return;
    }
    setPeriodState({
      preset: next.preset,
      day: next.day > today.day ? today.day : next.day,
    });
  }, []);

  const levelsInFlightRef = useRef(false);
  const aliveRef = useRef(true);
  useEffect(() => {
    aliveRef.current = true;
    return () => {
      aliveRef.current = false;
    };
  }, []);

  const reloadLevels = useCallback(async () => {
    if (levelsInFlightRef.current) return;
    levelsInFlightRef.current = true;
    try {
      const rows = await api.publicLevels();
      if (!aliveRef.current) return;
      setStations(rows);
      setUpdatedAt(new Date());
      setNow(new Date());
      setError(null);
    } catch {
      if (aliveRef.current) setError("Не удалось обновить уровни");
    } finally {
      levelsInFlightRef.current = false;
      if (aliveRef.current) setLoading(false);
    }
  }, []);

  useEffect(() => {
    void reloadLevels();
    const timer = window.setInterval(() => void reloadLevels(), POLL_MS);
    return () => window.clearInterval(timer);
  }, [reloadLevels]);

  useEffect(() => {
    const ids = stationKey ? stationKey.split("|") : [];
    const initialSpan = resolveRange(periodFromKey(selectedKey), new Date());
    let live = true;

    async function load(background: boolean) {
      const span = resolveRange(periodFromKey(selectedKey), new Date());
      if (!background) setHistoryLoading(ids.length > 0);
      if (ids.length === 0) {
        if (!live) return;
        setRawDay(new Map());
        setRawKey(selectedKey);
        setHistoryLoading(false);
        return;
      }
      try {
        const next = await loadNetworkSpan(span);
        if (!live) return;
        setNow(new Date());
        setRawDay(next);
        setRawKey(selectedKey);
      } catch {
        if (!live) return;
      } finally {
        if (live) setHistoryLoading(false);
      }
    }

    void load(false);
    if (!initialSpan.includesNow) {
      return () => {
        live = false;
      };
    }
    // Живой остаток дописывает текущий час отдельно. Ряд часов обновляем редко и не стираем линию.
    const timer = window.setInterval(() => void load(true), 120_000);
    return () => {
      live = false;
      window.clearInterval(timer);
    };
  }, [stationKey, selectedKey]);

  const byCode = useMemo(() => {
    const map = new Map<string, LiveLevel>();
    for (const row of stations) map.set(row.code, summarizeLevel(row));
    return map;
  }, [stations]);

  const dayById = useMemo(() => {
    const codeById = new Map(catalog.stations.map((row) => [row.id, row.code]));
    const next = new Map<string, SensorDay>();
    const history = rawKey === selectedKey ? rawDay : new Map<string, SensorDay>();
    for (const [id, day] of history) {
      const live = byCode.get(codeById.get(id) ?? "");
      next.set(id, withLiveRemainder(day, live?.remainder ?? null, now));
    }
    if (!session || !range.includesNow) return next;
    for (const station of catalog.stations) {
      if (next.has(station.id)) continue;
      const live = byCode.get(station.code);
      if (live?.remainder == null) continue;
      next.set(station.id, withLiveRemainder(emptySensorDay(range), live.remainder, now));
    }
    return next;
  }, [rawDay, rawKey, selectedKey, byCode, catalog.stations, session, now, range]);

  const value = useMemo(
    () => ({
      byCode,
      stations,
      updatedAt,
      loading,
      error,
      historyLoading,
      dayById,
      period,
      setPeriod,
      range,
      reloadLevels,
    }),
    [byCode, stations, updatedAt, loading, error, historyLoading, dayById, period, setPeriod, range, reloadLevels]
  );

  return <LevelsContext.Provider value={value}>{children}</LevelsContext.Provider>;
}

function useLevels(): LevelsApi {
  const ctx = useContext(LevelsContext);
  if (!ctx) throw new Error("usePublicLevels outside LevelsProvider");
  return ctx;
}

export function usePublicLevels() {
  const { byCode, stations, updatedAt, loading, error, reloadLevels } = useLevels();
  return { byCode, stations, updatedAt, loading, error, reloadLevels };
}

export function useViewPeriod() {
  const { period, setPeriod, range, historyLoading } = useLevels();
  return { period, setPeriod, range, historyLoading };
}

export function useSensorDay(stationIds: string[]) {
  const { dayById } = useLevels();
  const key = [...stationIds].sort().join("|");
  return useMemo(() => {
    const ids = key ? key.split("|") : [];
    const map = new Map<string, SensorDay>();
    for (const id of ids) {
      const day = dayById.get(id);
      if (day) map.set(id, day);
    }
    return map;
  }, [dayById, key]);
}
