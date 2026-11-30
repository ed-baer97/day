import { useMemo, useState } from "react";
import { isOwner } from "../access";
import { useAuth } from "../auth";
import { useCatalog } from "../catalog";
import { dateTime, liters, REGIONS, shortStationName, stationRegion } from "../format";
import {
  gaugePercent,
  isLowFill,
  LOW_FILL_PERCENT,
  SensorStatusBadge,
  usePublicLevels,
  useSensorDay,
  useViewPeriod,
} from "../liveLevels";
import { chartOf } from "../sensorDay";
import { BarChart, LineChart } from "./Charts";
import PeriodSwitch from "./PeriodSwitch";
import StationDetailPage from "./StationDetailPage";
import StationListRow from "./StationListRow";
import { cabinetSections, type DashSection, type StationTab } from "../layout/sections";

type StatusFilter = "all" | "low" | "offline" | "no_sensor" | "ok";
type SortBy = "attention" | "fill_asc" | "liters_desc" | "change_desc" | "name_asc";
type ViewMode = "list" | "grid" | "regions";
type ChartMode = "remainder" | "change" | "by_region";

export default function Dashboard({
  stationId,
  section,
  onSection,
  onOpenStation,
  onOpenAdminStation,
  onOpenMapStation,
  onOpenAdminReconcile,
  stationTab,
  onStationTab,
}: {
  stationId: string | null;
  section: DashSection;
  onSection: (section: DashSection) => void;
  onOpenStation: (id: string | null) => void;
  onOpenAdminStation?: (id: string) => void;
  onOpenMapStation?: (id: string) => void;
  onOpenAdminReconcile?: () => void;
  stationTab: StationTab;
  onStationTab: (tab: StationTab) => void;
}) {
  const { session } = useAuth();
  const owner = isOwner(session);
  const catalog = useCatalog();
  const showFleet = !owner || catalog.stations.length > 1;
  const soleStation = owner && catalog.ready && catalog.stations.length === 1;

  if (owner && !catalog.ready) {
    return (
      <div className="dash">
        <p className="dash-muted">Загрузка кабинета…</p>
      </div>
    );
  }
  if (soleStation && !stationId) {
    return (
      <div className="dash">
        <p className="dash-muted">Открываем заправку…</p>
      </div>
    );
  }
  if (stationId) {
    return (
      <StationDetailPage
        stationId={stationId}
        onBack={showFleet ? () => onOpenStation(null) : undefined}
        onSelectStation={showFleet ? (id) => onOpenStation(id) : undefined}
        onOpenAdmin={onOpenAdminStation}
        onOpenMap={onOpenMapStation}
        onOpenAdminReconcile={onOpenAdminReconcile}
        tab={soleStation ? stationTab : undefined}
        onTab={soleStation ? onStationTab : undefined}
        sectionNavExternal={soleStation}
      />
    );
  }
  return <Overview section={section} onSection={onSection} onOpenStation={onOpenStation} />;
}

