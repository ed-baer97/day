import type { MapPoint } from "./types";

/** НПЗ на обзорной карте. Координаты — публичные точки заводов, не офисы. */
export type Refinery = {
  id: string;
  name: string;
  city: string;
  /** Область, на которую завод выделяет газ. */
  region: string;
  address: string;
  lat: number;
  lon: number;
};

/** Отгрузки завода. Пока учёта нет — нули, список рейсов пуст. */
export type RefineryGas = {
  allocatedLiters: number;
  shippedLiters: number;
  loads: readonly { truckId: string; liters: number }[];
};

const EMPTY_GAS: RefineryGas = {
  allocatedLiters: 0,
  shippedLiters: 0,
  loads: [],
};

export const REFINERIES: readonly Refinery[] = [
  {
    id: "npz-mangystau",
    // КазНПЗ. 15 микрорайон, 115 — офис. Площадка завода: промзона № 5, участок 64/28
    // (центр контура 43.660749/51.287610 … 43.658351/51.290248 из заявления по площадке).
    name: "КазНПЗ",
    city: "Актау",
    region: "Мангистауская область",
    address: "промышленная зона № 5, участок 64/28",
    lat: 43.659555,
    lon: 51.288848,
  },
  {
    id: "npz-atyrau",
    // Реестр и anpz.kz: ТОО «Атырауский нефтеперерабатывающий завод».
    name: "Атырауский нефтеперерабатывающий завод",
    city: "Атырау",
    region: "Мангистауская область",
    address: "ул. З. Кабдолова, 1",
    // Точка площадки (Global Energy Monitor / OSM way 332522697).
    lat: 47.073645,
    lon: 51.925674,
  },
];

export function refineryById(id: string): Refinery | null {
  return REFINERIES.find((row) => row.id === id) ?? null;
}

export function refineryGas(_id: string): RefineryGas {
  return EMPTY_GAS;
}

export function truckLoadLiters(gas: RefineryGas, truckId: string): number {
  return gas.loads.find((row) => row.truckId === truckId)?.liters ?? 0;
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
