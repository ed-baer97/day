import type {
  BatchTrail,
  DiscrepancyEvent,
  StationDetail,
} from "../types";
import { expireSession, readSession, type AdminSession } from "../session";

const API_BASE = import.meta.env?.VITE_API_BASE ?? "/api/v1";

function seg(value: string): string {
  return encodeURIComponent(value);
}

export interface ShellyLink {
  host: string;
  online: boolean;
  mac: string | null;
  model: string | null;
  firmware: string | null;
  rssi: number | null;
  sensor_ready: boolean;
  volts: number | null;
  applied: boolean;
  last_polled_at: string | null;
  last_error: string | null;
}

export interface LevelBucketPoint {
  start: string;
  liters: number;
}

export interface TankLevelSeries {
  tank_id: string;
  opening_liters: number;
  closing_liters: number;
  buckets: LevelBucketPoint[];
}

export interface StationLevelSeries {
  station_id: string;
  inflow_liters: number;
  tanks: TankLevelSeries[];
}

export interface PublicTank {
  code: string;
  capacity_liters: number;
  remainder_liters: number | null;
  fill_percent: number | null;
  measured_at: string | null;
  online?: boolean;
}

export interface PublicStation {
  code: string;
  name: string;
  address?: string | null;
  lat?: number;
  lon?: number;
  tanks: PublicTank[];
}

export interface TankDevice {
  id: string;
  station_id: string;
  code: string;
  capacity_liters: number;
  ingest_token: string | null;
  level_path: string;
  ingest_url?: string | null;
  shelly: ShellyLink | null;
}

export interface LevelReading {
  id: string;
  tank_id: string;
  volts: number | null;
  remainder_liters: number;
  fill_percent: number | null;
  recorded_at: string;
  delta_liters?: number | null;
}

export interface DispenseReading {
  id: string;
  station_id: string;
  tank_id?: string | null;
  dispenser_id: string;
  pump_address?: number | null;
  mode?: string | null;
  volume_liters: number;
  price_kzt_per_liter?: number | null;
  started_at: string;
  finished_at?: string | null;
  external_txn_id?: string | null;
}

export interface TankIngestState {
  station_id: string;
  tank_id: string;
  opening_liters: number | null;
  receipts_liters: number;
  dispense_liters: number;
  pending_dispense_liters: number;
  calculated_remainder_liters: number | null;
  actual_remainder_liters: number | null;
  delta_liters: number | null;
  balance_status: string;
  calibrated: boolean;
  last_volts: number | null;
  last_measured_at: string | null;
  cal_low_volts?: number | null;
  cal_low_percent?: number | null;
  cal_high_volts?: number | null;
  cal_high_percent?: number | null;
}

export interface IngestAck {
  accepted: boolean;
  message: string;
  entity_id?: string | null;
  duplicate: boolean;
  actual_remainder_liters?: number | null;
  calculated_remainder_liters?: number | null;
  delta_liters?: number | null;
  balance_status?: string | null;
}

export interface BatchRecord {
  id: string;
  trail_code: string;
  supplier_id?: string | null;
  factory_id?: string | null;
  product_grade?: string | null;
  density_kg_per_liter?: number | null;
  volume_liters: number;
  mass_kg?: number | null;
  status: string;
  formed_at?: string | null;
  notes?: string | null;
  created_at: string;
}

export interface BalanceSnapshot {
  id: string;
  station_id: string;
  tank_id: string;
  period_start: string;
  period_end: string;
  previous_remainder_liters: number;
  receipts_liters: number;
  dispense_liters: number;
  calculated_remainder_liters: number;
  actual_remainder_liters: number | null;
  delta_liters: number | null;
  status: string;
  created_at: string;
}

export type ColumnsMode = "none" | "virtual" | "edge";

export interface CatalogStation {
  id: string;
  code: string;
  name: string;
  address?: string | null;
  lat: number;
  lon: number;
  is_active: boolean;
  columns_mode?: ColumnsMode;
  columns_count?: number;
}

export interface AdminTankOverview {
  id: string;
  code: string;
  capacity_liters: number;
  ingest_token: string;
  actual_remainder_liters: number | null;
  calculated_remainder_liters: number | null;
  fill_percent: number | null;
  opening_liters: number | null;
  receipts_liters: number;
  dispense_liters: number;
  delta_liters: number | null;
  balance_status: string;
  calibrated: boolean;
  cal_low_volts: number | null;
  cal_low_percent: number | null;
  cal_high_volts: number | null;
  cal_high_percent: number | null;
  last_volts: number | null;
  last_measured_at: string | null;
  online: boolean;
  shelly: ShellyLink | null;
}