function Overview({
  section,
  onSection,
  onOpenStation,
}: {
  section: DashSection;
  onSection: (section: DashSection) => void;
  onOpenStation: (id: string) => void;
}) {
  const { session } = useAuth();
  const owner = isOwner(session);
  const catalog = useCatalog();
  const { byCode } = usePublicLevels();
  const { range, historyLoading } = useViewPeriod();
  const stations = useMemo(
    () => (owner ? catalog.stations : catalog.stations.filter((row) => row.is_active)),
    [catalog.stations, owner]
  );
  const showFleet = !owner || stations.length > 1;
  const day = useSensorDay(stations.map((row) => row.id));

  const [query, setQuery] = useState("");
  const [regionFilter, setRegionFilter] = useState("all");
  const [statusFilter, setStatusFilter] = useState<StatusFilter>("all");
  const [sortBy, setSortBy] = useState<SortBy>("attention");
  const [viewMode, setViewMode] = useState<ViewMode>("list");
  const [chartMode, setChartMode] = useState<ChartMode>("remainder");
  const [pageSize, setPageSize] = useState(10);
  const [currentPage, setCurrentPage] = useState(1);

  const rows = useMemo(() => {
    return stations.map((station) => {
      const live = byCode.get(station.code) ?? null;
      const hasTanks = !!live && live.tanks.length > 0;
      const fill = hasTanks && live.fill != null ? Math.round(live.fill) : null;
      const online =
        !!live && live.tanks.some((tank) => tank.online === true && tank.remainder_liters != null);
      const spent = day.get(station.id)?.outflow ?? null;
      const inflow = day.get(station.id)?.inflow ?? 0;
      const hasJournal = day.get(station.id)?.opening != null;
      const attention = (!hasTanks ? 2 : !online ? 3 : 0) + (isLowFill(fill) ? 2 : 0);
      const gas = hasTanks ? (live?.remainder ?? null) : null;
      const cap = hasTanks ? (live?.capacity ?? 0) : 0;
      const free = gas != null && cap > 0 ? Math.max(0, cap - gas) : null;
      return {
        station,
        live,
        hasTanks,
        fill,
        online,
        spent: hasJournal ? spent : null,
        inflow,
        region: stationRegion(station),
        gas,
        cap,
        free,
        attention,
      };
    });
  }, [stations, byCode, day]);

  const totals = useMemo(() => {
    let litersSum = 0;
    let capSum = 0;
    let online = 0;
    let offline = 0;
    let noSensor = 0;
    let low = 0;
    let spent = 0;
    let spentKnown = false;
    let inflow = 0;
    for (const row of rows) {
      if (!row.hasTanks) noSensor++;
      else if (row.online) online++;
      else offline++;
      if (isLowFill(row.fill)) low++;
      capSum += row.cap;
      if (row.gas != null) litersSum += row.gas;
      if (row.spent != null) {
        spent += row.spent;
        spentKnown = true;
      }
      inflow += row.inflow;
    }
    const rowsWithReading = rows.filter((row) => row.gas != null);
    const allGasEmpty =
      rowsWithReading.length > 0 && rowsWithReading.every((row) => row.live?.gasEmpty === true);
    const avgFill =
      capSum > 0 && rowsWithReading.length > 0
        ? (gaugePercent((litersSum / capSum) * 100, allGasEmpty) ?? 0)
        : 0;
    return {
      litersSum,
      capSum,
      freeSum: Math.max(0, capSum - litersSum),
      avgFill,
      online,
      offline,
      noSensor,
      low,
      spent,
      spentKnown,
      inflow,
      all: rows.length,
      ok: online,
    };
  }, [rows]);

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    const list = rows.filter((row) => {
      if (q) {
        const hit = [row.station.name, row.station.code, row.station.address, row.region].some(
          (part) => part?.toLowerCase().includes(q)
        );
        if (!hit) return false;
      }
      if (regionFilter !== "all" && row.region !== regionFilter) return false;
      if (statusFilter === "low" && !isLowFill(row.fill)) return false;
      if (statusFilter === "offline" && !(row.hasTanks && !row.online)) return false;
      if (statusFilter === "no_sensor" && row.hasTanks) return false;
      if (statusFilter === "ok" && !row.online) return false;
      return true;
    });
    return [...list].sort((a, b) => {
      if (sortBy === "attention")
        return b.attention - a.attention || a.station.name.localeCompare(b.station.name, "ru");
      if (sortBy === "fill_asc") return (a.fill ?? 101) - (b.fill ?? 101);
      if (sortBy === "liters_desc") return (b.gas ?? -1) - (a.gas ?? -1);
      if (sortBy === "change_desc") return (b.spent ?? 0) - (a.spent ?? 0);
      return a.station.name.localeCompare(b.station.name, "ru");
    });
  }, [rows, query, regionFilter, statusFilter, sortBy]);

  const totalPages = Math.max(1, Math.ceil(filtered.length / pageSize));
  const safePage = Math.min(currentPage, totalPages);
  const paged = useMemo(() => {
    const start = (safePage - 1) * pageSize;
    return filtered.slice(start, start + pageSize);
  }, [filtered, safePage, pageSize]);

  const grouped = useMemo(() => {
    const map = new Map<string, typeof filtered>();
    for (const region of REGIONS) map.set(region, []);
    for (const row of filtered) {
      const bucket = map.get(row.region) ?? [];
      bucket.push(row);
      map.set(row.region, bucket);
    }
    return Array.from(map.entries()).filter(([, items]) => items.length > 0);
  }, [filtered]);

  const chartData = useMemo(() => {
    if (chartMode === "by_region") {
      const regs = REGIONS.filter((region) =>
        rows.some((row) => row.region === region && row.gas != null)
      );
      return {
        labels: regs.map((region) => region.replace(" р-н", "").replace("г. ", "")),
        series: [
          {
            name: "Остаток датчика",
            color: "var(--sea)",
            values: regs.map((region) =>
              rows
                .filter((row) => row.region === region)
                .reduce((sum, row) => sum + (row.gas ?? 0), 0)
            ),
          },
        ],
      };
    }
    if (chartMode === "change") {
      const top = [...rows]
        .filter((row) => row.spent != null)
        .sort((a, b) => (b.spent ?? 0) - (a.spent ?? 0))
        .slice(0, 10);
      return {
        labels: top.map((row) => shortStationName(row.station.name)),
        series: [
          {
            name: "Расход",
            color: "var(--coral)",
            values: top.map((row) => row.spent ?? 0),
          },
        ],
      };
    }
    const top = [...rows]
      .filter((row) => row.gas != null)
      .sort((a, b) => (b.gas ?? 0) - (a.gas ?? 0))
      .slice(0, 10);
    return {
      labels: top.map((row) => shortStationName(row.station.name)),
      series: [
        {
          name: "Остаток датчика",
          color: "var(--sea)",
          values: top.map((row) => row.gas ?? 0),
        },
      ],
    };
  }, [chartMode, rows]);

  const levelChart = useMemo(() => {
    const summed = range.labels.map((_, index) => {
      let sum = 0;
      let known = false;
      for (const row of rows) {
        const level = day.get(row.station.id)?.series[index];
        if (level == null) continue;
        sum += level;
        known = true;
      }
      return known ? sum : null;
    });
    const chart = chartOf(summed, range.labels);
    if (chart.labels.length > 0) return chart;
    if (!range.includesNow || !rows.some((row) => row.gas != null)) return chart;
    const nowIndex = range.indexAt(Date.now());
    const gas = rows.reduce((sum, row) => sum + (row.gas ?? 0), 0);
    return {
      labels: [range.labels[nowIndex] ?? range.labels[range.labels.length - 1] ?? "сейчас"],
      values: [gas],
    };
  }, [rows, day, range]);

  function pickFilter(next: StatusFilter) {
    setStatusFilter(next);
    setCurrentPage(1);
    if (showFleet) onSection("stations");
  }

  const sections = cabinetSections(showFleet);
  const active = sections.some((item) => item.id === section) ? section : "summary";

  return (
    <div className="dash">
      <nav className="dash-section-nav admin-nav" aria-label="Разделы кабинета">
        {sections.map((item) => (
          <button
            key={item.id}
            type="button"
            className={active === item.id ? "active" : ""}
            aria-current={active === item.id ? "page" : undefined}
            onClick={() => onSection(item.id)}
          >
            <span className="admin-nav-label">{item.label}</span>
            <small>{item.note}</small>
          </button>
        ))}
      </nav>
      {active === "summary" ? (
      <>
      <header className="dash-hero">
        <div>
          <p className="kicker">
            {owner ? "Кабинет владельца АГЗС" : "Внутренний диспетчерский контур"}
          </p>
          <h2>
            {owner
              ? showFleet
                ? `Мои заправки (${totals.all})`
                : (stations[0]?.name ?? "Кабинет")
              : `Контроль сети АГЗС по датчикам (${totals.all})`}
          </h2>
        </div>
        <PeriodSwitch />
      </header>

      <div className="dash-kpis">
        <div
          className={`dash-kpi${statusFilter === "all" ? " active-kpi" : ""}`}
          onClick={() => pickFilter("all")}
          style={{ cursor: "pointer" }}
        >
          <span>Газ в резервуарах</span>
          <strong>{liters(totals.litersSum)}</strong>
          <em>
            из {liters(totals.capSum)} ({totals.avgFill}% · своб. {liters(totals.freeSum)})
          </em>
        </div>
        <div
          className={`dash-kpi${statusFilter === "ok" ? " active-kpi" : ""}`}
          onClick={() => pickFilter("ok")}
          style={{ cursor: "pointer" }}
        >
          <span>Датчик на связи</span>
          <strong>{totals.online}</strong>
          <em>актуальная телеметрия из {totals.all} АГЗС</em>
        </div>
        <div
          className={`dash-kpi${statusFilter === "low" ? " active-kpi" : ""}`}
          onClick={() => pickFilter("low")}
          style={{ cursor: "pointer" }}
        >
          <span>Мало газа (&lt; {LOW_FILL_PERCENT}%)</span>
          <strong className={totals.low > 0 ? "text-danger" : ""}>{totals.low}</strong>
          <em>приоритет на подвоз топлива</em>
        </div>
        <div
          className={`dash-kpi${statusFilter === "offline" ? " active-kpi" : ""}`}
          onClick={() => pickFilter("offline")}
          style={{ cursor: "pointer" }}
        >
          <span>Нет связи с датчиком</span>
          <strong className={totals.offline ? "text-danger" : ""}>{totals.offline}</strong>
          <em>без датчика: {totals.noSensor} АГЗС</em>
        </div>
        <div className="dash-kpi">
          <span>{range.inflowTitle}</span>
          <strong>{totals.inflow > 0 ? liters(totals.inflow) : "—"}</strong>
          <em>
            {totals.inflow > 0
              ? "рост уровня плюс отпуск колонки за это время"
              : "появится, когда уровень вырастет"}
          </em>
        </div>
        <div className="dash-kpi">
          <span>{range.expenseTitle}</span>
          <strong>{totals.spentKnown ? liters(totals.spent) : "—"}</strong>
          <em>на сколько уровень ниже первого замера за срок</em>
        </div>
      </div>

      <div className="dash-charts">
        <section className="dash-card">
          <h3>{range.chartTitle}</h3>
          <p className="dash-muted">
            {totals.inflow > 0 ? (
              <>Приход {liters(totals.inflow)} — рост уровня с учётом колонки. </>
            ) : null}
            Линия — газ, который уже был, по замерам датчика.
          </p>
          {historyLoading && levelChart.labels.length === 0 ? (
            <p className="dash-muted">Загрузка замеров…</p>
          ) : levelChart.labels.length === 0 ? (
            <p className="dash-muted">Замера датчика за этот срок ещё нет.</p>
          ) : (
            <LineChart
              labels={levelChart.labels}
              series={[{ name: "Остаток", color: "var(--sea)", values: levelChart.values }]}
            />
          )}
        </section>
      </div>
      </>
      ) : null}

      {active === "compare" ? (
      <div className="dash-charts">
        <div className="dash-section-tools">
          <PeriodSwitch />
        </div>
        <section className="dash-card">
          <div className="card-head-inline">
            <h3>Сравнение АГЗС</h3>
            <div className="mini-tabs">
              <button
                type="button"
                className={chartMode === "remainder" ? "active" : ""}
                onClick={() => setChartMode("remainder")}
              >
                Остаток
              </button>
              <button
                type="button"
                className={chartMode === "change" ? "active" : ""}
                onClick={() => setChartMode("change")}
              >
                Расход
              </button>
              <button
                type="button"
                className={chartMode === "by_region" ? "active" : ""}
                onClick={() => setChartMode("by_region")}
              >
                По районам
              </button>
            </div>
          </div>
          {chartData.labels.length === 0 ? (
            <p className="dash-muted">
              {chartMode === "change"
                ? "Расхода нет: уровень не падал."
                : "На диаграмме появятся станции, у которых есть замер датчика."}
            </p>
          ) : (
            <BarChart labels={chartData.labels} series={chartData.series} />
          )}
        </section>
      </div>
      ) : null}

      {active === "stations" ? (
      <section className="dash-section">
        <div className="st-nav-toolbar">
          <div className="st-nav-top">
            <h3>
              Навигатор АГЗС{" "}
              <span className="dash-muted">
                (показано {filtered.length} из {totals.all})
              </span>
            </h3>
            <div className="st-view-controls">
              <PeriodSwitch />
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
                <button
                  type="button"
                  className={viewMode === "regions" ? "active" : ""}
                  onClick={() => setViewMode("regions")}
                >
                  По районам
                </button>
              </div>
            </div>
          </div>

          <div className="st-filter-bar">
            <input
              type="search"
              className="st-search-input"
              value={query}
              placeholder="Поиск АГЗС по названию, коду, адресу или району…"
              onChange={(event) => {
                setQuery(event.target.value);
                setCurrentPage(1);
              }}
            />
            <select
              className="st-select"
              value={regionFilter}
              aria-label="Район"
              onChange={(event) => {
                setRegionFilter(event.target.value);
                setCurrentPage(1);
              }}
            >
              <option value="all">Все районы ({totals.all})</option>
              {REGIONS.map((region) => {
                const count = rows.filter((row) => row.region === region).length;
                if (!count) return null;
                return (
                  <option key={region} value={region}>
                    {region} ({count})
                  </option>
                );
              })}
            </select>
            <select
              className="st-select"
              value={statusFilter}
              aria-label="Статус"
              onChange={(event) => pickFilter(event.target.value as StatusFilter)}
            >
              <option value="all">Все АГЗС ({totals.all})</option>
              <option value="low">
                Мало газа &lt; {LOW_FILL_PERCENT}% ({totals.low})
              </option>
              <option value="offline">Нет связи ({totals.offline})</option>
              <option value="no_sensor">Без датчика ({totals.noSensor})</option>
              <option value="ok">На связи ({totals.ok})</option>
            </select>
            <select
              className="st-select"
              value={sortBy}
              aria-label="Сортировка"
              onChange={(event) => setSortBy(event.target.value as SortBy)}
            >
              <option value="attention">Сначала без связи и мало газа</option>
              <option value="fill_asc">По остатку % (сначала мало)</option>
              <option value="liters_desc">По объёму газа (сначала больше л)</option>
              <option value="change_desc">По расходу за выбранный срок</option>
              <option value="name_asc">По алфавиту (А–Я)</option>
            </select>
            {viewMode !== "regions" ? (
              <select
                className="st-select"
                value={pageSize}
                aria-label="Показывать по"
                onChange={(event) => {
                  setPageSize(Number(event.target.value));
                  setCurrentPage(1);
                }}
              >
                <option value={8}>По 8 на стр.</option>
                <option value={10}>По 10 на стр.</option>
                <option value={20}>По 20 на стр.</option>
                <option value={100}>Все ({filtered.length})</option>
              </select>
            ) : null}
            {query || regionFilter !== "all" || statusFilter !== "all" ? (
              <button
                type="button"
                className="btn secondary small"
                onClick={() => {
                  setQuery("");
                  setRegionFilter("all");
                  setStatusFilter("all");
                  setCurrentPage(1);
                }}
              >
                Сбросить фильтры
              </button>
            ) : null}
          </div>
        </div>

        {catalog.error ? <p className="tank-error">{catalog.error}</p> : null}
        {!catalog.ready ? <p className="dash-muted">Загрузка станций…</p> : null}
        {catalog.ready && filtered.length === 0 ? (
          <div className="empty">
            <strong>По заданным условиям АГЗС не найдены</strong>
            <p>Измените поиск или сбросьте фильтр района и статуса.</p>
          </div>
        ) : viewMode === "list" ? (
          <ul className="st-list">
            {paged.map((row) => (
              <StationListRow
                key={row.station.id}
                {...row}
                spentCaption={range.spentCaption}
                onOpen={() => onOpenStation(row.station.id)}
              />
            ))}
          </ul>
        ) : viewMode === "grid" ? (
          <div className="st-card-grid">
            {paged.map((row) => (
              <article
                key={row.station.id}
                className="dash-card st-grid-card"
                onClick={() => onOpenStation(row.station.id)}
              >
                <div className="st-grid-card-head">
                  <div>
                    <span className="badge">{row.region}</span>
                    <h4>{row.station.name}</h4>
                    <span className="dash-muted">
                      {row.station.code} · {row.station.address || "адрес не указан"}
                    </span>
                  </div>
                  <strong className={`st-grid-pct${isLowFill(row.fill) ? " text-danger" : ""}`}>
                    {row.fill == null ? "—" : `${row.fill}%`}
                  </strong>
                </div>
                <div className="fill-bar" style={{ margin: "10px 0 6px" }}>
                  <i
                    style={{
                      width: `${row.fill ?? 0}%`,
                      background: isLowFill(row.fill) ? "var(--coral)" : "var(--sea)",
                    }}
                  />
                </div>
                <div className="st-grid-metrics">
                  <div>
                    <span>Факт / ёмкость</span>
                    <strong>
                      {row.gas == null ? "замера нет" : liters(row.gas)} / {liters(row.cap)}
                    </strong>
                  </div>
                  <div>
                    <span>Свободный объём</span>
                    <strong>{row.free == null ? "—" : liters(row.free)}</strong>
                  </div>
                  <div>
                    <span>{range.spentCaption}</span>
                    <strong>{row.spent == null ? "—" : liters(row.spent)}</strong>
                  </div>
                  <div>
                    <span>Резервуаров / Замер</span>
                    <strong>
                      {row.live?.tanks.length ?? 0} шт. ·{" "}
                      {row.live?.measuredAt ? dateTime(row.live.measuredAt) : "нет"}
                    </strong>
                  </div>
                </div>
                <div className="st-grid-footer">
                  {row.hasTanks && row.live ? (
                    <SensorStatusBadge level={row.live} />
                  ) : (
                    <span className="badge warn">датчик не подключён</span>
                  )}
                </div>
              </article>
            ))}
          </div>
        ) : (
          <div className="st-regions-group">
            {grouped.map(([region, items]) => (
              <div key={region} className="region-group-block">
                <header className="region-group-head">
                  <h4>{region}</h4>
                  <span>
                    {items.length} АГЗС · остаток{" "}
                    {liters(items.reduce((sum, row) => sum + (row.gas ?? 0), 0))} из{" "}
                    {liters(items.reduce((sum, row) => sum + row.cap, 0))}
                  </span>
                </header>
                <ul className="st-list">
                  {items.map((row) => (
                    <StationListRow
                      key={row.station.id}
                      {...row}
                      spentCaption={range.spentCaption}
                      onOpen={() => onOpenStation(row.station.id)}
                    />
                  ))}
                </ul>
              </div>
            ))}
          </div>
        )}

        {viewMode !== "regions" && totalPages > 1 ? (
          <div className="pagination-bar">
            <span className="dash-muted">
              Страница {safePage} из {totalPages} ({filtered.length} АГЗС)
            </span>
            <div className="pagination-buttons">
              <button
                type="button"
                className="btn secondary small"
                disabled={safePage <= 1}
                onClick={() => setCurrentPage((page) => Math.max(1, page - 1))}
              >
                ← Пред.
              </button>
              {Array.from({ length: totalPages }, (_, index) => index + 1).map((page) => (
                <button
                  key={page}
                  type="button"
                  className={`btn small${page === safePage ? "" : " secondary"}`}
                  onClick={() => setCurrentPage(page)}
                >
                  {page}
                </button>
              ))}
              <button
                type="button"
                className="btn secondary small"
                disabled={safePage >= totalPages}
                onClick={() => setCurrentPage((page) => Math.min(totalPages, page + 1))}
              >
                След. →
              </button>
            </div>
          </div>
        ) : null}
      </section>
      ) : null}

    </div>
  );
}
