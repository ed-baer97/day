import { useMemo, useState, type Dispatch, type SetStateAction } from "react";
import type { BatchRecord, CatalogStation, CatalogTruck } from "../api/client";
import { BarChart } from "../components/Charts";
import PeriodSwitch from "../components/PeriodSwitch";
import { dateTime, liters, percentLabel, stationRegion } from "../format";
import type { NetworkStats } from "../layout/Topbar";
import { isLowFill, type LiveLevel, LOW_FILL_PERCENT, SensorStatusBadge, useViewPeriod } from "../liveLevels";
import { safeRefillLiters } from "../policy";
import {
  batchBelongsToRefinery,
  computeRefineryGas,
  currentMonthKey,
  formatTonnes,
  litersToTonnes,
  monthLabel,
  REFINERIES,
  refineryPeriodChart,
  useRefineryQuotas,
} from "../refineries";
import RefineryDetailPage from "./refineries/RefineryDetailPage";

type ViewMode = "list" | "grid";
type ChartMode = "shipments" | "quota_vs_fact" | "grades";

export default function RefineriesPage({
  refineryId,
  stations,
  trucks,
  batches,
  byCode,
  networkStats,
  onBatchesChange,
  onReloadBatches,
  onOpenRefinery,
  onOpenRefineriesRoot,
  onOpenRefineryOnMap,
  onOpenRefineriesMap,
  onOpenStationPage,
  onOpenTruckOnMap,
  onOpenAdminTruck,
  onOpenSupply,
}: {
  refineryId: string | null;
  stations: CatalogStation[];
  trucks: CatalogTruck[];
  batches: BatchRecord[];
  byCode: Map<string, LiveLevel>;
  networkStats: NetworkStats;
  onBatchesChange?: Dispatch<SetStateAction<BatchRecord[]>>;
  onReloadBatches?: () => Promise<void>;
  onOpenRefinery: (id: string) => void;
  onOpenRefineriesRoot: () => void;
  onOpenRefineryOnMap?: (id: string) => void;
  onOpenRefineriesMap?: () => void;
  onOpenStationPage: (id: string) => void;
  onOpenTruckOnMap?: (id: string) => void;
  onOpenAdminTruck?: (id: string) => void;
  onOpenSupply?: () => void;
}) {
  if (refineryId) {
    return (
      <RefineryDetailPage
        refineryId={refineryId}
        stations={stations}
        trucks={trucks}
        batches={batches}
        byCode={byCode}
        onBatchesChange={onBatchesChange}
        onReloadBatches={onReloadBatches}
        onSelectRefinery={onOpenRefinery}
        onBackAll={onOpenRefineriesRoot}
        onOpenMap={onOpenRefineryOnMap}
        onOpenStationPage={onOpenStationPage}
        onOpenTruckOnMap={onOpenTruckOnMap}
        onOpenAdminTruck={onOpenAdminTruck}
        onOpenSupply={onOpenSupply}
      />
    );
  }

  return (
    <RefineriesOverview
      stations={stations}
      trucks={trucks}
      batches={batches}
      byCode={byCode}
      networkStats={networkStats}
      onOpenRefinery={onOpenRefinery}
      onOpenRefineryOnMap={onOpenRefineryOnMap}
      onOpenRefineriesMap={onOpenRefineriesMap}
      onOpenStationPage={onOpenStationPage}
      onOpenSupply={onOpenSupply}
    />
  );
}

