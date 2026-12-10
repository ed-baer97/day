import { useEffect, useState } from "react";
import type { BatchRecord, CatalogTruck } from "./api/client";
import type { TimeRange } from "./period";
import type { MapPoint } from "./types";

/** НПЗ на обзорной карте. Координаты — публичные точки заводов, не офисы. */
export type Refinery = {
  id: string;
  code: string;
  factoryUuid: string;
  name: string;
  shortName: string;
  city: string;
  /** Область, на которую завод выделяет газ. */
  region: string;
  address: string;
  lat: number;
  lon: number;
  defaultDensity: number;
  loadingBays: number;
  grades: readonly string[];
  description: string;
};

export type RefineryQuota = {
  allocatedLiters: number;
  densityKgPerLiter: number;
  monthKey: string;
  updatedAt: string | null;
  note: string;
};

export type RefineryLoad = {
  truckId: string;
  plateNumber: string;
  liters: number;
  trips: number;
};

/** Отгрузки и квота завода. */
export type RefineryGas = {
  allocatedLiters: number;
  shippedLiters: number;
  shippedMassKg: number;
  remainingQuotaLiters: number | null;
  quotaOverrunLiters: number;
  quotaUsedPercent: number | null;
  inTransitLiters: number;
  inTransitCount: number;
  deliveredLiters: number;
  batchCount: number;
  lastShippedAt: string | null;
  loads: readonly RefineryLoad[];
};

const QUOTA_STORAGE_KEY = "lpg_refinery_quotas_v1";
const QUOTA_EVENT = "lpg-refinery-quotas-changed";

export const REFINERIES: readonly Refinery[] = [
  {
    id: "npz-mangystau",
    code: "NPZ-MNG",
    factoryUuid: "10000000-0000-4000-8000-000000000001",
    // КазНПЗ. 15 микрорайон, 115 — офис. Площадка завода: промзона № 5, участок 64/28
    // (центр контура 43.660749/51.287610 … 43.658351/51.290248 из заявления по площадке).
    name: "КазНПЗ",
    shortName: "КазНПЗ",
    city: "Актау",
    region: "Мангистауская область",
    address: "промышленная зона № 5, участок 64/28",
    lat: 43.659555,
    lon: 51.288848,
    defaultDensity: 0.54,
    loadingBays: 2,
    grades: ["ПБТ", "СПБТ", "ПТ", "БТ"],
    description: "Местная площадка отгрузки СУГ в Актау для оперативного закрытия потребности АГЗС области.",
  },
  {
    id: "npz-atyrau",
    code: "NPZ-ATY",
    factoryUuid: "10000000-0000-4000-8000-000000000002",
    // Реестр и anpz.kz: ТОО «Атырауский нефтеперерабатывающий завод».
    name: "Атырауский нефтеперерабатывающий завод",
    shortName: "АНПЗ",
    city: "Атырау",
    region: "Мангистауская область",
    address: "ул. З. Кабдолова, 1",
    // Точка площадки (Global Energy Monitor / OSM way 332522697).
    lat: 47.073645,
    lon: 51.925674,
    defaultDensity: 0.54,
    loadingBays: 4,
    grades: ["ПБТ", "СПБТ", "ПТ", "БТ"],
    description: "Магистральный завод-поставщик сжиженного газа на квоту Мангистауской области.",
  },
];

export function refineryById(id: string): Refinery | null {
  return REFINERIES.find((row) => row.id === id) ?? null;
}

export function monthKeyForDate(date: Date): string {
  const year = date.getFullYear();
  const month = String(date.getMonth() + 1).padStart(2, "0");
  return `${year}-${month}`;
}

export function currentMonthKey(now = new Date()): string {
  return monthKeyForDate(now);
}

export function monthLabel(monthKey: string): string {
  const [yearStr, monthStr] = monthKey.split("-");
  const year = Number(yearStr);
  const month = Number(monthStr);
  if (!Number.isFinite(year) || !Number.isFinite(month) || month < 1 || month > 12) {
    return monthKey;
  }
  return new Intl.DateTimeFormat("ru-RU", { month: "long", year: "numeric" })
    .format(new Date(year, month - 1, 1))
    .replace(" г.", "");
}

