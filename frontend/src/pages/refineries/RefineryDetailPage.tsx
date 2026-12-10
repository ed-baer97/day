import { useEffect, useMemo, useState, type Dispatch, type SetStateAction } from "react";
import type { BatchRecord, CatalogStation, CatalogTruck } from "../../api/client";
import { BarChart } from "../../components/Charts";
import PeriodSwitch from "../../components/PeriodSwitch";
import { dateTime, liters, phaseLabel } from "../../format";
import { refineryCabinetTabs, type RefineryTab } from "../../layout/sections";
import { type LiveLevel, useViewPeriod } from "../../liveLevels";
import {
  batchBelongsToRefinery,
  computeRefineryGas,
  currentMonthKey,
  formatTonnes,
  litersToTonnes,
  monthLabel,
  REFINERIES,
  refineryById,
  refineryPeriodChart,
  truckLoadLiters,
  useRefineryQuotas,
} from "../../refineries";
import { truckStatusBadge } from "../admin/types";
import RefineryBatchesTab from "./RefineryBatchesTab";
import RefineryLoadingTab, { type LoadingDraftPrefill } from "./RefineryLoadingTab";
import RefineryQuotasTab from "./RefineryQuotasTab";

type TruckFilter = "all" | "free" | "active" | "worked";

export default function RefineryDetailPage({
  refineryId,
  stations,
  trucks,
  batches,
  byCode,
  onBatchesChange,
  onReloadBatches,
  onSelectRefinery,
  onBackAll,
  onOpenMap,
  onOpenStationPage,
  onOpenTruckOnMap,
  onOpenAdminTruck,
  onOpenSupply,
}: {
  refineryId: string;
  stations: CatalogStation[];
  trucks: CatalogTruck[];
  batches: BatchRecord[];
  byCode: Map<string, LiveLevel>;
  onBatchesChange?: Dispatch<SetStateAction<BatchRecord[]>>;
  onReloadBatches?: () => Promise<void>;
  onSelectRefinery: (id: string) => void;
  onBackAll: () => void;
  onOpenMap?: (id: string) => void;
  onOpenStationPage: (id: string) => void;
  onOpenTruckOnMap?: (id: string) => void;
  onOpenAdminTruck?: (id: string) => void;
  onOpenSupply?: () => void;
}) {
  const refinery = refineryById(refineryId);
  const index = REFINERIES.findIndex((row) => row.id === refineryId);
  const { range } = useViewPeriod();
  const monthKey = currentMonthKey();
  const quotas = useRefineryQuotas(monthKey);

  const [tab, setTab] = useState<RefineryTab>("overview");
  const [truckFilter, setTruckFilter] = useState<TruckFilter>("all");
  const [draftPrefill, setDraftPrefill] = useState<LoadingDraftPrefill | null>(null);
  const [requestedTrailCode, setRequestedTrailCode] = useState<string | null>(null);

  useEffect(() => {
    setDraftPrefill(null);
    setRequestedTrailCode(null);
    setTruckFilter("all");
  }, [refineryId]);

  const refineryBatches = useMemo(() => {
    if (!refinery) return [];
    return batches.filter((row) => batchBelongsToRefinery(row, refinery));
  }, [batches, refinery]);

  const quota = refinery ? quotas[refinery.id] : undefined;
  const gas = useMemo(() => {
    if (!refinery) return null;
    return computeRefineryGas(refinery, batches, trucks, quota);
  }, [refinery, batches, trucks, quota]);

  const periodStats = useMemo(() => {
    if (!refinery) return null;
    return refineryPeriodChart(refineryBatches, range, quota?.densityKgPerLiter ?? refinery.defaultDensity);
  }, [refinery, refineryBatches, range, quota]);

  const gradeRows = useMemo(() => {
    if (!refinery) return [];
    const defaultDensity = quota?.densityKgPerLiter ?? refinery.defaultDensity;
    const map = new Map<
      string,
      { grade: string; count: number; liters: number; massKg: number; densitySum: number }
    >();
    for (const b of refineryBatches) {
      const grade = b.product_grade?.trim() || "ПБТ";
      const d =
        b.density_kg_per_liter != null && b.density_kg_per_liter > 0
          ? b.density_kg_per_liter
          : defaultDensity;
      const mass = b.mass_kg != null && b.mass_kg >= 0 ? b.mass_kg : b.volume_liters * d;
      const cur = map.get(grade) ?? { grade, count: 0, liters: 0, massKg: 0, densitySum: 0 };
      cur.count += 1;
      cur.liters += b.volume_liters;
      cur.massKg += mass;
      cur.densitySum += d;
      map.set(grade, cur);
    }
    return Array.from(map.values()).sort((a, b) => b.liters - a.liters);
  }, [refinery, refineryBatches, quota]);

  if (!refinery || !gas || !quota || !periodStats) {
    return (
      <div className="dash">
        <p className="empty">
          <strong>НПЗ не найден</strong>
          <span>Проверьте адрес или вернитесь к списку заводов.</span>
        </p>
        <button type="button" className="btn secondary small" style={{ marginTop: 12 }} onClick={onBackAll}>
          ← Все НПЗ
        </button>
      </div>
    );
  }

  const prev = index > 0 ? REFINERIES[index - 1] : REFINERIES[REFINERIES.length - 1];
  const next = index >= 0 && index < REFINERIES.length - 1 ? REFINERIES[index + 1] : REFINERIES[0];
  const defaultDensity = quota.densityKgPerLiter || refinery.defaultDensity;
  const gaugePct = gas.quotaUsedPercent != null ? Math.max(0, Math.min(100, gas.quotaUsedPercent)) : 0;
  const quotaDanger =
    gas.quotaOverrunLiters > 0 || (gas.quotaUsedPercent != null && gas.quotaUsedPercent >= 90);
  const quotaLowRemain =
    gas.allocatedLiters > 0 &&
    gas.remainingQuotaLiters != null &&
    gas.remainingQuotaLiters <= gas.allocatedLiters * 0.15;

  const workedTruckIds = new Set(gas.loads.map((row) => row.truckId));
  const filteredTrucks = trucks.filter((tr) => {
    if (truckFilter === "free") return tr.status === "idle";
    if (truckFilter === "active") return tr.status !== "idle";
    if (truckFilter === "worked") return workedTruckIds.has(tr.id);
    return true;
  });

  const tabs = refineryCabinetTabs();

  function openLoadingWithPrefill(patch: Omit<LoadingDraftPrefill, "key">) {
    setDraftPrefill({ key: Date.now(), ...patch });
    setTab("loading");
  }

  function openBatchTrail(code: string) {
    setRequestedTrailCode(code);
    setTab("batches");
  }

  const formedCount = refineryBatches.filter((b) => b.status === "formed").length;
  const transitCount = refineryBatches.filter((b) => b.status === "in_transit").length;
  const deliveredCount = refineryBatches.filter(
    (b) => b.status === "delivered" || b.status === "closed"
  ).length;

  return (
    <div className="dash">
      <nav className="station-section-bar" aria-label="Разделы НПЗ">
        <p className="kicker">НПЗ</p>
        {tabs.map((item) => {
          const badgeCount =
            item.id === "loading"
              ? gas.inTransitCount
              : item.id === "trucks"
                ? trucks.length
                : item.id === "batches"
                  ? refineryBatches.length
                  : 0;
          return (
            <button
              key={item.id}
              type="button"
              className={tab === item.id ? "active" : ""}
              aria-current={tab === item.id ? "page" : undefined}
              onClick={() => setTab(item.id)}
            >
              <span className="admin-nav-label">
                {item.label}
                {badgeCount > 0 ? <em>{badgeCount}</em> : null}
              </span>
              <small>{item.note}</small>
            </button>
          );
        })}
      </nav>

      <div className="st-detail-nav">
        <div className="st-detail-nav-main">
          <button type="button" className="btn secondary small" onClick={onBackAll}>
            ← Все НПЗ
          </button>
          {REFINERIES.length > 1 ? (
            <div className="st-Detail-switcher">
              <button
                type="button"
                className="btn secondary small"
                title={`Предыдущий: ${prev.name}`}
                aria-label="Предыдущий НПЗ"
                onClick={() => onSelectRefinery(prev.id)}
              >
                ‹
              </button>
              <select
                className="st-select"
                value={refinery.id}
                aria-label="Выбрать НПЗ"
                onChange={(event) => onSelectRefinery(event.target.value)}
              >
                {REFINERIES.map((row, idx) => {
                  const rowGas = computeRefineryGas(row, batches, trucks, quotas[row.id]);
                  const qInfo =
                    rowGas.quotaUsedPercent != null
                      ? `квота ${rowGas.quotaUsedPercent}%`
                      : liters(rowGas.shippedLiters);
                  return (
                    <option key={row.id} value={row.id}>
                      {idx + 1}. {row.name} ({row.city} · {qInfo})
                    </option>
                  );
                })}
              </select>
              <button
                type="button"
                className="btn secondary small"
                title={`Следующий: ${next.name}`}
                aria-label="Следующий НПЗ"
                onClick={() => onSelectRefinery(next.id)}
              >
                ›
              </button>
            </div>
          ) : null}
        </div>
        <div className="st-detail-actions">
          <PeriodSwitch />
          {onOpenMap ? (
            <button
              type="button"
              className="btn secondary small"
              onClick={() => onOpenMap(refinery.id)}
            >
              На карте
            </button>
          ) : null}
          {onOpenSupply ? (
            <button type="button" className="btn secondary small" onClick={onOpenSupply}>
              Поставки
            </button>
          ) : null}
          <button type="button" className="btn small" onClick={() => setTab("loading")}>
            + Налив газовоза
          </button>
        </div>
      </div>

      <header className="st-head">
        <div>
          <p className="kicker">
            {refinery.code} · {refinery.city} · {refinery.region} · GPS {refinery.lat.toFixed(4)},{" "}
            {refinery.lon.toFixed(4)}
            {REFINERIES.length > 1 && index >= 0 ? ` · завод ${index + 1} из ${REFINERIES.length}` : ""}
          </p>
          <div className="refinery-title-row">
            <span className="dot factory" aria-hidden />
            <h2>{refinery.name}</h2>
          </div>
          <span className="dash-muted">
            {refinery.address} · {refinery.description}
          </span>
        </div>
        <div className="st-row-badges">
          {gas.allocatedLiters > 0 ? (
            <span className={`badge ${quotaDanger ? "danger" : "ok"}`}>
              {gas.quotaOverrunLiters > 0
                ? "превышение квоты"
                : `квота ${gas.quotaUsedPercent ?? 0}%`}
            </span>
          ) : (
            <span className="badge warn">квота не задана</span>
          )}
          <span className="badge">постов налива: {refinery.loadingBays}</span>
          {gas.inTransitCount > 0 ? (
            <span className="badge ok">в работе: {gas.inTransitCount} рейс.</span>
          ) : null}
        </div>
      </header>

      <div className="dash-kpis" style={{ marginBottom: 22 }}>
        <div className="dash-kpi" style={{ cursor: "pointer" }} onClick={() => setTab("quotas")}>
          <span>Квота на область ({monthLabel(monthKey)})</span>
          <strong>{gas.allocatedLiters > 0 ? liters(gas.allocatedLiters) : "Не задана"}</strong>
          <em>
            {gas.allocatedLiters > 0
              ? `${formatTonnes(litersToTonnes(gas.allocatedLiters, defaultDensity))} · выбрано ${gas.quotaUsedPercent ?? 0}%`
              : "нажмите, чтобы задать месячный лимит"}
          </em>
        </div>

        <div className="dash-kpi" style={{ cursor: "pointer" }} onClick={() => setTab("batches")}>
          <span>Отгружено с НПЗ</span>
          <strong>{liters(gas.shippedLiters)}</strong>
          <em>
            {formatTonnes(gas.shippedMassKg / 1000)} · партий: {gas.batchCount}
          </em>
        </div>

        <div className="dash-kpi" style={{ cursor: "pointer" }} onClick={() => setTab("quotas")}>
          <span>Остаток квоты</span>
          <strong className={quotaDanger || quotaLowRemain ? "text-danger" : ""}>
            {gas.allocatedLiters === 0
              ? "—"
              : gas.quotaOverrunLiters > 0
                ? `-${liters(gas.quotaOverrunLiters)}`
                : liters(gas.remainingQuotaLiters)}
          </strong>
          <em>
            {gas.allocatedLiters === 0
              ? "лимит не установлен"
              : gas.quotaOverrunLiters > 0
                ? "перерасход сверх лимита"
                : `${formatTonnes(litersToTonnes(gas.remainingQuotaLiters ?? 0, defaultDensity))} доступно`}
          </em>
        </div>

        <div className="dash-kpi">
          <span>Отгрузка за {range.title}</span>
          <strong>{periodStats.totalLiters > 0 ? liters(periodStats.totalLiters) : "—"}</strong>
          <em>
            {periodStats.count > 0
              ? `${formatTonnes(periodStats.totalMassKg / 1000)} · партий: ${periodStats.count}`
              : "за выбранный период отгрузок нет"}
          </em>
        </div>

        <div className="dash-kpi" style={{ cursor: "pointer" }} onClick={() => setTab("loading")}>
          <span>На погрузке и в пути</span>
          <strong>{gas.inTransitCount}</strong>
          <em>
            {gas.inTransitCount > 0
              ? `${liters(gas.inTransitLiters)} · последний: ${dateTime(gas.lastShippedAt)}`
              : "активных рейсов сейчас нет"}
          </em>
        </div>
      </div>

      <div className="admin-shell station-sections-inline">
        <div className="admin-main">
          {tab === "overview" ? (
            <>
              <div className="st-grid" style={{ marginBottom: 18 }}>
                <section className="dash-card">
                  <div className="card-head-inline">
                    <h3>Динамика отгрузок НПЗ · {range.title}</h3>
                    <button
                      type="button"
                      className="btn secondary small"
                      onClick={() => setTab("loading")}
                    >
                      Оформить налив →
                    </button>
                  </div>
                  <p className="dash-muted">
                    Отгруженный объём СУГ по партиям с {refinery.shortName} за выбранный период.
                    {periodStats.count > 0
                      ? ` Всего ${periodStats.count} парт. (${liters(periodStats.totalLiters)}).`
                      : ""}
                  </p>
                  {periodStats.totalLiters > 0 ? (
                    <BarChart
                      labels={periodStats.labels}
                      series={[
                        {
                          name: "Отгружено с НПЗ",
                          color: "var(--dust)",
                          values: periodStats.values,
                        },
                      ]}
                    />
                  ) : (
                    <p className="dash-muted">
                      За период «{range.title}» отгрузок с {refinery.shortName} ещё не было.
                    </p>
                  )}
                </section>

                <section className="dash-card">
                  <div className="card-head-inline">
                    <h3>Выборка квоты на область</h3>
                    <button
                      type="button"
                      className="btn secondary small"
                      onClick={() => setTab("quotas")}
                    >
                      Квота →
                    </button>
                  </div>
                  <div className="gauge">
                    <div className="gauge-bar">
                      <i
                        style={{
                          height: `${gaugePct}%`,
                          background: quotaDanger
                            ? "var(--coral)"
                            : "linear-gradient(0deg, #b87b34, var(--dust))",
                        }}
                      />
                    </div>
                    <div className="gauge-meta">
                      <strong>
                        {gas.quotaUsedPercent != null ? `${gas.quotaUsedPercent}%` : "—"}
                      </strong>
                      <span>
                        {gas.allocatedLiters > 0
                          ? `${liters(gas.shippedLiters)} из ${liters(gas.allocatedLiters)}`
                          : `отгружено ${liters(gas.shippedLiters)} (квота не задана)`}
                      </span>
                      <span>
                        Сформировано: <strong>{formedCount}</strong> · В пути:{" "}
                        <strong>{transitCount}</strong> · Доставлено:{" "}
                        <strong>{deliveredCount}</strong>
                      </span>
                      <span className="dash-muted">
                        Последняя отгрузка: {dateTime(gas.lastShippedAt)}
                      </span>
                    </div>
                  </div>
                </section>
              </div>

              <div className="st-grid" style={{ marginBottom: 18 }}>
                <section className="dash-card">
                  <h3>Отгрузки по маркам СУГ</h3>
                  {gradeRows.length === 0 ? (
                    <p className="empty" style={{ margin: 0 }}>
                      Партий с {refinery.shortName} пока нет. Оформите первый налив во вкладке «Налив».
                    </p>
                  ) : (
                    <div className="dash-table-wrap">
                      <table className="dash-table">
                        <thead>
                          <tr>
                            <th>Марка СУГ</th>
                            <th>Партий</th>
                            <th>Объём, л</th>
                            <th>Масса, т</th>
                            <th>Ср. плотность</th>
                            <th>Доля</th>
                          </tr>
                        </thead>
                        <tbody>
                          {gradeRows.map((row) => {
                            const share =
                              gas.shippedLiters > 0
                                ? Math.round((row.liters / gas.shippedLiters) * 100)
                                : 0;
                            return (
                              <tr key={row.grade}>
                                <td>
                                  <strong>{row.grade}</strong>
                                </td>
                                <td>{row.count}</td>
                                <td>{liters(row.liters)}</td>
                                <td>{formatTonnes(row.massKg / 1000)}</td>
                                <td>{(row.densitySum / row.count).toFixed(3)} кг/л</td>
                                <td>{share}%</td>
                              </tr>
                            );
                          })}
                        </tbody>
                      </table>
                    </div>
                  )}
                </section>

                <section className="dash-card">
                  <h3>Паспорт площадки НПЗ</h3>
                  <dl className="kv">
                    <dt>Код площадки</dt>
                    <dd>{refinery.code}</dd>
                    <dt>Город / Адрес</dt>
                    <dd>
                      {refinery.city}, {refinery.address}
                    </dd>
                    <dt>Целевой регион квоты</dt>
                    <dd>{refinery.region}</dd>
                    <dt>Постов налива</dt>
                    <dd>{refinery.loadingBays}</dd>
                    <dt>Базовая плотность</dt>
                    <dd>{defaultDensity.toFixed(3)} кг/л</dd>
                    <dt>Марки СУГ</dt>
                    <dd>{refinery.grades.join(", ")}</dd>
                    <dt>GPS координаты</dt>
                    <dd>
                      {refinery.lat.toFixed(4)}, {refinery.lon.toFixed(4)}
                    </dd>
                  </dl>
                </section>
              </div>
            </>
          ) : null}

          {tab === "loading" ? (
            <RefineryLoadingTab
              refinery={refinery}
              gas={gas}
              defaultDensity={defaultDensity}
              batches={refineryBatches}
              allBatches={batches}
              stations={stations}
              trucks={trucks}
              byCode={byCode}
              draft={draftPrefill}
              onBatchesChange={onBatchesChange}
              onOpenTrail={openBatchTrail}
            />
          ) : null}

          {tab === "quotas" ? (
            <RefineryQuotasTab
              refinery={refinery}
              quota={quota}
              gas={gas}
              stations={stations}
              byCode={byCode}
              onPlanShipment={(stationId, volumeLiters) =>
                openLoadingWithPrefill({
                  stationId,
                  volumeLiters: volumeLiters ?? undefined,
                })
              }
              onOpenStation={onOpenStationPage}
            />
          ) : null}

          {tab === "trucks" ? (
            <section className="dash-card">
              <div className="card-head-inline">
                <div>
                  <h3 style={{ margin: 0 }}>Газовозы на линии и отгрузки с {refinery.shortName}</h3>
                  <p className="dash-muted" style={{ margin: "4px 0 0" }}>
                    Выберите газовоз для постановки под налив на эстакаде.
                  </p>
                </div>
                <div className="map-status-chips">
                  <button
                    type="button"
                    className={`filter-pill${truckFilter === "all" ? " active" : ""}`}
                    onClick={() => setTruckFilter("all")}
                  >
                    Все ({trucks.length})
                  </button>
                  <button
                    type="button"
                    className={`filter-pill${truckFilter === "free" ? " active" : ""}`}
                    onClick={() => setTruckFilter("free")}
                  >
                    Свободны ({trucks.filter((t) => t.status === "idle").length})
                  </button>
                  <button
                    type="button"
                    className={`filter-pill${truckFilter === "active" ? " active" : ""}`}
                    onClick={() => setTruckFilter("active")}
                  >
                    В рейсе ({trucks.filter((t) => t.status !== "idle").length})
                  </button>
                  <button
                    type="button"
                    className={`filter-pill${truckFilter === "worked" ? " active" : ""}`}
                    onClick={() => setTruckFilter("worked")}
                  >
                    Возили с {refinery.shortName} ({workedTruckIds.size})
                  </button>
                </div>
              </div>

              {filteredTrucks.length === 0 ? (
                <p className="empty" style={{ margin: "10px 0 0" }}>
                  Газовозы по выбранному фильтру не найдены.
                </p>
              ) : (
                <div className="dash-table-wrap" style={{ marginTop: 12 }}>
                  <table className="dash-table">
                    <thead>
                      <tr>
                        <th>Госномер</th>
                        <th>Перевозчик</th>
                        <th>Цистерна</th>
                        <th>Статус рейса</th>
                        <th>Отгружено с {refinery.shortName}</th>
                        <th>Координаты GPS</th>
                        <th>Действия</th>
                      </tr>
                    </thead>
                    <tbody>
                      {filteredTrucks.map((tr) => {
                        const tone = truckStatusBadge(tr.status);
                        const loadInfo = gas.loads.find((row) => row.truckId === tr.id);
                        const loadedLiters = truckLoadLiters(gas, tr.id);
                        return (
                          <tr key={tr.id}>
                            <td>
                              <strong>{tr.plate_number}</strong>
                            </td>
                            <td>{tr.carrier_name || "—"}</td>
                            <td>{liters(tr.capacity_liters)}</td>
                            <td>
                              <span className={`badge${tone ? ` ${tone}` : ""}`}>
                                {phaseLabel(tr.status)}
                              </span>
                            </td>
                            <td>
                              <strong>{loadedLiters > 0 ? liters(loadedLiters) : "—"}</strong>
                              {loadInfo ? (
                                <div className="dash-muted">рейсов: {loadInfo.trips}</div>
                              ) : null}
                            </td>
                            <td>
                              {tr.lat != null && tr.lon != null
                                ? `${tr.lat.toFixed(4)}, ${tr.lon.toFixed(4)}`
                                : "нет координат"}
                            </td>
                            <td>
                              <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
                                <button
                                  type="button"
                                  className="btn small"
                                  onClick={() =>
                                    openLoadingWithPrefill({
                                      truckId: tr.id,
                                      volumeLiters: Math.round(tr.capacity_liters * 0.85),
                                    })
                                  }
                                >
                                  Налить с НПЗ →
                                </button>
                                {onOpenTruckOnMap && tr.lat != null && tr.lon != null ? (
                                  <button
                                    type="button"
                                    className="btn secondary small"
                                    onClick={() => onOpenTruckOnMap(tr.id)}
                                  >
                                    На карте
                                  </button>
                                ) : null}
                                {onOpenAdminTruck ? (
                                  <button
                                    type="button"
                                    className="btn secondary small"
                                    onClick={() => onOpenAdminTruck(tr.id)}
                                  >
                                    ⚙
                                  </button>
                                ) : null}
                              </div>
                            </td>
                          </tr>
                        );
                      })}
                    </tbody>
                  </table>
                </div>
              )}
            </section>
          ) : null}

          {tab === "batches" ? (
            <RefineryBatchesTab
              refinery={refinery}
              batches={refineryBatches}
              defaultDensity={defaultDensity}
              requestedTrailCode={requestedTrailCode}
              onClearRequestedTrail={() => setRequestedTrailCode(null)}
              onBatchesChange={onBatchesChange}
              onReloadBatches={onReloadBatches}
            />
          ) : null}
        </div>
      </div>
    </div>
  );
}
