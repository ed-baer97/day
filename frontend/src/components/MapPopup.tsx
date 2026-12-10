import { useState } from "react";
import type { BatchRecord, CatalogStation, CatalogTruck } from "../api/client";
import { dateTime, liters, percentLabel, phaseLabel, stationRegion } from "../format";
import {
  computeRefineryGas,
  truckLoadLiters,
  useRefineryQuotas,
  type Refinery,
} from "../refineries";
import {
  gaugePercent,
  isLowFill,
  SensorStatusBadge,
  tankSensorBadge,
  tankSensorLabel,
  usePublicLevels,
} from "../liveLevels";
import { freeVolumeLiters, SAFE_FILL_PERCENT, safeRefillLiters } from "../policy";

export default function MapPopup({
  truck,
  station,
  factory,
  trucks = [],
  batches = [],
  onClose,
  onOpenStation,
  onOpenRefinery,
  onOpenAdminStation,
  onOpenAdminTruck,
}: {
  truck?: CatalogTruck | null;
  station?: CatalogStation | null;
  factory?: Refinery | null;
  trucks?: CatalogTruck[];
  batches?: BatchRecord[];
  onClose: () => void;
  onOpenStation?: (id: string) => void;
  onOpenRefinery?: (id: string) => void;
  onOpenAdminStation?: (id: string) => void;
  onOpenAdminTruck?: (id: string) => void;
}) {
  const { byCode } = usePublicLevels();
  if (!truck && !station && !factory) return null;
  const live = station ? byCode.get(station.code) : undefined;
  const hasTanks = !!live && live.tanks.length > 0;
  const fill = hasTanks && live?.fill != null ? live.fill : null;
  const freeLiters = hasTanks && live ? freeVolumeLiters(live.capacity, live.remainder) : null;
  const safeRefill = hasTanks && live ? safeRefillLiters(live.capacity, live.remainder) : null;

  return (
    <aside className="map-popup" role="dialog" aria-label="Подробная карточка объекта">
      <button type="button" className="map-popup-close" onClick={onClose} aria-label="Закрыть">
        ×
      </button>

      {truck ? (
        <>
          <div style={{ display: "flex", gap: 6, alignItems: "center", marginBottom: 6 }}>
            <span className="kicker" style={{ margin: 0 }}>
              Газовоз
            </span>
            <span className="badge ok">{phaseLabel(truck.status)}</span>
          </div>
          <h2>{truck.plate_number}</h2>
          <dl className="kv" style={{ marginTop: 10 }}>
            <dt>Статус рейса</dt>
            <dd>{phaseLabel(truck.status)}</dd>
            <dt>Объём цистерны</dt>
            <dd>{liters(truck.capacity_liters)}</dd>
            <dt>Перевозчик</dt>
            <dd>{truck.carrier_name || "не указан"}</dd>
            <dt>Координаты GPS</dt>
            <dd>
              {truck.lat != null && truck.lon != null
                ? `${truck.lat.toFixed(4)}, ${truck.lon.toFixed(4)}`
                : "не передаёт"}
            </dd>
          </dl>
          {onOpenAdminTruck ? (
            <div style={{ display: "flex", gap: 8, marginTop: 14 }}>
              <button
                type="button"
                className="btn secondary small"
                style={{ width: "100%" }}
                onClick={() => onOpenAdminTruck(truck.id)}
              >
                Карточка газовоза в админке →
              </button>
            </div>
          ) : null}
        </>
      ) : null}

      {factory ? (
        <FactoryCard
          key={factory.id}
          factory={factory}
          trucks={trucks}
          batches={batches}
          onOpenRefinery={onOpenRefinery}
        />
      ) : null}

      {station ? (
        <>
          <div style={{ display: "flex", gap: 6, alignItems: "center", flexWrap: "wrap", marginBottom: 6 }}>
            <span className="badge">{stationRegion(station)}</span>
            <span className="badge">{station.code}</span>
            {hasTanks && live ? (
              <SensorStatusBadge level={live} />
            ) : (
              <span className="badge warn">датчик не подключён</span>
            )}
          </div>
          <h2>{station.name}</h2>
          <p className="dash-muted" style={{ margin: "0 0 10px" }}>
            {station.address || "Адрес не указан"} · {station.lat.toFixed(4)}, {station.lon.toFixed(4)}
          </p>

          {hasTanks && live ? (
            <>
              <div className="bal-triad" style={{ marginBottom: 10 }}>
                <div className="bal-cell">
                  <span>Остаток</span>
                  <strong className={isLowFill(fill) ? "text-danger" : ""}>
                    {live.remainder == null ? "—" : liters(live.remainder)}
                  </strong>
                  <em>{fill == null ? "нет замера" : `${percentLabel(fill)} заполнено`}</em>
                </div>
                <div className="bal-cell">
                  <span>Ёмкость</span>
                  <strong>{liters(live.capacity)}</strong>
                  <em>резервуаров: {live.tanks.length}</em>
                </div>
                <div className="bal-cell">
                  <span>Свободно</span>
                  <strong>{freeLiters == null ? "—" : liters(freeLiters)}</strong>
                  <em>
                    {safeRefill != null
                      ? `до ${SAFE_FILL_PERCENT}%: ${liters(safeRefill)}`
                      : "под слив"}
                  </em>
                </div>
              </div>

              <div className="fill-bar" style={{ marginBottom: 8 }}>
                <i
                  style={{
                    width: `${fill ?? 0}%`,
                    background: isLowFill(fill) ? "var(--coral)" : "var(--sea)",
                  }}
                />
              </div>

              {live.measuredAt ? (
                <p className="dash-muted" style={{ margin: "0 0 10px" }}>
                  Последний замер: <strong>{dateTime(live.measuredAt)}</strong>
                </p>
              ) : null}

              <div className="popup-tank-list">
                {live.tanks.map((tank) => (
                  <div key={tank.code} className="popup-tank-row">
                    <div>
                      <strong>Резервуар {tank.code}</strong>
                      <span className="dash-muted">
                        {" · "}
                        {tank.remainder_liters == null
                          ? "замера нет"
                          : `${liters(tank.remainder_liters)} из ${liters(tank.capacity_liters)}`}
                      </span>
                    </div>
                    <div style={{ display: "flex", gap: 6, alignItems: "center" }}>
                      <span className={`badge ${tankSensorBadge(tank)}`}>
                        {tankSensorLabel(tank)}
                      </span>
                      <strong className={isLowFill(gaugePercent(tank.fill_percent)) ? "text-danger" : ""}>
                        {percentLabel(gaugePercent(tank.fill_percent))}
                      </strong>
                    </div>
                  </div>
                ))}
              </div>
            </>
          ) : (
            <p className="empty" style={{ margin: "8px 0" }}>
              К этой АГЗС ещё не подключены резервуары и датчики уровня.
            </p>
          )}

          <div style={{ display: "flex", gap: 8, marginTop: 12, flexWrap: "wrap" }}>
            {onOpenStation ? (
              <button
                type="button"
                className="btn small"
                style={{ flex: 1 }}
                onClick={() => onOpenStation(station.id)}
              >
                Открыть сводку АГЗС →
              </button>
            ) : null}
            {onOpenAdminStation ? (
              <button
                type="button"
                className="btn secondary small"
                onClick={() => onOpenAdminStation(station.id)}
              >
                В админке ⚙
              </button>
            ) : null}
          </div>
        </>
      ) : null}
    </aside>
  );
}

