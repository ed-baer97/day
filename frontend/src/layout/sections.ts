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