function RefineriesOverview({
  stations,
  trucks,
  batches,
  byCode,
  networkStats,
  onOpenRefinery,
  onOpenRefineryOnMap,
  onOpenRefineriesMap,
  onOpenStationPage,
  onOpenSupply,
}: {
  stations: CatalogStation[];
  trucks: CatalogTruck[];
  batches: BatchRecord[];
  byCode: Map<string, LiveLevel>;
  networkStats: NetworkStats;
  onOpenRefinery: (id: string) => void;
  onOpenRefineryOnMap?: (id: string) => void;
  onOpenRefineriesMap?: () => void;
  onOpenStationPage: (id: string) => void;
  onOpenSupply?: () => void;
}) {
  const { range } = useViewPeriod();
  const monthKey = currentMonthKey();
  const quotas = useRefineryQuotas(monthKey);

  const [query, setQuery] = useState("");
  const [viewMode, setViewMode] = useState<ViewMode>("list");
  const [chartMode, setChartMode] = useState<ChartMode>("shipments");

  const rows = useMemo(() => {
    return REFINERIES.map((refinery) => {
      const quota = quotas[refinery.id];
      const gas = computeRefineryGas(refinery, batches, trucks, quota);
      const ownedBatches = batches.filter((b) => batchBelongsToRefinery(b, refinery));
      const period = refineryPeriodChart(
        ownedBatches,
        range,
        quota?.densityKgPerLiter ?? refinery.defaultDensity
      );
      return {
        refinery,
        quota,
        gas,
        ownedBatches,
        period,
      };
    });
  }, [batches, trucks, quotas, range]);

  const totals = useMemo(() => {
    let allocatedLiters = 0;
    let shippedLiters = 0;
    let shippedMassKg = 0;
    let periodLiters = 0;
    let periodCount = 0;
    let inTransitCount = 0;
    let inTransitLiters = 0;
    let batchCount = 0;

    for (const row of rows) {
      allocatedLiters += row.gas.allocatedLiters;
      shippedLiters += row.gas.shippedLiters;
      shippedMassKg += row.gas.shippedMassKg;
      periodLiters += row.period.totalLiters;
      periodCount += row.period.count;
      inTransitCount += row.gas.inTransitCount;
      inTransitLiters += row.gas.inTransitLiters;
      batchCount += row.gas.batchCount;
    }

    const remainingQuotaLiters =
      allocatedLiters > 0 ? Math.max(0, allocatedLiters - shippedLiters) : null;
    const quotaOverrunLiters =
      allocatedLiters > 0 ? Math.max(0, shippedLiters - allocatedLiters) : 0;
    const quotaUsedPercent =
      allocatedLiters > 0 ? Math.round((shippedLiters / allocatedLiters) * 1000) / 10 : null;

    return {
      allocatedLiters,
      shippedLiters,
      shippedMassKg,
      periodLiters,
      periodCount,
      inTransitCount,
      inTransitLiters,
      batchCount,
      remainingQuotaLiters,
      quotaOverrunLiters,
      quotaUsedPercent,
    };
  }, [rows]);

  const networkDemand = useMemo(() => {
    let totalRefill = 0;
    const urgent: {
      station: CatalogStation;
      fill: number | null;
      remainder: number | null;
      safeRefill: number | null;
      live: LiveLevel | null;
    }[] = [];

    for (const st of stations) {
      const live = byCode.get(st.code) ?? null;
      const hasLive = !!live && live.tanks.length > 0;
      const fill = hasLive && live?.fill != null ? live.fill : null;
      const rem = hasLive ? (live?.remainder ?? null) : null;
      const cap = hasLive ? (live?.capacity ?? 0) : 0;
      const safe = safeRefillLiters(cap, rem);
      if (safe != null && safe > 0) totalRefill += safe;
      if (isLowFill(fill)) {
        urgent.push({ station: st, fill, remainder: rem, safeRefill: safe, live });
      }
    }

    urgent.sort((a, b) => (a.fill ?? 101) - (b.fill ?? 101));
    return { totalRefill, urgent };
  }, [stations, byCode]);

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    if (!q) return rows;
    return rows.filter(({ refinery }) =>
      [refinery.name, refinery.shortName, refinery.code, refinery.city, refinery.address, refinery.region].some(
        (part) => part.toLowerCase().includes(q)
      )
    );
  }, [rows, query]);

  const chartData = useMemo(() => {
    if (chartMode === "quota_vs_fact") {
      return {
        labels: rows.map((r) => r.refinery.shortName),
        series: [
          {
            name: "Квота на область",
            color: "var(--sea-2)",
            values: rows.map((r) => r.gas.allocatedLiters),
          },
          {
            name: "Отгружено с НПЗ",
            color: "var(--dust)",
            values: rows.map((r) => r.gas.shippedLiters),
          },
        ],
        hasValues: rows.some((r) => r.gas.allocatedLiters > 0 || r.gas.shippedLiters > 0),
      };
    }

    if (chartMode === "grades") {
      const allRefineryBatches = rows.flatMap((r) => r.ownedBatches);
      const map = new Map<string, number>();
      for (const b of allRefineryBatches) {
        const grade = b.product_grade?.trim() || "ПБТ";
        map.set(grade, (map.get(grade) ?? 0) + b.volume_liters);
      }
      const entries = Array.from(map.entries()).sort((a, b) => b[1] - a[1]);
      return {
        labels: entries.map(([g]) => g),
        series: [
          {
            name: "Отгружено по марке",
            color: "var(--dust)",
            values: entries.map(([, v]) => v),
          },
        ],
        hasValues: entries.some(([, v]) => v > 0),
      };
    }

    const values = range.buckets.map((_, idx) =>
      rows.reduce((sum, row) => sum + (row.period.values[idx] ?? 0), 0)
    );
    return {
      labels: range.labels,
      series: [
        {
          name: "Отгружено с НПЗ",
          color: "var(--dust)",
          values,
        },
      ],
      hasValues: values.some((v) => v > 0),
    };
  }, [chartMode, rows, range]);

  const activeTrucks = trucks.filter((t) => t.status !== "idle").length;
  const idleTrucks = trucks.length - activeTrucks;
  const quotaDanger =
    totals.quotaOverrunLiters > 0 ||
    (totals.quotaUsedPercent != null && totals.quotaUsedPercent >= 90);

  return (
    <div className="dash">
      <header className="dash-hero">
        <div>
          <p className="kicker">Контур НПЗ и квот СУГ · Мангистауская область</p>
          <h2>Заводы и отгрузка СУГ ({REFINERIES.length})</h2>
        </div>
        <div className="st-detail-actions">
          <PeriodSwitch />
          {onOpenRefineriesMap ? (
            <button type="button" className="btn secondary small" onClick={onOpenRefineriesMap}>
              НПЗ на карте
            </button>
          ) : null}
          {onOpenSupply ? (
            <button type="button" className="btn secondary small" onClick={onOpenSupply}>
              Поставки
            </button>
          ) : null}
        </div>
      </header>

      <div className="dash-kpis">
        <div className="dash-kpi">
          <span>Квота на область ({monthLabel(monthKey)})</span>
          <strong>{totals.allocatedLiters > 0 ? liters(totals.allocatedLiters) : "Не задана"}</strong>
          <em>
            {totals.allocatedLiters > 0
              ? `${formatTonnes(litersToTonnes(totals.allocatedLiters))} · выбрано ${totals.quotaUsedPercent ?? 0}%`
              : "задайте квоту внутри карточки НПЗ"}
          </em>
        </div>

        <div className="dash-kpi">
          <span>Отгружено за {range.title}</span>
          <strong>{totals.periodLiters > 0 ? liters(totals.periodLiters) : "—"}</strong>
          <em>
            всего: {liters(totals.shippedLiters)} ({formatTonnes(totals.shippedMassKg / 1000)}) ·{" "}
            {totals.batchCount} парт.
          </em>
        </div>

        <div className="dash-kpi">
          <span>Остаток квоты</span>
          <strong className={quotaDanger ? "text-danger" : ""}>
            {totals.allocatedLiters === 0
              ? "—"
              : totals.quotaOverrunLiters > 0
                ? `-${liters(totals.quotaOverrunLiters)}`
                : liters(totals.remainingQuotaLiters)}
          </strong>
          <em>
            {totals.allocatedLiters === 0
              ? "лимит на месяц не задан"
              : totals.quotaOverrunLiters > 0
                ? "превышение месячной квоты"
                : `${formatTonnes(litersToTonnes(totals.remainingQuotaLiters ?? 0))} свободно`}
          </em>
        </div>

        <div className="dash-kpi">
          <span>Потребность сети АГЗС</span>
          <strong className={networkStats.low > 0 ? "text-danger" : ""}>
            {liters(networkDemand.totalRefill)}
          </strong>
          <em>
            срочный подвоз (&lt; {LOW_FILL_PERCENT}%): {networkStats.low} АГЗС
          </em>
        </div>

        <div className="dash-kpi">
          <span>Газовозы на линии</span>
          <strong>
            {activeTrucks} / {trucks.length}
          </strong>
          <em>
            свободно: {idleTrucks} · в работе с НПЗ: {totals.inTransitCount} рейс.
          </em>
        </div>
      </div>

      <div className="dash-charts">
        <section className="dash-card">
          <div className="card-head-inline">
            <h3>
              {chartMode === "shipments"
                ? `Отгрузки НПЗ · ${range.title}`
                : chartMode === "quota_vs_fact"
                  ? "Квота области и факт отгрузки по НПЗ"
                  : "Отгрузки НПЗ по маркам СУГ"}
            </h3>
            <div className="mini-tabs">
              <button
                type="button"
                className={chartMode === "shipments" ? "active" : ""}
                onClick={() => setChartMode("shipments")}
              >
                Отгрузка за срок
              </button>
              <button
                type="button"
                className={chartMode === "quota_vs_fact" ? "active" : ""}
                onClick={() => setChartMode("quota_vs_fact")}
              >
                Квота и факт
              </button>
              <button
                type="button"
                className={chartMode === "grades" ? "active" : ""}
                onClick={() => setChartMode("grades")}
              >
                По маркам СУГ
              </button>
            </div>
          </div>
          {!chartData.hasValues ? (
            <p className="dash-muted">
              {chartMode === "quota_vs_fact"
                ? "На диаграмме появятся квоты и отгрузки после настройки лимита или оформления партии."
                : `За период «${range.title}» отгрузок с НПЗ ещё не зафиксировано.`}
            </p>
          ) : (
            <BarChart labels={chartData.labels} series={chartData.series} />
          )}
        </section>
      </div>

      <section className="dash-section">
        <div className="st-nav-toolbar">
          <div className="st-nav-top">
            <h3>
              Навигатор НПЗ{" "}
              <span className="dash-muted">
                (показано {filtered.length} из {REFINERIES.length})
              </span>
            </h3>
            <div className="st-view-controls">
              <div className="st-filter-bar" style={{ flex: 1 }}>
                <input
                  type="search"
                  className="st-search-input"
                  value={query}
                  placeholder="Поиск НПЗ по названию, коду, городу или адресу…"
                  onChange={(event) => setQuery(event.target.value)}
                />
              </div>
              <div className="mini-tabs" role="group" aria-label="Режим отображения">
                <button
                  type="button"
                  className={viewMode === "list" ? "active" : ""}
                  onClick={() => setViewMode("list")}
                >
                  Список
                </button>
                <button
                  type="button"
                  className={viewMode === "grid" ? "active" : ""}
                  onClick={() => setViewMode("grid")}
                >
                  Плитка
                </button>
              </div>
            </div>
          </div>
        </div>

        {filtered.length === 0 ? (
          <div className="empty">
            <strong>По заданному поиску НПЗ не найдены</strong>
            <p>Измените или очистите поисковый запрос.</p>
          </div>
        ) : viewMode === "list" ? (
          <ul className="st-list">
            {filtered.map(({ refinery, gas, period }) => {
              const pct = gas.quotaUsedPercent;
              const isDanger = gas.quotaOverrunLiters > 0 || (pct != null && pct >= 90);
              return (
                <li key={refinery.id} className="st-list-item">
                  <button
                    type="button"
                    className="st-row"
                    onClick={() => onOpenRefinery(refinery.id)}
                  >
                    <div className="st-row-main">
                      <strong>{refinery.name}</strong>
                      <span>
                        {refinery.code} · {refinery.city} · {refinery.address}
                      </span>
                    </div>

                    <div className="st-row-fill">
                      <div className="fill-bar">
                        <i
                          style={{
                            width: `${Math.min(100, pct ?? 0)}%`,
                            background: isDanger ? "var(--coral)" : "var(--dust)",
                          }}
                        />
                      </div>
                      <span>
                        {gas.allocatedLiters > 0 ? (
                          <>
                            {liters(gas.shippedLiters)} из {liters(gas.allocatedLiters)} ·{" "}
                            <strong className={isDanger ? "text-danger" : ""}>{pct}%</strong>
                          </>
                        ) : (
                          <>отгружено {liters(gas.shippedLiters)} · квота не задана</>
                        )}
                      </span>
                    </div>

                    <div className="st-row-num">
                      <strong>{period.totalLiters > 0 ? liters(period.totalLiters) : "—"}</strong>
                      <span>
                        за {range.title} · {period.count} парт.
                      </span>
                    </div>

                    <div className="st-row-num">
                      <strong>
                        {gas.inTransitCount > 0 ? `${gas.inTransitCount} в пути` : `${gas.batchCount} парт.`}
                      </strong>
                      <span>
                        {gas.lastShippedAt ? `посл. ${dateTime(gas.lastShippedAt)}` : "отгрузок нет"}
                      </span>
                    </div>

                    <div className="st-row-badges">
                      <span className={`badge ${gas.allocatedLiters > 0 ? (isDanger ? "danger" : "ok") : "warn"}`}>
                        {gas.allocatedLiters > 0
                          ? gas.quotaOverrunLiters > 0
                            ? "перерасход"
                            : `ост. ${liters(gas.remainingQuotaLiters)}`
                          : "нет квоты"}
                      </span>
                      <span className="badge">постов: {refinery.loadingBays}</span>
                    </div>

                    <span className="st-row-chevron" aria-hidden>
                      ›
                    </span>
                  </button>
                </li>
              );
            })}
          </ul>
        ) : (
          <div className="st-card-grid">
            {filtered.map(({ refinery, gas, period }) => {
              const pct = gas.quotaUsedPercent;
              const isDanger = gas.quotaOverrunLiters > 0 || (pct != null && pct >= 90);
              return (
                <article
                  key={refinery.id}
                  className="dash-card st-grid-card"
                  onClick={() => onOpenRefinery(refinery.id)}
                >
                  <div className="st-grid-card-head">
                    <div>
                      <span className="badge">{refinery.region}</span>
                      <h4>{refinery.name}</h4>
                      <span className="dash-muted">
                        {refinery.code} · {refinery.city}, {refinery.address}
                      </span>
                    </div>
                    <strong className={`st-grid-pct${isDanger ? " text-danger" : ""}`}>
                      {pct != null ? `${pct}%` : "—"}
                    </strong>
                  </div>

                  <div className="fill-bar" style={{ margin: "10px 0 6px" }}>
                    <i
                      style={{
                        width: `${Math.min(100, pct ?? 0)}%`,
                        background: isDanger ? "var(--coral)" : "var(--dust)",
                      }}
                    />
                  </div>

                  <div className="st-grid-metrics">
                    <div>
                      <span>Отгружено / Квота</span>
                      <strong>
                        {liters(gas.shippedLiters)} /{" "}
                        {gas.allocatedLiters > 0 ? liters(gas.allocatedLiters) : "не задана"}
                      </strong>
                    </div>
                    <div>
                      <span>Остаток квоты</span>
                      <strong>
                        {gas.allocatedLiters > 0
                          ? gas.quotaOverrunLiters > 0
                            ? `-${liters(gas.quotaOverrunLiters)}`
                            : liters(gas.remainingQuotaLiters)
                          : "—"}
                      </strong>
                    </div>
                    <div>
                      <span>За {range.title}</span>
                      <strong>{period.totalLiters > 0 ? liters(period.totalLiters) : "—"}</strong>
                    </div>
                    <div>
                      <span>В пути / Партий</span>
                      <strong>
                        {gas.inTransitCount} рейс. · {gas.batchCount} парт.
                      </strong>
                    </div>
                  </div>

                  <div className="st-grid-footer">
                    <span className={`badge ${gas.allocatedLiters > 0 ? (isDanger ? "danger" : "ok") : "warn"}`}>
                      {gas.allocatedLiters > 0 ? "квота активна" : "задайте квоту"}
                    </span>
                    {onOpenRefineryOnMap ? (
                      <button
                        type="button"
                        className="btn secondary small"
                        onClick={(event) => {
                          event.stopPropagation();
                          onOpenRefineryOnMap(refinery.id);
                        }}
                      >
                        На карте
                      </button>
                    ) : null}
                  </div>
                </article>
              );
            })}
          </div>
        )}
      </section>

      {networkDemand.urgent.length > 0 ? (
        <section className="dash-section">
          <div className="card-head-inline">
            <h3>Срочная потребность АГЗС в подвозе (&lt; {LOW_FILL_PERCENT}%)</h3>
            <span className="dash-muted">
              Нажмите на завод выше, чтобы оформить налив газовоза на приоритетную станцию
            </span>
          </div>
          <div className="dash-table-wrap">
            <table className="dash-table">
              <thead>
                <tr>
                  <th>АГЗС и район</th>
                  <th>Уровень %</th>
                  <th>Остаток</th>
                  <th>Рекомендуемый слив</th>
                  <th>Датчик</th>
                </tr>
              </thead>
              <tbody>
                {networkDemand.urgent.slice(0, 6).map((item) => (
                  <tr
                    key={item.station.id}
                    className="dash-row-link"
                    onClick={() => onOpenStationPage(item.station.id)}
                  >
                    <td>
                      <strong>{item.station.name}</strong>
                      <div className="dash-muted">
                        {item.station.code} · {stationRegion(item.station)}
                      </div>
                    </td>
                    <td>
                      <strong className="text-danger">{percentLabel(item.fill)}</strong>
                    </td>
                    <td>{item.remainder == null ? "—" : liters(item.remainder)}</td>
                    <td>
                      <strong>{item.safeRefill == null ? "—" : liters(item.safeRefill)}</strong>
                    </td>
                    <td>
                      {item.live ? (
                        <SensorStatusBadge level={item.live} />
                      ) : (
                        <span className="badge warn">нет датчика</span>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>
      ) : null}
    </div>
  );
}
