import { useEffect, useMemo, useRef, useState } from "react";
import { screenFor, sessionCapabilities } from "../access";
import type { CatalogStation } from "../api/client";
import Logo from "../components/Logo";
import { liters, percentLabel, stationRegion } from "../format";
import { isLowFill, type LiveLevel, SensorStatusBadge } from "../liveLevels";
import type { AppScreen } from "../route";
import type { AdminSession } from "../session";
import { MenuButton } from "./menu";

export type { AppScreen };

export interface NetworkStats {
  litersSum: number;
  capSum: number;
  freeSum: number;
  online: number;
  offline: number;
  low: number;
}

export default function Topbar({
  session,
  screen,
  stations,
  allStations,
  byCode,
  theme,
  onToggleTheme,
  onGoHomeDashboard,
  onOpenRefineriesRoot,
  onSelectPage,
  onOpenStationPage,
  onOpenAdminStation,
  onOpenAdminRoot,
  onLogout,
  menuOpen = false,
  onToggleMenu,
}: {
  session: AdminSession;
  screen: AppScreen;
  stations: CatalogStation[];
  allStations?: CatalogStation[];
  byCode: Map<string, LiveLevel>;
  theme: "light" | "dark";
  onToggleTheme: () => void;
  onGoHomeDashboard: () => void;
  onOpenRefineriesRoot?: () => void;
  onSelectPage: (page: AppScreen) => void;
  onOpenStationPage: (id: string) => void;
  onOpenAdminStation?: (id: string) => void;
  onOpenAdminRoot: () => void;
  onLogout: () => void;
  menuOpen?: boolean;
  onToggleMenu?: () => void;
}) {
  const [quickOpen, setQuickOpen] = useState(false);
  const [quickQuery, setQuickQuery] = useState("");
  const quickRef = useRef<HTMLDivElement>(null);

  const caps = sessionCapabilities(session);
  const canCashier = screenFor(session, "cashier") === "cashier";
  const canDashboard = screenFor(session, "dashboard") === "dashboard";
  const canRefineries = screenFor(session, "refineries") === "refineries";
  const canMap = screenFor(session, "map") === "map";
  const canSupply = screenFor(session, "supply") === "supply";
  const canAdmin = screenFor(session, "admin") === "admin";
  const showDashboardNav = canDashboard && !(caps.owner && stations.length < 2);
  const showNav = canCashier || showDashboardNav || canRefineries || canMap || canSupply || canAdmin;
  const adminQuickMode = canAdmin && screen === "admin" && !!onOpenAdminStation;

  useEffect(() => {
    if (!adminQuickMode) return;
    function onDocClick(event: MouseEvent) {
      if (quickRef.current && !quickRef.current.contains(event.target as Node)) {
        setQuickOpen(false);
      }
    }
    function onKeyDown(event: KeyboardEvent) {
      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "k") {
        event.preventDefault();
        setQuickOpen((prev) => !prev);
      } else if (event.key === "Escape") {
        setQuickOpen(false);
      }
    }
    document.addEventListener("mousedown", onDocClick);
    window.addEventListener("keydown", onKeyDown);
    return () => {
      document.removeEventListener("mousedown", onDocClick);
      window.removeEventListener("keydown", onKeyDown);
    };
  }, [adminQuickMode]);
  const searchableStations = adminQuickMode && allStations ? allStations : stations;

  const quickStations = useMemo(() => {
    const q = quickQuery.trim().toLowerCase();
    return searchableStations.filter((row) => {
      if (!q) return true;
      return [row.name, row.code, row.address, stationRegion(row)].some((part) =>
        part?.toLowerCase().includes(q)
      );
    });
  }, [searchableStations, quickQuery]);

  return (
    <header className="topbar">
      {onToggleMenu ? <MenuButton pressed={menuOpen} onClick={onToggleMenu} /> : null}
      <div
        className="brand"
        onClick={onGoHomeDashboard}
        style={{ cursor: "pointer" }}
        title="Перейти на главную сводку"
      >
        <Logo size={32} className="mark" alt="Цифровой след LPG" />
        <div>
          <h1>Цифровой след LPG</h1>
          <span>
            {caps.cashier
              ? `Кассир · ${stations[0]?.name ?? "смена"}`
              : caps.owner
                ? `Владелец · ${stations.length === 1 ? (stations[0]?.name ?? "своя заправка") : `${stations.length} АГЗС`}`
                : caps.admin
                  ? `Диспетчерская платформы · ${stations.length} АГЗС`
                  : ""}
          </span>
        </div>
      </div>

      {showNav ? (
      <nav className="nav-pages" aria-label="Разделы">
        {canCashier ? (
          <button
            type="button"
            className={`nav-page${screen === "cashier" ? " active" : ""}`}
            onClick={() => onSelectPage("cashier")}
          >
            Смена и колонки
          </button>
        ) : null}
        {showDashboardNav ? (
          <button
            type="button"
            className={`nav-page${screen === "dashboard" ? " active" : ""}`}
            onClick={onGoHomeDashboard}
          >
            {caps.owner ? "Мои АГЗС" : "Дашборд"}
          </button>
        ) : null}
        {canRefineries ? (
          <button
            type="button"
            className={`nav-page${screen === "refineries" ? " active" : ""}`}
            onClick={onOpenRefineriesRoot ?? (() => onSelectPage("refineries"))}
          >
            НПЗ
          </button>
        ) : null}
        {canMap ? (
          <button
            type="button"
            className={`nav-page${screen === "map" ? " active" : ""}`}
            onClick={() => onSelectPage("map")}
          >
            Карта
          </button>
        ) : null}
        {canSupply ? (
          <button
            type="button"
            className={`nav-page${screen === "supply" ? " active" : ""}`}
            onClick={() => onSelectPage("supply")}
          >
            Поставки
          </button>
        ) : null}
        {canAdmin ? (
          <button
            type="button"
            className={`nav-page${screen === "admin" ? " active" : ""}`}
            onClick={onOpenAdminRoot}
          >
            Администратор
          </button>
        ) : null}
      </nav>
      ) : null}

      {adminQuickMode ? (
      <div className="quick-jumper" ref={quickRef}>
        <button
          type="button"
          className="quick-jumper-btn"
          onClick={() => setQuickOpen((value) => !value)}
          title={
            adminQuickMode
              ? "Быстрый переход к карточке АГЗС в админке (Ctrl+K)"
              : "Быстрый поиск и переход к любой АГЗС (Ctrl+K)"
          }
        >
          <span className="quick-jumper-hint">
            {adminQuickMode ? "АГЗС в админке…" : "Быстрый переход к АГЗС…"}
          </span>
          <kbd>Ctrl+K · {searchableStations.length}</kbd>
        </button>
        {quickOpen ? (
          <div className="quick-jumper-popover">
            <div className="quick-jumper-head">
              <input
                type="search"
                autoFocus
                value={quickQuery}
                placeholder="Найти АГЗС по названию, коду, адресу или району…"
                onChange={(event) => setQuickQuery(event.target.value)}
              />
            </div>
            <ul className="quick-jumper-list">
              {quickStations.map((row) => {
                const live = byCode.get(row.code);
                const hasLive = !!live && live.tanks.length > 0;
                const fill = hasLive && live?.fill != null ? live.fill : null;
                return (
                  <li key={row.id} className="quick-jumper-item">
                    <div
                      className="quick-jumper-main"
                      onClick={() => {
                        setQuickOpen(false);
                        if (adminQuickMode && onOpenAdminStation) {
                          onOpenAdminStation(row.id);
                        } else {
                          onOpenStationPage(row.id);
                        }
                      }}
                    >
                      <div>
                        <strong>
                          {row.name}{" "}
                          {fill != null ? (
                            <span className={isLowFill(fill) ? "text-danger" : ""}>
                              ({percentLabel(fill)})
                            </span>
                          ) : null}
                        </strong>
                        <span className="dash-muted">
                          {row.code} · {stationRegion(row)} ·{" "}
                          {hasLive && live?.remainder != null
                            ? `${liters(live.remainder)} из ${liters(live.capacity)}`
                            : row.is_active
                              ? "замера нет"
                              : "скрыта с витрины"}
                        </span>
                      </div>
                      <div className="quick-jumper-badges">
                        {!row.is_active ? (
                          <span className="badge warn">скрыта</span>
                        ) : hasLive && live ? (
                          <SensorStatusBadge level={live} />
                        ) : (
                          <span className="badge warn">нет датчика</span>
                        )}
                        {adminQuickMode && row.is_active ? (
                          <button
                            type="button"
                            className="btn secondary small"
                            title="Открыть сводку в дашборде"
                            onClick={(e) => {
                              e.stopPropagation();
                              setQuickOpen(false);
                              onOpenStationPage(row.id);
                            }}
                          >
                            Сводка
                          </button>
                        ) : null}
                        {!adminQuickMode && canAdmin && onOpenAdminStation ? (
                          <button
                            type="button"
                            className="btn secondary small"
                            title="Настроить АГЗС в админке"
                            onClick={(e) => {
                              e.stopPropagation();
                              setQuickOpen(false);
                              onOpenAdminStation(row.id);
                            }}
                          >
                            ⚙
                          </button>
                        ) : null}
                      </div>
                    </div>
                  </li>
                );
              })}
              {quickStations.length === 0 ? (
                <li className="quick-jumper-empty">АГЗС не найдена</li>
              ) : null}
            </ul>
          </div>
        ) : null}
      </div>
      ) : null}

      <div className="topbar-actions">
        <span className="who">
          {caps.cashier
            ? `кассир ${session.username}`
            : caps.owner
              ? `владелец ${session.username}`
              : caps.admin
                ? `админ ${session.username}`
                : session.username}
        </span>
        <button type="button" className="btn secondary small" onClick={() => onSelectPage("landing")}>
          Публичная витрина
        </button>
        <button className="btn secondary small" type="button" onClick={onToggleTheme}>
          {theme === "dark" ? "Светлая" : "Тёмная"}
        </button>
        <button type="button" className="btn secondary small" onClick={onLogout}>
          Выйти
        </button>
      </div>
    </header>
  );
}
