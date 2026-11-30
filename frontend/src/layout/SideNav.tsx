import { screenFor } from "../access";
import type { AppScreen } from "../route";
import type { AdminSession } from "../session";
import { cabinetSections, type DashSection } from "./sections";

export default function SideNav({
  session,
  screen,
  owner,
  showFleet,
  dashSection,
  stationOpen,
  onOpenSection,
  onSelectPage,
  onOpenAdminRoot,
}: {
  session: AdminSession;
  screen: AppScreen;
  owner: boolean;
  showFleet: boolean;
  dashSection: DashSection;
  stationOpen: boolean;
  onOpenSection: (section: DashSection) => void;
  onSelectPage: (page: AppScreen) => void;
  onOpenAdminRoot: () => void;
}) {
  const canMap = screenFor(session, "map") === "map";
  const canSupply = screenFor(session, "supply") === "supply";
  const canAdmin = screenFor(session, "admin") === "admin";
  const canCabinet = screenFor(session, "dashboard") === "dashboard";
  const sections = canCabinet ? cabinetSections(owner, showFleet) : [];
  const currentSection = stationOpen ? (showFleet ? "stations" : "summary") : dashSection;
  if (sections.length === 0 && !canMap && !canSupply && !canAdmin) return null;

  return (
    <aside className="app-side">
      <nav className="admin-nav" aria-label="Разделы">
        <p className="kicker">Разделы</p>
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
        {canMap ? (
          <button
            type="button"
            className={screen === "map" ? "active" : ""}
            aria-current={screen === "map" ? "page" : undefined}
            onClick={() => onSelectPage("map")}
          >
            <span className="admin-nav-label">Карта</span>
            <small>Заправки и газовозы</small>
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
            className={screen === "admin" ? "active" : ""}
            aria-current={screen === "admin" ? "page" : undefined}
            onClick={onOpenAdminRoot}
          >
            <span className="admin-nav-label">Администратор</span>
            <small>Станции, доступ и сверка</small>
          </button>
        ) : null}
      </nav>
    </aside>
  );
}
