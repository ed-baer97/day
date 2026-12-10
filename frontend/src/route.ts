export type AppScreen = "landing" | "map" | "dashboard" | "refineries" | "admin" | "supply" | "cashier";

export type AdminRouteTab = "stations" | "trucks" | "edge" | "reconcile" | "access";

export type AppRoute = {
  screen: AppScreen;
  dashStationId: string | null;
  refineryId: string | null;
  adminTab: AdminRouteTab;
  adminStationId: string | null;
  adminTruckId: string | null;
  mapKind: "station" | "truck" | "factory" | null;
  mapId: string | null;
};

const ADMIN_TABS = new Set<AdminRouteTab>(["stations", "trucks", "edge", "reconcile", "access"]);

export function emptyRoute(screen: AppScreen = "landing"): AppRoute {
  return {
    screen,
    dashStationId: null,
    refineryId: null,
    adminTab: "stations",
    adminStationId: null,
    adminTruckId: null,
    mapKind: null,
    mapId: null,
  };
}

export function parseRoute(pathname: string): AppRoute {
  const parts = pathname.split("/").filter(Boolean);
  const route = emptyRoute("dashboard");
  const head = parts[0] ?? "";
  if (head === "" || head === "landing") return emptyRoute("landing");
  if (head === "dashboard") {
    route.screen = "dashboard";
    route.dashStationId = parts[1] ?? null;
    return route;
  }
  if (head === "refineries") {
    route.screen = "refineries";
    route.refineryId = parts[1] ?? null;
    return route;
  }
  if (head === "cashier") {
    route.screen = "cashier";
    return route;
  }
  if (head === "map") {
    route.screen = "map";
    if (parts[1] === "station" || parts[1] === "truck" || parts[1] === "factory") {
      route.mapKind = parts[1];
      route.mapId = parts[2] ?? null;
      if (!route.mapId) route.mapKind = null;
    }
    return route;
  }
  if (head === "supply") {
    route.screen = "supply";
    return route;
  }
  if (head === "admin") {
    const tab = parts[1];
    if (tab === "supplies") {
      route.screen = "supply";
      return route;
    }
    route.screen = "admin";
    if (tab === "security") {
      route.adminTab = "access";
    } else if (tab && ADMIN_TABS.has(tab as AdminRouteTab)) {
      route.adminTab = tab as AdminRouteTab;
    }
    if (route.adminTab === "stations") route.adminStationId = parts[2] ?? null;
    if (route.adminTab === "trucks") route.adminTruckId = parts[2] ?? null;
    return route;
  }
  return emptyRoute("landing");
}

export function routePath(route: AppRoute): string {
  if (route.screen === "landing") return "/";
  if (route.screen === "dashboard") {
    return route.dashStationId ? `/dashboard/${route.dashStationId}` : "/dashboard";
  }
  if (route.screen === "refineries") {
    return route.refineryId ? `/refineries/${route.refineryId}` : "/refineries";
  }
  if (route.screen === "cashier") return "/cashier";
  if (route.screen === "map") {
    if (route.mapKind && route.mapId) return `/map/${route.mapKind}/${route.mapId}`;
    return "/map";
  }
  if (route.screen === "supply") return "/supply";
  if (route.screen === "admin") {
    if (route.adminTab === "stations" && route.adminStationId) {
      return `/admin/stations/${route.adminStationId}`;
    }
    if (route.adminTab === "trucks" && route.adminTruckId) {
      return `/admin/trucks/${route.adminTruckId}`;
    }
    return `/admin/${route.adminTab}`;
  }
  return "/";
}

export function sameRoute(a: AppRoute, b: AppRoute): boolean {
  return routePath(a) === routePath(b);
}
