import { useEffect, useState, type MouseEvent } from "react";

export function useDrawer() {
  const [open, setOpen] = useState(false);

  useEffect(() => {
    if (!open) return;
    function onKey(event: KeyboardEvent) {
      if (event.key === "Escape") setOpen(false);
    }
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open]);

  return [open, setOpen] as const;
}

export function MenuButton({ pressed, onClick }: { pressed: boolean; onClick: () => void }) {
  return (
    <button
      type="button"
      className={pressed ? "menu-toggle open" : "menu-toggle"}
      aria-expanded={pressed}
      aria-label={pressed ? "Закрыть меню" : "Открыть меню"}
      onClick={onClick}
    >
      <span className="menu-bars" aria-hidden="true">
        <span />
        <span />
        <span />
      </span>
    </button>
  );
}

export function DrawerClose({
  onClick,
  label = "Закрыть меню",
}: {
  onClick: (event: MouseEvent<HTMLButtonElement>) => void;
  label?: string;
}) {
  return (
    <button type="button" className="drawer-close" aria-label={label} onClick={onClick}>
      ×
    </button>
  );
}
