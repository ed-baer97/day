export type DashSection = "summary" | "compare" | "stations" | "cashiers";

export function cabinetSections(owner: boolean, showFleet: boolean): { id: DashSection; label: string; note: string }[] {
  const items: { id: DashSection; label: string; note: string }[] = [
    { id: "summary", label: "Сводка", note: "Остаток, приход и расход" },
  ];
  if (showFleet) {
    items.push(
      { id: "compare", label: "Сравнение", note: "Станции и районы рядом" },
      { id: "stations", label: "Заправки", note: "Список и карточка" },
    );
  }
  if (owner) {
    items.push({ id: "cashiers", label: "Кассиры", note: "Учётные записи смены" });
  }
  return items;
}