function FactoryCard({
  factory,
  trucks,
  batches,
  onOpenRefinery,
}: {
  factory: Refinery;
  trucks: CatalogTruck[];
  batches: BatchRecord[];
  onOpenRefinery?: (id: string) => void;
}) {
  const quotas = useRefineryQuotas();
  const gas = computeRefineryGas(factory, batches, trucks, quotas[factory.id]);
  const [truckId, setTruckId] = useState("");
  const chosen = trucks.find((row) => row.id === truckId) ?? null;
  const loaded = chosen ? truckLoadLiters(gas, chosen.id) : 0;

  return (
    <>
      <div style={{ display: "flex", gap: 6, alignItems: "center", marginBottom: 6, flexWrap: "wrap" }}>
        <span className="kicker" style={{ margin: 0 }}>
          НПЗ
        </span>
        <span className="badge">{factory.code}</span>
        <span className="badge">{factory.region}</span>
      </div>
      <h2>{factory.name}</h2>
      <p className="dash-muted" style={{ margin: "0 0 10px" }}>
        {factory.city}, {factory.address}
      </p>
      <div className="bal-triad" style={{ marginBottom: 12 }}>
        <div className="bal-cell">
          <span>Выделено области</span>
          <strong>{liters(gas.allocatedLiters)}</strong>
          <em>
            {gas.quotaUsedPercent != null ? `выбрано ${gas.quotaUsedPercent}%` : factory.region}
          </em>
        </div>
        <div className="bal-cell">
          <span>Отгружено</span>
          <strong>{liters(gas.shippedLiters)}</strong>
          <em>партий: {gas.batchCount}</em>
        </div>
        <div className="bal-cell">
          <span>В газовоз</span>
          <strong>{chosen ? liters(loaded) : liters(0)}</strong>
          <em>{chosen ? chosen.plate_number : "не выбран"}</em>
        </div>
      </div>
      <label className="dash-muted" style={{ display: "block", marginBottom: 6, fontSize: 12 }}>
        Газовоз
        <select
          value={truckId}
          onChange={(event) => setTruckId(event.target.value)}
          aria-label="Газовоз для отгрузки"
          style={{ display: "block", width: "100%", marginTop: 6 }}
        >
          <option value="">Выберите газовоз</option>
          {trucks.map((row) => (
            <option key={row.id} value={row.id}>
              {row.plate_number}
              {row.carrier_name ? ` · ${row.carrier_name}` : ""}
            </option>
          ))}
        </select>
      </label>
      {trucks.length === 0 ? <p className="dash-muted" style={{ margin: "8px 0 0" }}>Газовозы не заведены.</p> : null}
      {onOpenRefinery ? (
        <div style={{ display: "flex", gap: 8, marginTop: 12 }}>
          <button
            type="button"
            className="btn small"
            style={{ width: "100%" }}
            onClick={() => onOpenRefinery(factory.id)}
          >
            Открыть дашборд НПЗ →
          </button>
        </div>
      ) : null}
    </>
  );
}