export interface AdminStationOverview extends CatalogStation {
  tanks: AdminTankOverview[];
}

export interface StationUser {
  id: string;
  station_id: string;
  username: string;
  kind?: string;
}

export interface OwnerAccount {
  id: string;
  username: string;
  kind?: string;
  station_ids: string[];
}

export interface CashierAccount {
  id: string;
  station_id: string;
  username: string;
  kind?: string;
}

export interface ShiftTankSnapshot {
  tank_id: string;
  code: string;
  capacity_liters: number;
  remainder_liters?: number | null;
  fill_percent?: number | null;
  measured_at?: string | null;
}

export interface ShiftColumnSummary {
  pump_address: number;
  code: string;
  name: string;
  volume_liters: number;
  ops_count: number;
  amount_kzt?: number | null;
  last_liters?: number | null;
  last_at?: string | null;
}

export interface ShiftRecord {
  id: string;
  station_id: string;
  station_name?: string | null;
  station_code?: string | null;
  status: "open" | "closed" | string;
  opened_by: string;
  closed_by?: string | null;
  opened_at: string;
  closed_at?: string | null;
  opening_tank_liters?: number | null;
  closing_tank_liters?: number | null;
  opening_tanks: ShiftTankSnapshot[];
  closing_tanks: ShiftTankSnapshot[];
  receipts_liters: number;
  dispensed_liters: number;
  dispense_count: number;
  total_amount_kzt?: number | null;
  columns: ShiftColumnSummary[];
  tank_delta_liters?: number | null;
  discrepancy_liters?: number | null;
  note?: string | null;
}

export interface ShiftDetail extends ShiftRecord {
  dispenses: DispenseReading[];
}

export interface EdgeReleaseManifest {
  version: string;
  artifact_url: string;
  sha256: string;
  channel: string;
  min_version?: string | null;
  notes?: string;
  signature?: string | null;
}

export interface EdgeNodeStatus {
  station_code: string;
  station_id?: string | null;
  current_version: string;
  target_version: string;
  channel: string;
  up_to_date: boolean;
  outbox_pending: number;
  active_pumps: number;
  update_status: string;
  last_error?: string | null;
  last_seen_at: string;
}

export interface EdgeFleetSummary {
  total_nodes: number;
  up_to_date_nodes: number;
  outdated_nodes: number;
  releases: Record<string, EdgeReleaseManifest>;
  canary_stations: string[];
  ring1_stations: string[];
  nodes: EdgeNodeStatus[];
}

export interface CatalogTruck {
  id: string;
  plate_number: string;
  capacity_liters: number;
  carrier_name?: string | null;
  status: string;
  lat?: number | null;
  lon?: number | null;
}

export type StationDraft = {
  code: string;
  name: string;
  address?: string | null;
  lat: number;
  lon: number;
  is_active: boolean;
  columns_mode?: ColumnsMode;
  columns_count?: number;
};

export type TruckDraft = {
  plate_number: string;
  capacity_liters: number;
  carrier_name?: string | null;
  status: string;
  lat?: number | null;
  lon?: number | null;
};

function authHeader(extraHeaders?: Record<string, string>): Record<string, string> {
  const token = readSession()?.token;
  const base: Record<string, string> = token ? { Authorization: `Bearer ${token}` } : {};
  return extraHeaders ? { ...base, ...extraHeaders } : base;
}

async function readError(
  res: Response,
  path: string,
  hasDeviceToken = false,
  usedToken?: string
): Promise<Error> {
  if (res.status === 401) {
    if (path === "/auth/login") {
      return new Error("Неверный логин или пароль");
    }
    if (!hasDeviceToken && path !== "/auth/logout") {
      if (!usedToken || readSession()?.token === usedToken) {
        expireSession();
      }
      return new Error("Сессия закончилась");
    }
  }
  const text = await res.text();
  if (res.status === 401) return new Error(text || "Неверный токен устройства");
  const trimmed = text.trimStart();
  if (trimmed.startsWith("<")) {
    return new Error(`Сервер временно недоступен (HTTP ${res.status})`);
  }
  return new Error(text || res.statusText);
}