function defaultQuotaFor(refineryId: string, monthKey: string): RefineryQuota {
  const refinery = refineryById(refineryId);
  return {
    allocatedLiters: 0,
    densityKgPerLiter: refinery?.defaultDensity ?? 0.54,
    monthKey,
    updatedAt: null,
    note: "",
  };
}

function readQuotaStore(): Record<string, RefineryQuota> {
  if (typeof window === "undefined") return {};
  try {
    const raw = window.localStorage.getItem(QUOTA_STORAGE_KEY);
    if (!raw) return {};
    const parsed = JSON.parse(raw) as unknown;
    if (!parsed || typeof parsed !== "object") return {};
    return parsed as Record<string, RefineryQuota>;
  } catch {
    return {};
  }
}

function quotaStoreKey(refineryId: string, monthKey: string): string {
  return `${refineryId}:${monthKey}`;
}

export function readRefineryQuota(refineryId: string, monthKey = currentMonthKey()): RefineryQuota {
  const base = defaultQuotaFor(refineryId, monthKey);
  const store = readQuotaStore();
  const hit = store[quotaStoreKey(refineryId, monthKey)];
  if (!hit || typeof hit !== "object") return base;
  const allocated =
    typeof hit.allocatedLiters === "number" && Number.isFinite(hit.allocatedLiters) && hit.allocatedLiters >= 0
      ? hit.allocatedLiters
      : 0;
  const density =
    typeof hit.densityKgPerLiter === "number" &&
    Number.isFinite(hit.densityKgPerLiter) &&
    hit.densityKgPerLiter > 0 &&
    hit.densityKgPerLiter <= 2
      ? hit.densityKgPerLiter
      : base.densityKgPerLiter;
  return {
    allocatedLiters: allocated,
    densityKgPerLiter: density,
    monthKey,
    updatedAt: typeof hit.updatedAt === "string" ? hit.updatedAt : null,
    note: typeof hit.note === "string" ? hit.note : "",
  };
}

export function saveRefineryQuota(
  refineryId: string,
  patch: Partial<RefineryQuota>,
  monthKey = currentMonthKey()
): RefineryQuota {
  const current = readRefineryQuota(refineryId, monthKey);
  const nextAllocated =
    patch.allocatedLiters !== undefined && Number.isFinite(patch.allocatedLiters)
      ? Math.max(0, Math.round(patch.allocatedLiters))
      : current.allocatedLiters;
  const nextDensity =
    patch.densityKgPerLiter !== undefined &&
    Number.isFinite(patch.densityKgPerLiter) &&
    patch.densityKgPerLiter > 0 &&
    patch.densityKgPerLiter <= 2
      ? Number(patch.densityKgPerLiter)
      : current.densityKgPerLiter;
  const saved: RefineryQuota = {
    allocatedLiters: nextAllocated,
    densityKgPerLiter: nextDensity,
    monthKey,
    updatedAt: patch.updatedAt === undefined ? new Date().toISOString() : patch.updatedAt,
    note: patch.note !== undefined ? patch.note : current.note,
  };
  if (typeof window !== "undefined") {
    const store = readQuotaStore();
    store[quotaStoreKey(refineryId, monthKey)] = saved;
    try {
      window.localStorage.setItem(QUOTA_STORAGE_KEY, JSON.stringify(store));
      window.dispatchEvent(new Event(QUOTA_EVENT));
    } catch {
      /* игнорируем переполнение/запрет localStorage */
    }
  }
  return saved;
}

export function readAllRefineryQuotas(monthKey = currentMonthKey()): Record<string, RefineryQuota> {
  const out: Record<string, RefineryQuota> = {};
  for (const row of REFINERIES) {
    out[row.id] = readRefineryQuota(row.id, monthKey);
  }
  return out;
}

export function useRefineryQuotas(monthKey = currentMonthKey()): Record<string, RefineryQuota> {
  const [quotas, setQuotas] = useState<Record<string, RefineryQuota>>(() => readAllRefineryQuotas(monthKey));

  useEffect(() => {
    const sync = () => setQuotas(readAllRefineryQuotas(monthKey));
    sync();
    if (typeof window === "undefined") return;
    const onStorage = (event: StorageEvent) => {
      if (event.key === null || event.key === QUOTA_STORAGE_KEY) sync();
    };
    window.addEventListener(QUOTA_EVENT, sync);
    window.addEventListener("storage", onStorage);
    return () => {
      window.removeEventListener(QUOTA_EVENT, sync);
      window.removeEventListener("storage", onStorage);
    };
  }, [monthKey]);

  return quotas;
}

