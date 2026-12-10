import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { screenFor, sessionCapabilities } from "./access";
import { api, type BatchRecord } from "./api/client";
import { useAuth } from "./auth";
import { useCatalog } from "./catalog";
import AdminPage from "./components/AdminPage";
import CashierPage from "./components/CashierPage";
import Dashboard from "./components/Dashboard";
import Landing from "./components/Landing";
import Topbar, { type NetworkStats } from "./layout/Topbar";
import SideNav from "./layout/SideNav";
import { useDrawer } from "./layout/menu";
import type { DashSection, StationTab } from "./layout/sections";
import { isLowFill, usePublicLevels } from "./liveLevels";
import MapScreen, { type MapHudTab, type MapSelection } from "./pages/MapScreen";
import { refineryMapPoints } from "./refineries";
import RefineriesPage from "./pages/RefineriesPage";
import SupplyPage from "./pages/SupplyPage";
import { emptyRoute, parseRoute, routePath, sameRoute, type AppRoute, type AppScreen } from "./route";
import { useTheme } from "./theme";
import type { MapPoint } from "./types";

export default function App() {
  const { theme, toggle } = useTheme();
  const { session, logout } = useAuth();
  const caps = sessionCapabilities(session);
  const catalog = useCatalog();
  const { byCode } = usePublicLevels();

  const [route, setRoute] = useState<AppRoute>(() => parseRoute(window.location.pathname));
  const routeRef = useRef(route);
  routeRef.current = route;
  const go = useCallback((patch: Partial<AppRoute>, mode: "push" | "replace" = "push") => {
    const next = { ...routeRef.current, ...patch };
    const path = routePath(next);
    if (sameRoute(next, routeRef.current) && path === window.location.pathname) return;
    if (path !== window.location.pathname) {
      const write = mode === "replace" ? window.history.replaceState : window.history.pushState;
      write.call(window.history, null, "", path);
    }
    routeRef.current = next;
    setRoute(next);
  }, []);
  const screen = screenFor(session, route);
  const setPage = (targetScreen: AppScreen) => go({ screen: targetScreen });
  const dashStationId = route.dashStationId;
  const setDashStationId = (id: string | null) => go({ dashStationId: id, screen: "dashboard" });
  const refineryId = route.refineryId;
  const adminStationId = route.adminStationId;
  const adminTruckId = route.adminTruckId;
  const selection: MapSelection =
    route.mapKind && route.mapId ? { kind: route.mapKind, id: route.mapId } : null;
  const [mapHudTab, setMapHudTab] = useState<MapHudTab>(
    route.mapKind === "truck" ? "trucks" : route.mapKind === "factory" ? "factories" : "stations"
  );
  const setSelection = (next: MapSelection) => {
    if (next?.kind === "factory") setMapHudTab("factories");
    go({
      screen: "map",
      mapKind: next?.kind ?? null,
      mapId: next?.id ?? null,
    });
  };

  useEffect(() => {
    const onPop = () => {
      const next = parseRoute(window.location.pathname);
      routeRef.current = next;
      setRoute(next);
      if (next.mapKind === "truck") setMapHudTab("trucks");
      if (next.mapKind === "station") setMapHudTab("stations");
      if (next.mapKind === "factory") setMapHudTab("factories");
    };
    window.addEventListener("popstate", onPop);
    return () => window.removeEventListener("popstate", onPop);
  }, []);

  useEffect(() => {
    const canonical = routePath(route);
    if (canonical !== window.location.pathname) {
      window.history.replaceState(null, "", canonical);
    }
  }, [route]);
  const [batches, setBatches] = useState<BatchRecord[]>([]);
  const dashRef = useRef<HTMLElement>(null);

  useEffect(() => {
    dashRef.current?.scrollTo(0, 0);
  }, [dashStationId, refineryId, screen, adminStationId, adminTruckId]);

  const reloadBatches = useCallback(async () => {
    if (!caps.admin) return;
    try {
      const rows = await api.batches();
      setBatches(rows);
    } catch {
      /* игнорируем при фоновом обновлении */
    }
  }, [caps.admin]);

  useEffect(() => {
    if (!caps.admin || (screen !== "supply" && screen !== "refineries" && screen !== "map")) return;
    let alive = true;
    api
      .batches()
      .then((rows) => {
        if (alive) setBatches(rows);
      })
      .catch(() => undefined);
    return () => {
      alive = false;
    };
  }, [caps.admin, screen]);

  function openStationPage(id: string) {
    go({ screen: "dashboard", dashStationId: id });
  }

  function openRefineriesRoot() {
    go({ screen: "refineries", refineryId: null });
  }

  function openRefineryPage(id: string) {
    go({ screen: "refineries", refineryId: id });
  }

  function openRefineryOnMap(id: string) {
    setMapHudTab("factories");
    go({ screen: "map", mapKind: "factory", mapId: id });
  }

  function openStationOnMap(id: string) {
    setMapHudTab("stations");
    go({ screen: "map", mapKind: "station", mapId: id });
  }

  function openTruckOnMap(id: string) {
    setMapHudTab("trucks");
    go({ screen: "map", mapKind: "truck", mapId: id });
  }

  function openAdminStation(id: string) {
    go({ screen: "admin", adminTab: "stations", adminStationId: id, adminTruckId: null });
  }

  function openAdminTruck(id: string) {
    go({ screen: "admin", adminTab: "trucks", adminTruckId: id, adminStationId: null });
  }

  const stations = useMemo(
    () => (caps.stationSide ? catalog.stations : catalog.stations.filter((row) => row.is_active)),
    [catalog.stations, caps.stationSide]
  );

  useEffect(() => {
    if (!session || !caps.knownRole) return;
    if (screen !== route.screen) {
      go(emptyRoute(screen), "replace");
    }
  }, [caps.knownRole, go, route.screen, screen, session]);

  const networkStats = useMemo<NetworkStats>(() => {
    let litersSum = 0;
    let capSum = 0;
    let online = 0;
    let offline = 0;
    let low = 0;
    for (const row of stations) {
      const live = byCode.get(row.code);
      const hasTanks = !!live && live.tanks.length > 0;
      const fill = hasTanks && live?.fill != null ? live.fill : null;
      const isOnline =
        !!live && live.tanks.some((tank) => tank.online === true && tank.remainder_liters != null);
      if (hasTanks && live) {
        capSum += live.capacity;
        if (live.remainder != null) litersSum += live.remainder;
        if (isOnline) online++;
        else offline++;
      } else {
        offline++;
      }
      if (isLowFill(fill)) low++;
    }
    return {
      litersSum,
      capSum,
      freeSum: Math.max(0, capSum - litersSum),
      online,
      offline,
      low,
    };
  }, [stations, byCode]);

  const mapPoints = useMemo<MapPoint[]>(() => {
    const stationPoints = stations.map((row) => ({
      id: row.id,
      kind: "station" as const,
      name: row.name,
      lat: row.lat,
      lon: row.lon,
      status: "active",
    }));
    const truckPoints = catalog.trucks
      .filter((row) => row.lat != null && row.lon != null)
      .map((row) => ({
        id: row.id,
        kind: "truck" as const,
        name: row.plate_number,
        lat: row.lat as number,
        lon: row.lon as number,
        status: row.status,
      }));
    return [...stationPoints, ...refineryMapPoints(), ...truckPoints];
  }, [stations, catalog.trucks]);

  const [dashSection, setDashSection] = useState<DashSection>("summary");
  const [stationTab, setStationTab] = useState<StationTab>("overview");
  const [menuOpen, setMenuOpen] = useDrawer();
  const [sideCollapsed, setSideCollapsed] = useState(false);
  const owner = caps.owner;
  const showFleet = !owner || stations.length > 1;
  const soleStationId = owner && catalog.ready && stations.length === 1 ? stations[0].id : null;

  useEffect(() => {
    if (!soleStationId || screen !== "dashboard") return;
    if (dashStationId === soleStationId) return;
    go({ screen: "dashboard", dashStationId: soleStationId }, "replace");
  }, [soleStationId, screen, dashStationId, go]);

  useEffect(() => {
    setMenuOpen(false);
  }, [screen, dashSection, stationTab, dashStationId, refineryId, setMenuOpen]);

  useEffect(() => {
    const bar = document.querySelector<HTMLElement>(".topbar");
    if (!bar) return;
    const apply = () => {
      document.documentElement.style.setProperty("--topbar-h", `${Math.ceil(bar.getBoundingClientRect().height)}px`);
    };
    apply();
    const observer = new ResizeObserver(apply);
    observer.observe(bar);
    return () => observer.disconnect();
  }, [session, screen]);

  const menuAvailable =
    screenFor(session, "dashboard") === "dashboard" ||
    screenFor(session, "refineries") === "refineries" ||
    screenFor(session, "map") === "map" ||
    screenFor(session, "supply") === "supply" ||
    screenFor(session, "admin") === "admin";

  function openDashSection(section: DashSection) {
    setDashSection(section);
    go({ screen: "dashboard", dashStationId: null });
  }

  function openStationTab(tab: StationTab) {
    setStationTab(tab);
    if (soleStationId) go({ screen: "dashboard", dashStationId: soleStationId });
  }

  function goHomeDashboard() {
    setDashSection("summary");
    setStationTab("overview");
    if (soleStationId) {
      go({ screen: "dashboard", dashStationId: soleStationId });
      return;
    }
    go(emptyRoute(caps.homeScreen));
  }

  if (screen === "landing" || !session) {
    return (
      <Landing
        onEnter={(nextSession) => {
          const target = sessionCapabilities(nextSession ?? session);
          if (target.knownRole) go(emptyRoute(target.homeScreen));
        }}
      />
    );
  }

  const canOpenMap = screenFor(session, "map") === "map";

  return (
    <div className={["app", menuOpen ? "menu-open" : "", sideCollapsed ? "side-collapsed" : ""].filter(Boolean).join(" ")}>
      <Topbar
        session={session}
        screen={screen}
        stations={stations}
        allStations={catalog.stations}
        byCode={byCode}
        theme={theme}
        onToggleTheme={toggle}
        onGoHomeDashboard={goHomeDashboard}
        onOpenRefineriesRoot={openRefineriesRoot}
        onSelectPage={setPage}
        onOpenStationPage={openStationPage}
        onOpenAdminStation={caps.admin ? openAdminStation : undefined}
        onOpenAdminRoot={() => {
          go({ screen: "admin", adminTab: "stations", adminStationId: null, adminTruckId: null });
        }}
        onLogout={() => {
          logout();
          go(emptyRoute("landing"));
        }}
        menuOpen={menuOpen}
        onToggleMenu={
          menuAvailable
            ? () => {
                if (window.matchMedia("(min-width: 901px)").matches) setSideCollapsed(false);
                else setMenuOpen((open) => !open);
              }
            : undefined
        }
      />
      <div className="app-frame">
        {menuOpen ? (
          <button type="button" className="drawer-backdrop" aria-label="Закрыть меню" onClick={() => setMenuOpen(false)} />
        ) : null}
        <SideNav
          session={session}
          screen={screen}
          showFleet={showFleet}
          dashSection={dashSection}
          stationOpen={dashStationId != null}
          soleStation={soleStationId != null}
          stationTab={stationTab}
          onOpenSection={openDashSection}
          onOpenStationTab={openStationTab}
          onOpenRefineriesRoot={openRefineriesRoot}
          onSelectPage={setPage}
          onOpenAdminRoot={() => {
            go({ screen: "admin", adminTab: "stations", adminStationId: null, adminTruckId: null });
          }}
          adminTab={route.adminTab}
          onOpenAdminTab={(tab) =>
            go({ screen: "admin", adminTab: tab, adminStationId: null, adminTruckId: null })
          }
          open={menuOpen}
          onClose={() => setMenuOpen(false)}
          onHide={() => {
            if (window.matchMedia("(min-width: 901px)").matches) setSideCollapsed(true);
            else setMenuOpen(false);
          }}
        />
        <div className="app-content">
      {screen === "cashier" ? (
        <CashierPage />
      ) : screen === "map" ? (
        <MapScreen
          admin={caps.admin}
          stations={stations}
          trucks={catalog.trucks}
          batches={batches}
          byCode={byCode}
          mapPoints={mapPoints}
          networkStats={networkStats}
          selection={selection}
          mapHudTab={mapHudTab}
          onSetMapHudTab={setMapHudTab}
          onSelect={setSelection}
          onOpenStationPage={openStationPage}
          onOpenRefineryPage={caps.admin ? openRefineryPage : undefined}
          onOpenAdminStation={caps.admin ? openAdminStation : undefined}
          onOpenAdminTruck={caps.admin ? openAdminTruck : undefined}
        />
      ) : screen === "refineries" ? (
        <main className="page dash-page" ref={dashRef}>
          <RefineriesPage
            refineryId={refineryId}
            stations={stations}
            trucks={catalog.trucks}
            batches={batches}
            byCode={byCode}
            networkStats={networkStats}
            onBatchesChange={setBatches}
            onReloadBatches={reloadBatches}
            onOpenRefinery={openRefineryPage}
            onOpenRefineriesRoot={openRefineriesRoot}
            onOpenRefineryOnMap={canOpenMap ? openRefineryOnMap : undefined}
            onOpenRefineriesMap={
              canOpenMap
                ? () => {
                    setMapHudTab("factories");
                    setPage("map");
                  }
                : undefined
            }
            onOpenStationPage={openStationPage}
            onOpenTruckOnMap={canOpenMap ? openTruckOnMap : undefined}
            onOpenAdminTruck={caps.admin ? openAdminTruck : undefined}
            onOpenSupply={caps.admin ? () => setPage("supply") : undefined}
          />
        </main>
      ) : screen === "supply" ? (
        <main className="page dash-page" ref={dashRef}>
          <SupplyPage
            stations={stations}
            trucks={catalog.trucks}
            batches={batches}
            byCode={byCode}
            networkStats={networkStats}
            onBatchesChange={setBatches}
            onReloadBatches={reloadBatches}
            onOpenTrucksOnMap={() => {
              setMapHudTab("trucks");
              setPage("map");
            }}
            onCreateNewTruck={() => openAdminTruck("new")}
            onOpenStationPage={openStationPage}
            onOpenAdminStation={openAdminStation}
            onOpenTruckOnMap={openTruckOnMap}
            onOpenAdminTruck={openAdminTruck}
          />
        </main>
      ) : screen === "admin" ? (
        <main className="page dash-page" ref={dashRef}>
          <AdminPage
            tab={route.adminTab}
            stationId={route.adminTab === "stations" ? adminStationId : null}
            truckId={route.adminTab === "trucks" ? adminTruckId : null}
            onSelectTab={(nextTab) =>
              go(
                {
                  screen: "admin",
                  adminTab: nextTab,
                  adminStationId: null,
                  adminTruckId: null,
                },
                "push"
              )
            }
            onSelectStationId={(id) =>
              go(
                {
                  screen: "admin",
                  adminTab: "stations",
                  adminStationId: id,
                  adminTruckId: null,
                },
                "push"
              )
            }
            onSelectTruckId={(id) =>
              go(
                {
                  screen: "admin",
                  adminTab: "trucks",
                  adminStationId: null,
                  adminTruckId: id,
                },
                "push"
              )
            }
            onOpenStationDashboard={caps.admin ? openStationPage : undefined}
            onOpenStationMap={canOpenMap ? openStationOnMap : undefined}
            onOpenTruckMap={canOpenMap ? openTruckOnMap : undefined}
          />
        </main>
      ) : (
        <main className="page dash-page" ref={dashRef}>
          <Dashboard
            stationId={dashStationId}
            section={dashSection}
            onSection={openDashSection}
            onOpenStation={setDashStationId}
            stationTab={stationTab}
            onStationTab={openStationTab}
            onOpenAdminStation={caps.admin ? openAdminStation : undefined}
            onOpenMapStation={canOpenMap ? openStationOnMap : undefined}
            onOpenAdminReconcile={
              caps.admin
                ? () =>
                    go(
                      {
                        screen: "admin",
                        adminTab: "reconcile",
                        adminStationId: null,
                        adminTruckId: null,
                      },
                      "push"
                    )
                : undefined
            }
          />
        </main>
      )}
        </div>
      </div>
    </div>
  );
}
