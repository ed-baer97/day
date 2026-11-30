import { useEffect, useMemo, useState } from "react";
import {
  api,
  type ColumnsMode,
  type DispenseReading,
  type ShiftDetail,
  type ShiftRecord,
  type TankDevice,
  type TankIngestState,
} from "../api/client";
import { isAdmin, isOwner } from "../access";
import { useAuth } from "../auth";
import { messageOf, useCatalog } from "../catalog";
import {
  dateTime,
  eventTypeLabel,
  liters,
  severityLabel,
  signedLiters,
  stationRegion,
  tenge,
} from "../format";
import {
  gaugePercent,
  isLowFill,
  SensorStatusBadge,
  tankSensorBadge,
  tankSensorLabel,
  usePublicLevels,
  useSensorDay,
  useViewPeriod,
} from "../liveLevels";
import { freeVolumeLiters, SAFE_FILL_PERCENT, safeRefillLiters } from "../policy";
import {
  columnDispenseReport,
  isColumnReportStation,
  stationColumnCount,
} from "../columnReport";
import { chartOf } from "../sensorDay";
import type { DiscrepancyEvent } from "../types";
import { LineChart } from "./Charts";
import ColumnReportCard from "./ColumnReportCard";
import LevelChangesToday from "./LevelChangesToday";
import PeriodSwitch from "./PeriodSwitch";
import ShiftReportView from "./ShiftReportView";
import StationCashiersCard from "./StationCashiersCard";
import { useToast } from "./Toast";
import type { StationTab } from "../layout/sections";
import { DrawerClose, MenuButton, useDrawer } from "../layout/menu";

type DetailTab = StationTab;