export function litersToTonnes(litersVal: number, density = 0.54): number {
  if (!Number.isFinite(litersVal) || !Number.isFinite(density) || density <= 0) return 0;
  return (litersVal * density) / 1000;
}

export function tonnesToLiters(tonnesVal: number, density = 0.54): number {
  if (!Number.isFinite(tonnesVal) || !Number.isFinite(density) || density <= 0) return 0;
  return (tonnesVal * 1000) / density;
}

export function formatTonnes(tonnesVal: number | null | undefined): string {
  if (tonnesVal == null || Number.isNaN(tonnesVal)) return "—";
  return `${tonnesVal.toLocaleString("ru-RU", { minimumFractionDigits: 1, maximumFractionDigits: 1 })} т`;
}

export function batchDateMs(batch: BatchRecord): number {
  const raw = batch.formed_at || batch.created_at;
  const ms = Date.parse(raw);
  return Number.isFinite(ms) ? ms : 0;
}

export function batchBelongsToRefinery(batch: BatchRecord, refinery: Refinery): boolean {
  if (batch.factory_id) {
    return batch.factory_id.toLowerCase() === refinery.factoryUuid.toLowerCase();
  }
  const hay = (batch.notes ?? "").toLowerCase();
  if (!hay) return false;
  if (refinery.id === "npz-mangystau") {
    return (
      hay.includes(refinery.code.toLowerCase()) ||
      hay.includes("казнпз") ||
      hay.includes(refinery.name.toLowerCase())
    );
  }
  if (refinery.id === "npz-atyrau") {
    return (
      hay.includes(refinery.code.toLowerCase()) ||
      hay.includes("анпз") ||
      hay.includes("атырауский нпз") ||
      hay.includes(refinery.name.toLowerCase())
    );
  }
  return (
    hay.includes(refinery.code.toLowerCase()) ||
    hay.includes(refinery.shortName.toLowerCase()) ||
    hay.includes(refinery.name.toLowerCase())
  );
}

export function batchMatchesTruck(batch: BatchRecord, truck: CatalogTruck): boolean {
  const plate = truck.plate_number.trim().toLowerCase();
  if (!plate) return false;
  return (batch.notes ?? "").toLowerCase().includes(plate);
}

export function computeRefineryGas(
  refinery: Refinery,
  batches: readonly BatchRecord[],
  trucks: readonly CatalogTruck[] = [],
  quota?: RefineryQuota
): RefineryGas {
  const activeQuota = quota ?? readRefineryQuota(refinery.id);
  const owned = batches.filter((row) => batchBelongsToRefinery(row, refinery));
  const defaultDensity = activeQuota.densityKgPerLiter || refinery.defaultDensity;

  let shippedLiters = 0;
  let shippedMassKg = 0;
  let inTransitLiters = 0;
  let inTransitCount = 0;
  let deliveredLiters = 0;
  let lastShippedMs = 0;
  let lastShippedAt: string | null = null;

  const loadMap = new Map<string, { truckId: string; plateNumber: string; liters: number; trips: number }>();

  for (const batch of owned) {
    const vol = Number.isFinite(batch.volume_liters) ? batch.volume_liters : 0;
    const density =
      batch.density_kg_per_liter != null && batch.density_kg_per_liter > 0
        ? batch.density_kg_per_liter
        : defaultDensity;
    const mass = batch.mass_kg != null && batch.mass_kg >= 0 ? batch.mass_kg : vol * density;

    shippedLiters += vol;
    shippedMassKg += mass;

    if (batch.status === "formed" || batch.status === "in_transit") {
      inTransitLiters += vol;
      inTransitCount += 1;
    }
    if (batch.status === "delivered" || batch.status === "closed") {
      deliveredLiters += vol;
    }

    const ms = batchDateMs(batch);
    if (ms >= lastShippedMs && ms > 0) {
      lastShippedMs = ms;
      lastShippedAt = batch.formed_at || batch.created_at;
    }

    for (const truck of trucks) {
      if (batchMatchesTruck(batch, truck)) {
        const cur = loadMap.get(truck.id) ?? {
          truckId: truck.id,
          plateNumber: truck.plate_number,
          liters: 0,
          trips: 0,
        };
        cur.liters += vol;
        cur.trips += 1;
        loadMap.set(truck.id, cur);
        break;
      }
    }
  }

  const allocatedLiters = activeQuota.allocatedLiters;
  const remainingQuotaLiters = allocatedLiters > 0 ? Math.max(0, allocatedLiters - shippedLiters) : null;
  const quotaOverrunLiters = allocatedLiters > 0 ? Math.max(0, shippedLiters - allocatedLiters) : 0;
  const quotaUsedPercent =
    allocatedLiters > 0 ? Math.round((shippedLiters / allocatedLiters) * 1000) / 10 : null;

  const loads = Array.from(loadMap.values()).sort((a, b) => b.liters - a.liters);

  return {
    allocatedLiters,
    shippedLiters,
    shippedMassKg,
    remainingQuotaLiters,
    quotaOverrunLiters,
    quotaUsedPercent,
    inTransitLiters,
    inTransitCount,
    deliveredLiters,
    batchCount: owned.length,
    lastShippedAt,
    loads,
  };
}

