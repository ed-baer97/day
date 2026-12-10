export type DashSection = "summary" | "compare" | "stations";

export type StationTab = "overview" | "pumps" | "tanks" | "history" | "staff";

export function cabinetSections(showFleet: boolean): { id: DashSection; label: string; note: string }[] {
  const items: { id: DashSection; label: string; note: string }[] = [
    { id: "summary", label: "Сводка", note: "Остаток, приход и расход" },
  ];
  if (showFleet) {
    items.push(
      { id: "compare", label: "Сравнение", note: "Станции и районы рядом" },
      { id: "stations", label: "Заправки", note: "Список и карточка" },
    );
  }
  return items;
}

/** Разделы одной АГЗС. Кассиры живут внутри «Смен», отдельного пункта нет. */
export function stationCabinetTabs(): { id: StationTab; label: string; note: string }[] {
  return [
    { id: "overview", label: "Аналитика", note: "График и паспорт" },
    { id: "pumps", label: "Колонки", note: "Отпуск по ТРК" },
    { id: "tanks", label: "Резервуары", note: "Датчики и уровень" },
    { id: "history", label: "Журнал", note: "Замеры и сверка" },
    { id: "staff", label: "Смены", note: "Кассиры и отчёты" },
  ];
}

export type RefineryTab = "overview" | "loading" | "quotas" | "trucks" | "batches";

/** Разделы одного НПЗ. */
export function refineryCabinetTabs(): { id: RefineryTab; label: string; note: string }[] {
  return [
    { id: "overview", label: "Аналитика", note: "Квота, график и паспорт" },
    { id: "loading", label: "Налив", note: "Оформление отгрузки" },
    { id: "quotas", label: "Квоты", note: "Лимит и потребность АГЗС" },
    { id: "trucks", label: "Газовозы", note: "Автопарк и рейсы" },
    { id: "batches", label: "Партии", note: "Реестр и цифровой след" },
  ];
}

export type AdminTab = "stations" | "trucks" | "edge" | "reconcile" | "access";

export const ADMIN_SECTIONS: { id: AdminTab; label: string; note: string }[] = [
  { id: "stations", label: "АГЗС и оборудование", note: "Карточки, резервуары, Shelly, ТРК" },
  { id: "trucks", label: "Автопарк", note: "Газовозы и GPS-координаты" },
  { id: "edge", label: "Edge-узлы и OTA", note: "Станционные узлы и кольца" },
  { id: "reconcile", label: "Сверка и инциденты", note: "Баланс книги и датчиков" },
  { id: "access", label: "Пользователи и доступ", note: "Владельцы и токены устройств" },
];