export default function StationDetailPage({
  stationId,
  onBack,
  onSelectStation,
  onOpenAdmin,
  onOpenMap,
  onOpenAdminReconcile,
  tab: tabProp,
  onTab,
  sectionNavExternal = false,
}: {
  stationId: string;
  onBack?: () => void;
  onSelectStation?: (id: string) => void;
  onOpenAdmin?: (id: string) => void;
  onOpenMap?: (id: string) => void;
  onOpenAdminReconcile?: () => void;
  tab?: DetailTab;
  onTab?: (tab: DetailTab) => void;
  sectionNavExternal?: boolean;
}) {
  const { session } = useAuth();
  const toast = useToast();
  const [menuOpen, setMenuOpen] = useDrawer();
  const canManage = isAdmin(session);
  const owner = isOwner(session);
  const canSeeStaffAndShifts = canManage || owner;
  const catalog = useCatalog();
  const { byCode } = usePublicLevels();
  const { range, historyLoading } = useViewPeriod();
  const day = useSensorDay([stationId]);
  const [localTab, setLocalTab] = useState<DetailTab>("overview");
  const tab = tabProp ?? localTab;
  const setTab = onTab ?? setLocalTab;

  const [devices, setDevices] = useState<TankDevice[]>([]);
  const [tankStates, setTankStates] = useState<Record<string, TankIngestState>>({});
  const [dispenses, setDispenses] = useState<DispenseReading[]>([]);
  const [discrepancyEvents, setDiscrepancyEvents] = useState<DiscrepancyEvent[]>([]);
  const [shifts, setShifts] = useState<ShiftRecord[]>([]);
  const [selectedShiftReport, setSelectedShiftReport] = useState<ShiftDetail | null>(null);
  const [shiftReportBusyId, setShiftReportBusyId] = useState<string | null>(null);

  const stations = owner ? catalog.stations : catalog.stations.filter((row) => row.is_active);
  const index = stations.findIndex((row) => row.id === stationId);
  const station = index >= 0 ? stations[index] : catalog.stations.find((row) => row.id === stationId);

  const sinceIso = range.start.toISOString();
  const untilIso = range.end.toISOString();

  useEffect(() => {
    setSelectedShiftReport(null);
  }, [stationId]);

  useEffect(() => {
    let alive = true;
    async function loadExtra() {
      const dispPromise = api.stationDispenses(stationId, sinceIso, 5000, untilIso).catch(() => []);
      try {
        const list = await api.tankDevices(stationId);
        if (!alive) return;
        setDevices(list);
        const states = await Promise.all(
          list.map(async (dev) => {
            try {
              const st = await api.stationTankState(stationId, dev.id);
              return [dev.id, st] as const;
            } catch {
              return null;
            }
          })
        );
        if (!alive) return;
        const map: Record<string, TankIngestState> = {};
        for (const item of states) {
          if (item) map[item[0]] = item[1];
        }
        setTankStates(map);
      } catch {
        if (!alive) return;
        setDevices([]);
        setTankStates({});
      }

      const dispRows = await dispPromise;
      if (alive) setDispenses(dispRows);

      if (canSeeStaffAndShifts) {
        api
          .stationShifts(stationId, 30)
          .then((rows) => {
            if (alive) setShifts(rows);
          })
          .catch(() => {
            if (alive) setShifts([]);
          });
      }

      if (canManage) {
        try {
          const evs = await api.events(stationId, false);
          if (alive) setDiscrepancyEvents(evs);
        } catch {
          if (alive) setDiscrepancyEvents([]);
        }
      }
    }
    void loadExtra();
    const timer = window.setInterval(() => void loadExtra(), 8000);
    return () => {
      alive = false;
      window.clearInterval(timer);
    };
  }, [stationId, canManage, canSeeStaffAndShifts, sinceIso, untilIso]);

  const live = station ? (byCode.get(station.code) ?? null) : null;
  const hasTanks = !!live && live.tanks.length > 0;
  const series = station ? day.get(station.id) : undefined;
  const fillPct = hasTanks && live?.fill != null ? Math.max(0, Math.min(100, live.fill)) : 0;
  const showColumns = station ? isColumnReportStation(station) : false;
  const colCount = station ? stationColumnCount(station) : 2;
  const colMode = station?.columns_mode;

  const columnReport = useMemo(() => {
    if (!showColumns) return null;
    const sensorOutflowLiters = series?.opening != null ? series.outflow : null;
    const tankCapacity = devices.reduce((sum, device) => sum + (device.capacity_liters || 0), 0);
    return columnDispenseReport(range, dispenses, {
      columnCount: colCount,
      mode: colMode,
      sensorOutflowLiters,
      capacityLiters: tankCapacity > 0 ? tankCapacity : null,
    });
  }, [showColumns, series, devices, range, dispenses, colCount, colMode]);

  if (!station) {
    return (
      <div className="dash">
        {onBack ? (
          <button type="button" className="btn secondary small" onClick={onBack}>
            ← Все АГЗС
          </button>
        ) : null}
        <p className="empty">АГЗС не найдена</p>
      </div>
    );
  }

  const prev = index > 0 ? stations[index - 1] : stations[stations.length - 1];
  const next = index >= 0 && index < stations.length - 1 ? stations[index + 1] : stations[0];
  const levelChart = chartOf(series?.series ?? [], series?.labels ?? range.labels);
  const hasDay = series?.opening != null;
  const freeLiters =
    hasTanks && live ? freeVolumeLiters(live.capacity, live.remainder) : null;
  const safeRefill =
    hasTanks && live ? safeRefillLiters(live.capacity, live.remainder) : null;
  const onlineTanksCount = live?.tanks.filter((t) => t.online && t.remainder_liters != null).length ?? 0;
  const totalTanksCount = live?.tanks.length ?? devices.length;
  const savedColumnsMode: ColumnsMode =
    station.columns_mode === "none" ||
    station.columns_mode === "virtual" ||
    station.columns_mode === "edge"
      ? station.columns_mode
      : showColumns
        ? "virtual"
        : "none";
  const isEdgeMode = savedColumnsMode === "edge";
  const dispensedLiters = showColumns && columnReport ? columnReport.total : null;
  const sensorSpent = hasDay && series ? series.outflow : null;
  const expenseLiters = dispensedLiters != null ? dispensedLiters : sensorSpent;
  const tankRows =
    devices.length > 0
      ? devices
      : (live?.tanks ?? []).map((t) => ({
          id: t.code,
          station_id: station.id,
          code: t.code,
          capacity_liters: t.capacity_liters,
          ingest_token: null,
          level_path: "",
          shelly: null,
        }));

  const stationSections = (
    <>
      <button
        type="button"
        className={tab === "overview" ? "active" : ""}
        aria-current={tab === "overview" ? "page" : undefined}
        onClick={() => setTab("overview")}
      >
        <span className="admin-nav-label">Аналитика</span>
        <small>График и паспорт</small>
      </button>
      <button
        type="button"
        className={tab === "pumps" ? "active" : ""}
        aria-current={tab === "pumps" ? "page" : undefined}
        onClick={() => setTab("pumps")}
      >
        <span className="admin-nav-label">
          Колонки
          {showColumns ? <em>{columnReport?.columnCount ?? colCount}</em> : null}
        </span>
        <small>Отпуск по ТРК</small>
      </button>
      <button
        type="button"
        className={tab === "tanks" ? "active" : ""}
        aria-current={tab === "tanks" ? "page" : undefined}
        onClick={() => setTab("tanks")}
      >
        <span className="admin-nav-label">
          Резервуары
          <em>{totalTanksCount}</em>
        </span>
        <small>Датчики и уровень</small>
      </button>
      <button
        type="button"
        className={tab === "history" ? "active" : ""}
        aria-current={tab === "history" ? "page" : undefined}
        onClick={() => setTab("history")}
      >
        <span className="admin-nav-label">
          Журнал
          {discrepancyEvents.length > 0 ? <em>{discrepancyEvents.length}</em> : null}
        </span>
        <small>Замеры и сверка</small>
      </button>
      {canSeeStaffAndShifts ? (
        <button
          type="button"
          className={tab === "staff" ? "active" : ""}
          aria-current={tab === "staff" ? "page" : undefined}
          onClick={() => setTab("staff")}
        >
          <span className="admin-nav-label">
            Смены
            {shifts.length > 0 ? <em>{shifts.length}</em> : null}
          </span>
          <small>Кассиры и отчёты</small>
        </button>
      ) : null}
    </>
  );

  return (
    <div className="dash">
      <nav className="station-tab-nav admin-nav" aria-label="Разделы заправки">
        {stationSections}
      </nav>
      <div className="st-detail-nav">
        <div className="st-detail-nav-main">
          {onBack && !(owner && stations.length < 2) ? (
            <button type="button" className="btn secondary small" onClick={onBack}>
              {owner ? "← Мои АГЗС" : "← Все АГЗС"}
            </button>
          ) : null}
          {onSelectStation && stations.length > 1 ? (
            <div className="st-Detail-switcher">
              <button
                type="button"
                className="btn secondary small"
                title={`Предыдущая: ${prev.name}`}
                aria-label="Предыдущая АГЗС"
                onClick={() => onSelectStation(prev.id)}
              >
                ‹
              </button>
              <select
                className="st-select"
                value={station.id}
                aria-label="Выбрать АГЗС"
                onChange={(event) => onSelectStation(event.target.value)}
              >
                {stations.map((row, idx) => {
                  const rowLive = byCode.get(row.code);
                  const rowFill =
                    rowLive && rowLive.tanks.length > 0 && rowLive.fill != null
                      ? `${Math.round(rowLive.fill)}%`
                      : "нет замера";
                  return (
                    <option key={row.id} value={row.id}>
                      {idx + 1}. {row.name} ({row.code} · {rowFill})
                    </option>
                  );
                })}
              </select>
              <button
                type="button"
                className="btn secondary small"
                title={`Следующая: ${next.name}`}
                aria-label="Следующая АГЗС"
                onClick={() => onSelectStation(next.id)}
              >
                ›
              </button>
            </div>
          ) : null}
        </div>
        <div className="st-detail-actions">
          <PeriodSwitch />
          {onOpenMap ? (
            <button type="button" className="btn secondary small" onClick={() => onOpenMap(station.id)}>
              На карте
            </button>
          ) : null}
          {onOpenAdmin ? (
            <button type="button" className="btn small" onClick={() => onOpenAdmin(station.id)}>
              Администратор
            </button>
          ) : null}
        </div>
      </div>

      <header className="st-head">
        <div>
          <p className="kicker">
            {station.code} · {stationRegion(station)} · GPS {station.lat.toFixed(4)}, {station.lon.toFixed(4)}
            {stations.length > 1 && index >= 0 ? ` · станция ${index + 1} из ${stations.length}` : ""}
          </p>
          <h2>{station.name}</h2>
          <span className="dash-muted">{station.address || "Адрес не указан"}</span>
        </div>
        <div className="st-row-badges">
          {hasTanks && live ? (
            <SensorStatusBadge level={live} />
          ) : (
            <span className="badge warn">датчик не подключён</span>
          )}
          {(series?.inflow ?? 0) > 0 ? (
            <span className="badge">приход {liters(series?.inflow ?? 0)}</span>
          ) : null}
          {dispensedLiters != null ? (
            <span className="badge">отпуск {liters(dispensedLiters)}</span>
          ) : sensorSpent != null ? (
            <span className="badge">расход {liters(sensorSpent)}</span>
          ) : null}
          {showColumns ? (
            <span className={`badge ${isEdgeMode ? "ok" : "warn"}`}>
              {isEdgeMode
                ? `ТРК edge (${colCount})`
                : columnReport?.source === "edge"
                  ? `вирт. колонки · есть наливы edge (${colCount})`
                  : `вирт. колонки (${colCount})`}
            </span>
          ) : null}
        </div>
      </header>

      <div className="dash-kpis" style={{ marginBottom: 22 }}>
        <div className="dash-kpi">
          <span>Фактический остаток</span>
          <strong className={isLowFill(hasTanks ? live?.fill : null) ? "text-danger" : ""}>
            {!hasTanks || live?.remainder == null ? "—" : liters(live.remainder)}
          </strong>
          <em>
            {!hasTanks
              ? "резервуар не добавлен"
              : `из ${liters(live?.capacity ?? 0)} (${live?.fill == null ? "—" : `${Math.round(live.fill)}%`})`}
          </em>
        </div>
        <div className="dash-kpi">
          <span>Свободная ёмкость</span>
          <strong>{freeLiters == null ? "—" : liters(freeLiters)}</strong>
          <em>
            {safeRefill != null
              ? `рекомендуемый слив до ${SAFE_FILL_PERCENT}%: ${liters(safeRefill)}`
              : "доступный объём под слив"}
          </em>
        </div>
        <div className="dash-kpi">
          <span>{range.inflowTitle}</span>
          <strong>{(series?.inflow ?? 0) > 0 ? liters(series?.inflow ?? 0) : "—"}</strong>
          <em>
            {(series?.inflow ?? 0) > 0
              ? "рост уровня плюс отпуск колонки за это время"
              : "появится, когда уровень вырастет"}
          </em>
        </div>
        <div className="dash-kpi">
          <span>{dispensedLiters != null ? range.expenseTitle.replace("Расход", "Отпуск") : range.expenseTitle}</span>
          <strong>{expenseLiters != null ? liters(expenseLiters) : "—"}</strong>
          <em>
            {dispensedLiters != null
              ? "по наливам колонок"
              : hasDay && series?.opening != null
                ? `старт периода: ${liters(series.opening)}`
                : "по замерам датчика"}
          </em>
        </div>
        <div className="dash-kpi">
          <span>Резервуары и связь</span>
          <strong>
            {onlineTanksCount} / {totalTanksCount}
          </strong>
          <em>
            {hasTanks && live?.measuredAt
              ? `замер ${dateTime(live.measuredAt)}`
              : "ожидание телеметрии"}
          </em>
        </div>
      </div>

      <div className={`admin-shell${sectionNavExternal ? " station-tabs-external" : ""}${menuOpen ? " menu-open" : ""}`}>
        {sectionNavExternal ? null : (
          <MenuButton pressed={menuOpen} onClick={() => setMenuOpen((open) => !open)} />
        )}
        {menuOpen && !sectionNavExternal ? (
          <button type="button" className="drawer-backdrop" aria-label="Закрыть меню" onClick={() => setMenuOpen(false)} />
        ) : null}
        <nav className="admin-nav station-page-nav drawer-nav" aria-label="Разделы заправки" onClick={() => setMenuOpen(false)}>
          <div className="drawer-head">
            <p className="kicker">Заправка</p>
            <DrawerClose onClick={() => setMenuOpen(false)} />
          </div>
          {stationSections}
        </nav>
        <div className="admin-main">

      {tab === "overview" ? (
        <>
          <div className="st-grid" style={{ marginBottom: 18 }}>
            <section className="dash-card">
              <h3>{range.chartTitle}</h3>
              <p className="dash-muted">
                {(series?.inflow ?? 0) > 0 ? (
                  <>Приход {liters(series?.inflow ?? 0)} — рост уровня с учётом колонки. </>
                ) : null}
                На линии газ, который уже был в резервуаре.
                {sensorSpent != null ? ` Уход по датчику ${liters(sensorSpent)}.` : ""}
                {dispensedLiters != null ? ` Отпуск колонками ${liters(dispensedLiters)}.` : ""}
              </p>
              {historyLoading && levelChart.labels.length === 0 ? (
                <p className="dash-muted">Загрузка замеров…</p>
              ) : levelChart.labels.length > 0 ? (
                <LineChart
                  labels={levelChart.labels}
                  series={[{ name: "Остаток", color: "var(--sea)", values: levelChart.values }]}
                />
              ) : (
                <p className="dash-muted">
                  {range.includesNow && hasTanks && live?.remainder != null
                    ? `Сейчас в резервуаре ${liters(live.remainder)}. Смен уровня за этот срок не было.`
                    : "Замера датчика за этот срок ещё нет."}
                </p>
              )}
            </section>

            <section className="dash-card">
              <h3>Цифровой уровень резервуара</h3>
              <div className="gauge">
                <div className="gauge-bar">
                  <i
                    style={{
                      height: `${fillPct}%`,
                      background: isLowFill(hasTanks ? live?.fill : null)
                        ? "var(--coral)"
                        : "linear-gradient(0deg, var(--sea-2, var(--sea)), var(--sea))",
                    }}
                  />
                </div>
                <div className="gauge-meta">
                  <strong>{hasTanks && live?.fill == null ? "—" : `${Math.round(fillPct)}%`}</strong>
                  <span>
                    {!hasTanks || live?.remainder == null
                      ? "замера ещё нет"
                      : `${liters(live.remainder)} из ${liters(live.capacity)}`}
                  </span>
                  {freeLiters != null ? (
                    <span className="dash-muted">Свободно под слив: {liters(freeLiters)}</span>
                  ) : null}
                  {hasTanks && live
                    ? live.tanks.map((item) => (
                        <span key={item.code}>
                          резервуар {item.code} ·{" "}
                          <span className={`badge ${tankSensorBadge(item)}`}>
                            {tankSensorLabel(item)}
                          </span>
                          {" · "}
                          {item.remainder_liters == null
                            ? "замера нет"
                            : `${liters(item.remainder_liters)} из ${liters(item.capacity_liters)}`}
                        </span>
                      ))
                    : null}
                  <span className="dash-muted">
                    {hasTanks && live?.measuredAt ? `Замер: ${dateTime(live.measuredAt)}` : "замера нет"}
                  </span>
                </div>
              </div>
            </section>
          </div>

          <section className="dash-card" style={{ marginBottom: 18 }}>
            <h3>Сводный паспорт резервуаров и сверка остатков</h3>
            {devices.length === 0 && (!live || live.tanks.length === 0) ? (
              <p className="empty">К этой АГЗС ещё не подключены резервуары.</p>
            ) : (
              <div className="dash-table-wrap">
                <table className="dash-table">
                  <thead>
                    <tr>
                      <th>Код</th>
                      <th>Связь / Shelly</th>
                      <th>Уровень %</th>
                      <th>Факт (датчик)</th>
                      <th>Ёмкость / Свободно</th>
                      <th>Напряжение / Замер</th>
                    </tr>
                  </thead>
                  <tbody>
                    {tankRows.map((dev) => {
                      const pubTank = live?.tanks.find((t) => t.code === dev.code);
                      const st = tankStates[dev.id];
                      const rem = pubTank?.remainder_liters ?? st?.actual_remainder_liters ?? null;
                      const pct = gaugePercent(
                        pubTank?.fill_percent ??
                          (rem != null && dev.capacity_liters > 0
                            ? (rem / dev.capacity_liters) * 100
                            : null),
                        live?.gasEmpty ?? false,
                      );
                      const free =
                        rem != null ? Math.max(0, dev.capacity_liters - rem) : null;
                      return (
                        <tr key={dev.id}>
                          <td>
                            <strong>{dev.code}</strong>
                          </td>
                          <td>
                            {pubTank ? (
                              <span className={`badge ${tankSensorBadge(pubTank)}`}>
                                {tankSensorLabel(pubTank)}
                              </span>
                            ) : (
                              <span className="badge warn">ожидание</span>
                            )}
                            {dev.shelly ? (
                              <div className="dash-muted">Shelly {dev.shelly.host}</div>
                            ) : null}
                          </td>
                          <td>
                            <strong className={isLowFill(pct) ? "text-danger" : ""}>
                              {pct == null ? "—" : `${pct}%`}
                            </strong>
                          </td>
                          <td>
                            <strong>{rem == null ? "замера нет" : liters(rem)}</strong>
                          </td>
                          <td>
                            <div>{liters(dev.capacity_liters)}</div>
                            <div className="dash-muted">
                              своб. {free == null ? "—" : liters(free)}
                            </div>
                          </td>
                          <td>
                            <div>
                              {st?.last_volts != null
                                ? `${st.last_volts.toFixed(2)} В`
                                : dev.shelly?.volts != null
                                  ? `${dev.shelly.volts.toFixed(2)} В`
                                  : "—"}
                              {st?.calibrated ? " (калибр.)" : ""}
                            </div>
                            <div className="dash-muted">
                              {pubTank?.measured_at
                                ? dateTime(pubTank.measured_at)
                                : st?.last_measured_at
                                  ? dateTime(st.last_measured_at)
                                  : "нет замера"}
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
        </>
      ) : null}

      {tab === "pumps" ? (
        showColumns && columnReport ? (
          <ColumnReportCard
            range={range}
            loading={historyLoading}
            outflow={hasDay && series ? series.outflow : 0}
            dispenses={dispenses}
            report={columnReport}
            columnsMode={savedColumnsMode}
            onConfigureColumns={onOpenAdmin ? () => onOpenAdmin(station.id) : undefined}
          />
        ) : (
          <section className="dash-card">
            <div className="card-head-inline">
              <h3>Колонки</h3>
              {onOpenAdmin ? (
                <button
                  type="button"
                  className="btn secondary small"
                  onClick={() => onOpenAdmin(station.id)}
                >
                  Настроить колонки в админке →
                </button>
              ) : null}
            </div>
            <p className="dash-muted">
              Колонки для этой АГЗС не подключены. Можно включить виртуальные колонки или приём
              реальных наливов station-edge в карточке станции.
            </p>
          </section>
        )
      ) : null}

      {tab === "tanks" ? (
        <>
          <section className="dash-section">
            <h3>Состояние резервуаров ({live?.tanks.length ?? 0})</h3>
            {!hasTanks || !live ? (
              <p className="empty">
                {canManage
                  ? "К этой АГЗС ещё не подключён резервуар. Настройте его в кабинете администратора."
                  : "К этой АГЗС ещё не подключён резервуар."}
              </p>
            ) : (
              <div className="st-card-grid">
                {live.tanks.map((tank) => {
                  const shownFill = gaugePercent(tank.fill_percent, live.gasEmpty);
                  const width = shownFill ?? 0;
                  const free =
                    tank.remainder_liters != null
                      ? Math.max(0, tank.capacity_liters - tank.remainder_liters)
                      : null;
                  const dev = devices.find((d) => d.code === tank.code);
                  const st = dev ? tankStates[dev.id] : undefined;
                  return (
                    <article
                      className={`dash-card${tank.online ? "" : " level-tank-stale"}`}
                      key={tank.code}
                    >
                      <div className="st-grid-card-head">
                        <div>
                          <span className={`badge ${tankSensorBadge(tank)}`}>
                            {tankSensorLabel(tank)}
                          </span>
                          <h4>Резервуар {tank.code}</h4>
                        </div>
                        <strong
                          className={`st-grid-pct${isLowFill(shownFill) ? " text-danger" : ""}`}
                        >
                          {shownFill == null ? "—" : `${shownFill}%`}
                        </strong>
                      </div>
                      <div className="public-track" aria-hidden="true">
                        <i style={{ width: `${width}%` }} />
                      </div>
                      <div className="st-grid-metrics">
                        <div>
                          <span>Фактический остаток</span>
                          <strong>
                            {tank.remainder_liters == null
                              ? "замера нет"
                              : liters(tank.remainder_liters)}
                          </strong>
                        </div>
                        <div>
                          <span>Полная ёмкость</span>
                          <strong>{liters(tank.capacity_liters)}</strong>
                        </div>
                        <div>
                          <span>Свободный объём</span>
                          <strong>{free == null ? "—" : liters(free)}</strong>
                        </div>
                        <div>
                          <span>Время замера</span>
                          <strong>
                            {tank.measured_at ? dateTime(tank.measured_at) : "ожидание"}
                          </strong>
                        </div>
                        {st ? (
                          <div>
                            <span>Напряжение / Калибровка</span>
                            <strong>
                              {st?.last_volts == null ? "—" : `${st.last_volts.toFixed(2)} В`}
                              {st?.calibrated && st.cal_low_volts != null && st.cal_high_volts != null
                                ? ` (${st.cal_low_volts} В${
                                    st.cal_low_percent != null ? ` = ${st.cal_low_percent}%` : ""
                                  } … ${st.cal_high_volts} В${
                                    st.cal_high_percent != null ? ` = ${st.cal_high_percent}%` : ""
                                  })`
                                : ""}
                            </strong>
                          </div>
                        ) : null}
                      </div>
                    </article>
                  );
                })}
              </div>
            )}
          </section>
          {canManage ? (
            <section className="dash-card">
              <div className="card-head-inline">
                <div>
                  <h3 style={{ margin: 0 }}>Настройка оборудования и токены датчиков</h3>
                  <p className="dash-muted" style={{ margin: "6px 0 0" }}>
                    Добавление и удаление резервуаров, подключение Shelly, калибровка вольтметра,
                    ручной ввод остатка и перевыпуск X-Device-Token выполняются в кабинете
                    администратора.
                  </p>
                </div>
                {onOpenAdmin ? (
                  <button
                    type="button"
                    className="btn small"
                    onClick={() => onOpenAdmin(station.id)}
                  >
                    Настроить АГЗС и датчики →
                  </button>
                ) : null}
              </div>
            </section>
          ) : (
            <section className="dash-card">
              <h3 style={{ marginTop: 0 }}>Обслуживание датчиков и телеметрии</h3>
              <p className="dash-muted" style={{ marginBottom: 0 }}>
                Карточки резервуаров работают в режиме только для чтения. Добавление резервуаров,
                настройку Shelly, калибровку и токены доступа выполняет администратор платформы.
              </p>
            </section>
          )}
        </>
      ) : null}

      {tab === "history" ? (
        <>
          <section className="dash-card" style={{ marginBottom: 16 }}>
            <LevelChangesToday stationId={station.id} />
          </section>

          <section className="dash-card">
            <div className="card-head-inline">
              <h3>События сверки и инциденты ({discrepancyEvents.length})</h3>
              {onOpenAdminReconcile ? (
                <button
                  type="button"
                  className="btn secondary small"
                  onClick={onOpenAdminReconcile}
                >
                  Сверка и закрытие в админке →
                </button>
              ) : null}
            </div>
            {discrepancyEvents.length === 0 ? (
              <p className="dash-muted">
                Расхождений книжного баланса по данной АГЗС не зафиксировано.
              </p>
            ) : (
              <div className="dash-table-wrap">
                <table className="dash-table">
                  <thead>
                    <tr>
                      <th>Время</th>
                      <th>Источник / Тип</th>
                      <th>Уровень важности</th>
                      <th>Описание события</th>
                      <th>Статус</th>
                    </tr>
                  </thead>
                  <tbody>
                    {discrepancyEvents.map((ev) => (
                      <tr key={ev.id}>
                        <td>{dateTime(ev.detected_at)}</td>
                        <td>
                          <strong>Сверка резервуара</strong>
                          <div className="dash-muted">{eventTypeLabel(ev.event_type)}</div>
                        </td>
                        <td>
                          <span
                            className={`badge ${ev.severity === "critical" ? "danger" : "warn"}`}
                          >
                            {severityLabel(ev.severity)}
                          </span>
                        </td>
                        <td>
                          <strong>{ev.title}</strong>
                          {ev.description ? (
                            <div className="dash-muted">{ev.description}</div>
                          ) : null}
                        </td>
                        <td>
                          <span className={`badge ${ev.is_resolved ? "ok" : "warn"}`}>
                            {ev.is_resolved ? "решено" : "открыто"}
                          </span>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </section>
        </>
      ) : null}

      {tab === "staff" && canSeeStaffAndShifts ? (
        <div className="admin-workspace">
          <StationCashiersCard stationId={station.id} canManage={owner} />

          {selectedShiftReport ? (
            <ShiftReportView
              report={selectedShiftReport}
              stationName={station.name}
              stationCode={station.code}
              onClose={() => setSelectedShiftReport(null)}
            />
          ) : null}

          <section className="dash-card">
            <div className="card-head-inline" style={{ marginBottom: 10 }}>
              <div>
                <h3 style={{ margin: 0 }}>Кассовые смены АГЗС ({shifts.length})</h3>
                <p className="dash-muted" style={{ margin: "4px 0 0" }}>
                  Смены открывает и закрывает кассир станции. Нажмите на любую смену для просмотра
                  отчёта.
                </p>
              </div>
            </div>
            {shifts.length === 0 ? (
              <p className="dash-muted" style={{ marginBottom: 0 }}>
                По этой АГЗС ещё не открывали смен.
              </p>
            ) : (
              <div className="dash-table-wrap">
                <table className="dash-table">
                  <thead>
                    <tr>
                      <th>Статус</th>
                      <th>Открыта / Закрыта</th>
                      <th>Кассир</th>
                      <th>Цистерна (нач. → кон.)</th>
                      <th>Отпуск ТРК</th>
                      <th>Разница</th>
                      <th>Отчёт</th>
                    </tr>
                  </thead>
                  <tbody>
                    {shifts.map((sh) => (
                      <tr key={sh.id}>
                        <td>
                          <span className={`badge ${sh.status === "open" ? "warn" : "ok"}`}>
                            {sh.status === "open" ? "открыта" : "закрыта"}
                          </span>
                        </td>
                        <td>
                          <div>{dateTime(sh.opened_at)}</div>
                          <div className="dash-muted">
                            {sh.closed_at ? dateTime(sh.closed_at) : "в работе"}
                          </div>
                        </td>
                        <td>
                          <strong>{sh.opened_by}</strong>
                          {sh.closed_by && sh.closed_by !== sh.opened_by ? (
                            <div className="dash-muted">закр.: {sh.closed_by}</div>
                          ) : null}
                        </td>
                        <td>
                          {liters(sh.opening_tank_liters)} → {liters(sh.closing_tank_liters)}
                        </td>
                        <td>
                          <strong>
                            {sh.dispensed_liters.toLocaleString("ru-RU", {
                              minimumFractionDigits: 0,
                              maximumFractionDigits: 2,
                            })}{" "}
                            л
                          </strong>
                          <div className="dash-muted">
                            оп.: {sh.dispense_count}
                            {sh.total_amount_kzt != null ? ` · ${tenge(sh.total_amount_kzt)}` : ""}
                          </div>
                        </td>
                        <td>
                          {sh.discrepancy_liters != null ? (
                            <strong>{signedLiters(sh.discrepancy_liters)}</strong>
                          ) : (
                            <span className="dash-muted">—</span>
                          )}
                        </td>
                        <td>
                          <button
                            type="button"
                            className="btn secondary small"
                            disabled={shiftReportBusyId === sh.id}
                            onClick={async () => {
                              setShiftReportBusyId(sh.id);
                              try {
                                const detail = await api.shiftReport(station.id, sh.id);
                                setSelectedShiftReport(detail);
                              } catch (err) {
                                toast.err(messageOf(err));
                              } finally {
                                setShiftReportBusyId(null);
                              }
                            }}
                          >
                            {shiftReportBusyId === sh.id ? "Загрузка…" : "Открыть отчёт"}
                          </button>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </section>
        </div>
      ) : null}
        </div>
      </div>
    </div>
  );
}
