import { screenFor } from "../access";
import type { AdminRouteTab, AppScreen } from "../route";
import type { AdminSession } from "../session";
import { DrawerClose } from "./menu";
import {
  ADMIN_SECTIONS,
  cabinetSections,
  stationCabinetTabs,
  type DashSection,
  type StationTab,
} from "./sections";

export default function SideNav({
  session,
  screen,
  showFleet,
  dashSection,
  stationOpen,
  soleStation,
  stationTab,
  onOpenSection,
  onOpenStationTab,
  onOpenRefineriesRoot,
  onSelectPage,
  onOpenAdminRoot,
  adminTab,
  onOpenAdminTab,
  open,
  onClose,
  onHide,
}: {
  session: AdminSession;
  screen: AppScreen;
  showFleet: boolean;
  dashSection: DashSection;
  stationOpen: boolean;
  soleStation: boolean;
  stationTab: StationTab;
  onOpenSection: (section: DashSection) => void;
  onOpenStationTab: (tab: StationTab) => void;
  onOpenRefineriesRoot?: () => void;
  onSelectPage: (page: AppScreen) => void;
  onOpenAdminRoot: () => void;
  adminTab: AdminRouteTab;
  onOpenAdminTab: (tab: AdminRouteTab) => void;
  open: boolean;
  onClose: () => void;
  onHide: () => void;
}) {
  const canMap = screenFor(session, "map") === "map";
  const canRefineries = screenFor(session, "refineries") === "refineries";
  const canSupply = screenFor(session, "supply") === "supply";
  const canAdmin = screenFor(session, "admin") === "admin";
  const canCabinet = screenFor(session, "dashboard") === "dashboard";
  const stationHome = canCabinet && soleStation;
  const sections = canCabinet && !stationHome ? cabinetSections(showFleet) : [];
  const stationTabs = stationHome ? stationCabinetTabs() : [];
  const currentSection = stationOpen ? (showFleet ? "stations" : "summary") : dashSection;
  if (sections.length === 0 && stationTabs.length === 0 && !canRefineries && !canMap && !canSupply && !canAdmin) return null;

  return (
    <aside className={open ? "app-side open" : "app-side"}>
      <nav className="admin-nav" aria-label="Разделы" onClick={onClose}>
        <div className="drawer-head">
          <p className="kicker">Разделы</p>
          <DrawerClose
            label="Скрыть разделы"
            onClick={(event) => {
              event.stopPropagation();
              onHide();
            }}
          />
        </div>
        {stationTabs.map((item) => {
          const active = screen === "dashboard" && stationTab === item.id;
          return (
            <button
              key={item.id}
              type="button"
              className={active ? "active" : ""}
              aria-current={active ? "page" : undefined}
              onClick={() => onOpenStationTab(item.id)}
            >
              <span className="admin-nav-label">{item.label}</span>
              <small>{item.note}</small>
            </button>
          );
        })}
        {sections.map((item) => {
          const active = screen === "dashboard" && currentSection === item.id;
          return (
            <button
              key={item.id}
              type="button"
              className={active ? "active" : ""}
              aria-current={active ? "page" : undefined}
              onClick={() => onOpenSection(item.id)}
            >
              <span className="admin-nav-label">{item.label}</span>
              <small>{item.note}</small>
            </button>
          );
        })}
        {canRefineries ? (
          <button
            type="button"
            className={screen === "refineries" ? "active" : ""}
            aria-current={screen === "refineries" ? "page" : undefined}
            onClick={onOpenRefineriesRoot ?? (() => onSelectPage("refineries"))}
          >
            <span className="admin-nav-label">НПЗ</span>
            <small>Квоты, налив и отгрузки</small>
          </button>
        ) : null}
        {canMap ? (
          <button
            type="button"
            className={screen === "map" ? "active" : ""}
            aria-current={screen === "map" ? "page" : undefined}
            onClick={() => onSelectPage("map")}
          >
            <span className="admin-nav-label">Карта</span>
            <small>АГЗС, НПЗ и газовозы</small>
          </button>
        ) : null}
        {canSupply ? (
          <button
            type="button"
            className={screen === "supply" ? "active" : ""}
            aria-current={screen === "supply" ? "page" : undefined}
            onClick={() => onSelectPage("supply")}
          >
            <span className="admin-nav-label">Поставки</span>
            <small>Партии и маршрут газа</small>
          </button>
        ) : null}
        {canAdmin ? (
          <button
            type="button"
            className={screen === "admin" ? "active screen-admin" : "screen-admin"}
            onClick={onOpenAdminRoot}
          >
            <span className="admin-nav-label">Администратор</span>
            <small>Станции, доступ и сверка</small>
          </button>
        ) : null}
        {canAdmin ? (
          <div className="admin-subnav">
            <p className="kicker">Админка</p>
            {ADMIN_SECTIONS.map((item) => {
              const active = screen === "admin" && adminTab === item.id;
              return (
                <button
                  key={item.id}
                  type="button"
                  className={active ? "active" : ""}
                  aria-current={active ? "page" : undefined}
                  onClick={() => onOpenAdminTab(item.id)}
                >
                  <span className="admin-nav-label">{item.label}</span>
                  <small>{item.note}</small>
                </button>
              );
            })}
          </div>
        ) : null}
      </nav>
    </aside>
  );
}