export function refineryGas(
  id: string,
  batches: readonly BatchRecord[] = [],
  trucks: readonly CatalogTruck[] = [],
  quota?: RefineryQuota
): RefineryGas {
  const refinery = refineryById(id);
  if (!refinery) {
    return {
      allocatedLiters: 0,
      shippedLiters: 0,
      shippedMassKg: 0,
      remainingQuotaLiters: null,
      quotaOverrunLiters: 0,
      quotaUsedPercent: null,
      inTransitLiters: 0,
      inTransitCount: 0,
      deliveredLiters: 0,
      batchCount: 0,
      lastShippedAt: null,
      loads: [],
    };
  }
  return computeRefineryGas(refinery, batches, trucks, quota);
}

export function truckLoadLiters(gas: RefineryGas, truckId: string): number {
  return gas.loads.find((row) => row.truckId === truckId)?.liters ?? 0;
}

export function refineryPeriodChart(
  batches: readonly BatchRecord[],
  range: TimeRange,
  defaultDensity = 0.54
): {
  labels: string[];
  values: number[];
  totalLiters: number;
  totalMassKg: number;
  count: number;
} {
  const values = range.buckets.map(() => 0);
  let totalLiters = 0;
  let totalMassKg = 0;
  let count = 0;

  for (const batch of batches) {
    const ms = batchDateMs(batch);
    const idx = range.indexAt(ms);
    if (idx < 0) continue;
    const vol = Number.isFinite(batch.volume_liters) ? batch.volume_liters : 0;
    const density =
      batch.density_kg_per_liter != null && batch.density_kg_per_liter > 0
        ? batch.density_kg_per_liter
        : defaultDensity;
    const mass = batch.mass_kg != null && batch.mass_kg >= 0 ? batch.mass_kg : vol * density;
    values[idx] += vol;
    totalLiters += vol;
    totalMassKg += mass;
    count += 1;
  }

  return {
    labels: range.labels,
    values,
    totalLiters,
    totalMassKg,
    count,
  };
}

export function nextBatchTrailCode(
  refinery: Refinery,
  existingBatches: readonly BatchRecord[],
  now = new Date()
): string {
  const year = now.getFullYear();
  const prefix = `${refinery.code}-${year}-`;
  const used = new Set(existingBatches.map((row) => row.trail_code.trim().toLowerCase()));
  let seq = existingBatches.filter((row) => batchBelongsToRefinery(row, refinery)).length + 1;
  while (seq < 99999) {
    const candidate = `${prefix}${String(seq).padStart(3, "0")}`;
    if (!used.has(candidate.toLowerCase())) return candidate;
    seq += 1;
  }
  return `${prefix}${Date.now().toString().slice(-4)}`;
}

export function refineryMapPoints(): MapPoint[] {
  return REFINERIES.map((row) => ({
    id: row.id,
    kind: "factory" as const,
    name: row.name,
    lat: row.lat,
    lon: row.lon,
    status: "active",
    meta: { city: row.city, address: row.address },
  }));
}