async function getJson<T>(path: string, extraHeaders?: Record<string, string>): Promise<T> {
  const usedToken = readSession()?.token;
  const res = await fetch(`${API_BASE}${path}`, { headers: authHeader(extraHeaders) });
  if (!res.ok) throw await readError(res, path, Boolean(extraHeaders?.["X-Device-Token"]), usedToken);
  return res.json() as Promise<T>;
}

async function sendJson<T>(
  method: string,
  path: string,
  body?: unknown,
  extraHeaders?: Record<string, string>
): Promise<T> {
  const usedToken = readSession()?.token;
  const headers: Record<string, string> = { ...authHeader(extraHeaders) };
  if (body !== undefined) headers["Content-Type"] = "application/json";
  const res = await fetch(`${API_BASE}${path}`, {
    method,
    headers,
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (!res.ok) throw await readError(res, path, Boolean(extraHeaders?.["X-Device-Token"]), usedToken);
  if (res.status === 204) return undefined as T;
  return res.json() as Promise<T>;
}

/** Потолок GET /batches. Совпадает с le=500 на сервере. */
export const BATCH_LIST_LIMIT = 500;

export const api = {
  login: async (username: string, password: string): Promise<AdminSession> => {
    let res: Response;
    try {
      res = await fetch(`${API_BASE}/auth/login`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ username, password }),
      });
    } catch {
      throw new Error("Сервер не ответил");
    }
    if (res.status === 429) {
      throw new Error("Слишком много неудачных попыток входа. Подождите минуту.");
    }
    if (res.status === 401) throw new Error("Неверный логин или пароль");
    if (!res.ok) throw new Error("Сервер не ответил");
    return res.json() as Promise<AdminSession>;
  },
  logout: async (): Promise<void> => {
    try {
      await sendJson("POST", "/auth/logout");
    } catch {
      /* игнорируем при недоступности сервера */
    }
  },
  stations: () => getJson<CatalogStation[]>("/stations"),
  stationsOverview: () => getJson<AdminStationOverview[]>("/stations/overview"),
  stationUsers: (stationId: string) => getJson<StationUser[]>(`/stations/${seg(stationId)}/users`),
  createStationUser: (stationId: string, body: { username: string; password: string }) =>
    sendJson<StationUser & { password: string; password_applied?: boolean }>(
      "POST",
      `/stations/${seg(stationId)}/users`,
      body
    ),
  detachStationUser: (stationId: string, username: string) =>
    sendJson<void>("DELETE", `/stations/${seg(stationId)}/users/${seg(username)}`),
  owners: () => getJson<OwnerAccount[]>("/owners"),
  createOwner: (body: { username: string; password: string; station_ids: string[] }) =>
    sendJson<OwnerAccount & { password: string }>("POST", "/owners", body),
  updateOwner: (username: string, body: { station_ids?: string[]; password?: string }) =>
    sendJson<OwnerAccount>("PATCH", `/owners/${seg(username)}`, body),
  deleteOwner: (username: string) =>
    sendJson<void>("DELETE", `/owners/${seg(username)}`),
  cashiers: () => getJson<CashierAccount[]>("/cashiers"),
  stationCashiers: (stationId: string) =>
    getJson<CashierAccount[]>(`/stations/${seg(stationId)}/cashiers`),
  createStationCashier: (stationId: string, body: { username: string; password: string }) =>
    sendJson<CashierAccount & { password: string }>(
      "POST",
      `/stations/${seg(stationId)}/cashiers`,
      body
    ),
  updateStationCashier: (
    stationId: string,
    username: string,
    body: { password?: string; station_id?: string }
  ) =>
    sendJson<CashierAccount>(
      "PATCH",
      `/stations/${seg(stationId)}/cashiers/${seg(username)}`,
      body
    ),
  deleteStationCashier: (stationId: string, username: string) =>
    sendJson<void>(
      "DELETE",
      `/stations/${seg(stationId)}/cashiers/${seg(username)}`
    ),
  createStation: (body: StationDraft) => sendJson<CatalogStation>("POST", "/stations", body),
  updateStation: (id: string, body: Partial<StationDraft>) =>
    sendJson<CatalogStation>("PATCH", `/stations/${seg(id)}`, body),
  deleteStation: (id: string) => sendJson<void>("DELETE", `/stations/${seg(id)}`),
  trucks: () => getJson<CatalogTruck[]>("/trucks"),
  createTruck: (body: TruckDraft) => sendJson<CatalogTruck>("POST", "/trucks", body),
  updateTruck: (id: string, body: Partial<TruckDraft>) =>
    sendJson<CatalogTruck>("PATCH", `/trucks/${seg(id)}`, body),
  deleteTruck: (id: string) => sendJson<void>("DELETE", `/trucks/${seg(id)}`),
  tankDevices: (stationId: string) => getJson<TankDevice[]>(`/stations/${seg(stationId)}/devices`),
  createTankDevice: (stationId: string, body: { code: string; capacity_liters: number }) =>
    sendJson<TankDevice>("POST", `/stations/${seg(stationId)}/devices`, body),
  updateTankDevice: (
    stationId: string,
    tankId: string,
    body: { code: string; capacity_liters: number }
  ) => sendJson<TankDevice>("PATCH", `/stations/${seg(stationId)}/devices/${seg(tankId)}`, body),
  deleteTankDevice: (stationId: string, tankId: string) =>
    sendJson<void>("DELETE", `/stations/${seg(stationId)}/devices/${seg(tankId)}`),
  rotateTankToken: (stationId: string, tankId: string) =>
    sendJson<TankDevice>("POST", `/stations/${seg(stationId)}/devices/${seg(tankId)}/rotate-token`),
  connectShelly: (stationId: string, tankId: string, host: string) =>
    sendJson<TankDevice>("PUT", `/stations/${seg(stationId)}/devices/${seg(tankId)}/shelly`, { host }),
  disconnectShelly: (stationId: string, tankId: string) =>
    sendJson<TankDevice>("DELETE", `/stations/${seg(stationId)}/devices/${seg(tankId)}/shelly`),
  levelSeries: (args: { since: string; until: string; bucket: "hour" | "day"; offsetMinutes: number }) => {
    const params = new URLSearchParams();
    params.set("since", args.since);
    params.set("until", args.until);
    params.set("bucket", args.bucket);
    params.set("offset_minutes", String(args.offsetMinutes));
    return getJson<StationLevelSeries[]>(`/stations/level-series?${params.toString()}`);
  },
  tankLevels: (stationId: string, tankId: string, since?: string, limit = 2000) => {
    const cap = Math.max(1, Math.min(limit, 5000));
    const query = since
      ? `?since=${encodeURIComponent(since)}&changes_only=true&limit=${cap}`
      : `?changes_only=true&limit=${Math.min(cap, 200)}`;
    return getJson<LevelReading[]>(`/stations/${seg(stationId)}/devices/${seg(tankId)}/levels${query}`);
  },
  stationTankState: (stationId: string, tankId: string) =>
    getJson<TankIngestState>(`/stations/${seg(stationId)}/devices/${seg(tankId)}/state`),
  stationDispenses: (stationId: string, since?: string, limit = 500, until?: string) => {
    const cap = Math.max(1, Math.min(limit, 5000));
    const params = new URLSearchParams();
    params.set("limit", String(cap));
    if (since) params.set("since", since);
    if (until) params.set("until", until);
    return getJson<DispenseReading[]>(`/stations/${seg(stationId)}/dispenses?${params.toString()}`);
  },
  stationShifts: (stationId: string, limit = 50) => {
    const cap = Math.max(1, Math.min(limit, 200));
    return getJson<ShiftRecord[]>(`/stations/${seg(stationId)}/shifts?limit=${cap}`);
  },
  currentShift: (stationId: string) =>
    getJson<ShiftDetail | null>(`/stations/${seg(stationId)}/shifts/current`),
  shiftReport: (stationId: string, shiftId: string) =>
    getJson<ShiftDetail>(`/stations/${seg(stationId)}/shifts/${seg(shiftId)}`),
  openShift: (stationId: string, note?: string | null) =>
    sendJson<ShiftDetail>("POST", `/stations/${seg(stationId)}/shifts/open`, note ? { note } : {}),
  closeShift: (stationId: string, shiftId: string, note?: string | null) =>
    sendJson<ShiftDetail>(
      "POST",
      `/stations/${seg(stationId)}/shifts/${seg(shiftId)}/close`,
      note ? { note } : {}
    ),
  calibrateTank: (
    body: {
      station_id?: string;
      tank_id?: string;
      capacity_liters?: number;
      low_volts: number;
      low_percent: number;
      high_volts: number;
      high_percent: number;
    },
    deviceToken?: string
  ) =>
    sendJson<TankIngestState>(
      "PUT",
      "/ingest/calibration",
      body,
      deviceToken ? { "X-Device-Token": deviceToken } : undefined
    ),
  ingestLevel: (
    body: {
      station_id?: string;
      tank_id?: string;
      actual_remainder_liters?: number;
      volts?: number;
      level_source?: string;
      recorded_at: string;
      source_event_id?: string;
    },
    deviceToken?: string
  ) =>
    sendJson<IngestAck>(
      "POST",
      "/ingest/level",
      body,
      deviceToken ? { "X-Device-Token": deviceToken } : undefined
    ),
  ingestReceipt: (
    body: {
      station_id: string;
      tank_id: string;
      volume_liters: number;
      recorded_at: string;
      source_event_id?: string;
    },
    deviceToken?: string
  ) =>
    sendJson<IngestAck>(
      "POST",
      "/ingest/receipt",
      body,
      deviceToken ? { "X-Device-Token": deviceToken } : undefined
    ),
  tankIngestState: (tankId: string, deviceToken?: string) =>
    getJson<TankIngestState>(
      `/ingest/tanks/${seg(tankId)}`,
      deviceToken ? { "X-Device-Token": deviceToken } : undefined
    ),
  batches: () => getJson<BatchRecord[]>(`/batches?limit=${BATCH_LIST_LIMIT}`),
  createBatch: (body: {
    trail_code: string;
    supplier_id?: string;
    factory_id?: string;
    product_grade?: string;
    density_kg_per_liter?: number;
    volume_liters: number;
    mass_kg?: number;
    notes?: string;
  }) => sendJson<BatchRecord>("POST", "/batches", body),
  updateBatchStatus: (batchId: string, body: { status: string; note?: string }) =>
    sendJson<BatchRecord>("PATCH", `/batches/${seg(batchId)}/status`, body),
  addBatchEvent: (
    batchId: string,
    body: {
      node_type: string;
      title: string;
      description?: string;
      ref_entity_type?: string;
      ref_entity_id?: string;
      volume_liters?: number;
      status?: string;
    }
  ) => sendJson<BatchTrail>("POST", `/batches/${seg(batchId)}/events`, body),
  edgeFleet: () => getJson<EdgeFleetSummary>("/ingest/edge/fleet"),
  publishEdgeRelease: (
    body: EdgeReleaseManifest,
    rings?: { canary_stations?: string[]; ring1_stations?: string[] }
  ) => {
    const params = new URLSearchParams();
    if (rings?.canary_stations !== undefined) {
      if (rings.canary_stations.length === 0) {
        params.append("canary_stations", "");
      } else {
        for (const code of rings.canary_stations) {
          params.append("canary_stations", code);
        }
      }
    }
    if (rings?.ring1_stations !== undefined) {
      if (rings.ring1_stations.length === 0) {
        params.append("ring1_stations", "");
      } else {
        for (const code of rings.ring1_stations) {
          params.append("ring1_stations", code);
        }
      }
    }
    const q = params.toString();
    return sendJson<EdgeReleaseManifest>(
      "PUT",
      `/ingest/edge/release${q ? `?${q}` : ""}`,
      body
    );
  },
  station: (id: string) => getJson<StationDetail>(`/stations/${seg(id)}`),
  trailByCode: (code: string) =>
    getJson<BatchTrail>(`/batches/by-code/${seg(code)}/trail`),
  events: (stationId?: string, unresolvedOnly = true) => {
    const params = new URLSearchParams();
    if (stationId) params.set("station_id", stationId);
    if (unresolvedOnly) params.set("unresolved_only", "true");
    const q = params.toString();
    return getJson<DiscrepancyEvent[]>(`/events${q ? `?${q}` : ""}`);
  },
  resolveEvent: (eventId: string, note?: string) =>
    sendJson<DiscrepancyEvent>("POST", `/events/${seg(eventId)}/resolve`, { note: note ?? null }),
  reconcileBalance: (body: {
    station_id: string;
    tank_id: string;
    period_start: string;
    period_end: string;
    previous_remainder_liters: number;
    receipts_liters: number;
    dispense_liters: number;
    actual_remainder_liters: number | null;
  }) => sendJson<BalanceSnapshot>("POST", "/balance/reconcile", body),
  stationSnapshots: (stationId: string) =>
    getJson<BalanceSnapshot[]>(`/balance/stations/${seg(stationId)}/snapshots`),
  publicLevels: () => getJson<PublicStation[]>("/public/levels"),
  me: () => getJson<{ username: string; role: string; station_id: string | null; station_ids?: string[] }>("/auth/me"),
};
