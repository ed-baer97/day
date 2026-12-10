import { useEffect, useState } from "react";
import type { CatalogStation } from "../../api/client";
import { useToast } from "../../components/Toast";
import { dateTime, liters, percentLabel, stationRegion } from "../../format";
import { isLowFill, type LiveLevel, LOW_FILL_PERCENT, SensorStatusBadge } from "../../liveLevels";
import { freeVolumeLiters, SAFE_FILL_PERCENT, safeRefillLiters } from "../../policy";
import {
  currentMonthKey,
  formatTonnes,
  litersToTonnes,
  monthLabel,
  saveRefineryQuota,
  tonnesToLiters,
  type Refinery,
  type RefineryGas,
  type RefineryQuota,
} from "../../refineries";

export default function RefineryQuotasTab({
  refinery,
  quota,
  gas,
  stations,
  byCode,
  onPlanShipment,
  onOpenStation,
}: {
  refinery: Refinery;
  quota: RefineryQuota;
  gas: RefineryGas;
  stations: CatalogStation[];
  byCode: Map<string, LiveLevel>;
  onPlanShipment: (stationId: string, volumeLiters: number | null) => void;
  onOpenStation: (stationId: string) => void;
}) {
  const toast = useToast();
  const monthKey = quota.monthKey || currentMonthKey();

  const [densityStr, setDensityStr] = useState(() => String(quota.densityKgPerLiter));
  const [litersStr, setLitersStr] = useState(() =>
    quota.allocatedLiters > 0 ? String(Math.round(quota.allocatedLiters)) : ""
  );
  const [tonnesStr, setTonnesStr] = useState(() =>
    quota.allocatedLiters > 0
      ? litersToTonnes(quota.allocatedLiters, quota.densityKgPerLiter).toFixed(1)
      : ""
  );
  const [note, setNote] = useState(() => quota.note);

  useEffect(() => {
    setDensityStr(String(quota.densityKgPerLiter));
    setLitersStr(quota.allocatedLiters > 0 ? String(Math.round(quota.allocatedLiters)) : "");
    setTonnesStr(
      quota.allocatedLiters > 0
        ? litersToTonnes(quota.allocatedLiters, quota.densityKgPerLiter).toFixed(1)
        : ""
    );
    setNote(quota.note);
  }, [refinery.id, quota.allocatedLiters, quota.densityKgPerLiter, quota.note]);

  function parseNum(value: string): number | null {
    const parsed = Number(value.replace(",", ".").trim());
    return Number.isFinite(parsed) ? parsed : null;
  }

  function applyLiters(next: string) {
    setLitersStr(next);
    const l = parseNum(next);
    const d = parseNum(densityStr) ?? refinery.defaultDensity;
    if (l != null && l >= 0 && d > 0) {
      setTonnesStr(l > 0 ? litersToTonnes(l, d).toFixed(1) : "");
    } else if (!next.trim()) {
      setTonnesStr("");
    }
  }

  function applyTonnes(next: string) {
    setTonnesStr(next);
    const t = parseNum(next);
    const d = parseNum(densityStr) ?? refinery.defaultDensity;
    if (t != null && t >= 0 && d > 0) {
      setLitersStr(t > 0 ? String(Math.round(tonnesToLiters(t, d))) : "");
    } else if (!next.trim()) {
      setLitersStr("");
    }
  }

  function applyDensity(next: string) {
    setDensityStr(next);
    const d = parseNum(next);
    const t = parseNum(tonnesStr);
    if (d != null && d > 0 && d <= 2 && t != null && t > 0) {
      setLitersStr(String(Math.round(tonnesToLiters(t, d))));
    }
  }

  function addTonnesPreset(deltaTonnes: number) {
    const currentT = parseNum(tonnesStr) ?? 0;
    applyTonnes((currentT + deltaTonnes).toFixed(1));
  }

  function handleSave() {
    const d = parseNum(densityStr);
    if (d == null || d <= 0 || d > 2) {
      toast.err("Плотность должна быть в диапазоне (0; 2.0] кг/л");
      return;
    }
    const l = litersStr.trim() ? parseNum(litersStr) : 0;
    if (l == null || l < 0) {
      toast.err("Укажите корректный объём квоты в литрах (>= 0)");
      return;
    }
    const saved = saveRefineryQuota(
      refinery.id,
      {
        allocatedLiters: Math.round(l),
        densityKgPerLiter: d,
        note: note.trim(),
      },
      monthKey
    );
    toast.ok(
      saved.allocatedLiters > 0
        ? `Квота ${refinery.shortName} на ${monthLabel(monthKey)}: ${liters(saved.allocatedLiters)}`
        : `Квота ${refinery.shortName} сброшена`
    );
  }

  const now = new Date();
  const endOfMonth = new Date(now.getFullYear(), now.getMonth() + 1, 0);
  const daysLeft = Math.max(1, endOfMonth.getDate() - now.getDate() + 1);
  const dailyPaceLiters =
    gas.remainingQuotaLiters != null && gas.remainingQuotaLiters > 0
      ? Math.round(gas.remainingQuotaLiters / daysLeft)
      : 0;

  const pct = gas.quotaUsedPercent ?? 0;
  const stationNeeds = [...stations]
    .map((st) => {
      const live = byCode.get(st.code) ?? null;
      const hasLive = !!live && live.tanks.length > 0;
      const fill = hasLive && live?.fill != null ? live.fill : null;
      const rem = hasLive ? (live?.remainder ?? null) : null;
      const cap = hasLive ? (live?.capacity ?? 0) : 0;
      const safe = safeRefillLiters(cap, rem);
      const free = freeVolumeLiters(cap, rem);
      return { st, live, hasLive, fill, rem, cap, safe, free };
    })
    .sort((a, b) => (a.fill ?? 101) - (b.fill ?? 101));

  const totalRecommended = stationNeeds.reduce((sum, row) => sum + (row.safe ?? 0), 0);

  return (
    <div className="admin-workspace">
      <section className="dash-card">
        <div className="card-head-inline">
          <div>
            <h3 style={{ margin: 0 }}>Квота на {refinery.region} · {monthLabel(monthKey)}</h3>
            <p className="dash-muted" style={{ margin: "4px 0 0" }}>
              Месячный лимит отгрузки СУГ с {refinery.shortName} в тоннах и литрах с пересчётом по
              плотности.
            </p>
          </div>
          {quota.updatedAt ? (
            <span className="dash-muted">Обновлена: {dateTime(quota.updatedAt)}</span>
          ) : (
            <span className="badge warn">квота не задана</span>
          )}
        </div>

        {gas.allocatedLiters > 0 ? (
          <div style={{ marginTop: 12 }}>
            <div className="fill-bar" style={{ height: 10 }}>
              <i
                style={{
                  width: `${Math.min(100, pct)}%`,
                  background:
                    gas.quotaOverrunLiters > 0 || pct >= 90 ? "var(--coral)" : "var(--dust)",
                }}
              />
            </div>
            <div
              style={{
                display: "flex",
                justifyContent: "space-between",
                gap: 12,
                flexWrap: "wrap",
                marginTop: 6,
                fontSize: 12,
              }}
            >
              <span>
                Выбрано: <strong>{liters(gas.shippedLiters)}</strong> ({pct}%) из{" "}
                <strong>{liters(gas.allocatedLiters)}</strong>
              </span>
              <span className={gas.quotaOverrunLiters > 0 ? "text-danger" : "dash-muted"}>
                {gas.quotaOverrunLiters > 0
                  ? `Перерасход квоты: ${liters(gas.quotaOverrunLiters)}`
                  : `Остаток квоты: ${liters(gas.remainingQuotaLiters)} · темп ${liters(dailyPaceLiters)}/день (${daysLeft} дн. до конца мес.)`}
              </span>
            </div>
          </div>
        ) : null}

        <form
          className="admin-form"
          style={{ marginTop: 14 }}
          onSubmit={(event) => {
            event.preventDefault();
            handleSave();
          }}
        >
          <label>
            Квота, тонн (т)
            <input
              inputMode="decimal"
              placeholder="500"
              value={tonnesStr}
              onChange={(event) => applyTonnes(event.target.value)}
            />
          </label>
          <label>
            Квота, литров (л)
            <input
              inputMode="decimal"
              placeholder="925926"
              value={litersStr}
              onChange={(event) => applyLiters(event.target.value)}
            />
          </label>
          <label>
            Расчётная плотность, кг/л
            <input
              inputMode="decimal"
              value={densityStr}
              onChange={(event) => applyDensity(event.target.value)}
              required
            />
          </label>
          <label className="span-3">
            Основание / приказ Минэнерго / примечание
            <input
              maxLength={240}
              placeholder="План поставки СУГ на внутренний рынок Мангистауской области…"
              value={note}
              onChange={(event) => setNote(event.target.value)}
            />
          </label>

          <div className="quick-fill-row span-3">
            <span className="dash-muted">Добавить к лимиту:</span>
            <button type="button" className="filter-pill" onClick={() => addTonnesPreset(100)}>
              +100 т
            </button>
            <button type="button" className="filter-pill" onClick={() => addTonnesPreset(250)}>
              +250 т
            </button>
            <button type="button" className="filter-pill" onClick={() => addTonnesPreset(500)}>
              +500 т
            </button>
            <button
              type="button"
              className="filter-pill"
              onClick={() => {
                setTonnesStr("");
                setLitersStr("");
              }}
            >
              Сбросить
            </button>
          </div>

          <div className="admin-actions span-3">
            <button type="submit" className="btn small">
              Сохранить квоту
            </button>
          </div>
        </form>
      </section>

      <section className="dash-card">
        <div className="card-head-inline">
          <div>
            <h3 style={{ margin: 0 }}>Потребность АГЗС области ({stations.length})</h3>
            <p className="dash-muted" style={{ margin: "4px 0 0" }}>
              Суммарный рекомендуемый слив до {SAFE_FILL_PERCENT}%: <strong>{liters(totalRecommended)}</strong>{" "}
              ({formatTonnes(litersToTonnes(totalRecommended, quota.densityKgPerLiter))})
            </p>
          </div>
          <span className="badge">порог дефицита &lt; {LOW_FILL_PERCENT}%</span>
        </div>

        <div className="dash-table-wrap">
          <table className="dash-table">
            <thead>
              <tr>
                <th>АГЗС и район</th>
                <th>Уровень %</th>
                <th>Остаток / Ёмкость</th>
                <th>Слив до {SAFE_FILL_PERCENT}%</th>
                <th>Свободно до 100%</th>
                <th>Датчик</th>
                <th>Отгрузка с {refinery.shortName}</th>
              </tr>
            </thead>
            <tbody>
              {stationNeeds.map(({ st, live, hasLive, fill, rem, cap, safe, free }) => (
                <tr key={st.id} className="dash-row-link" onClick={() => onOpenStation(st.id)}>
                  <td>
                    <strong>{st.name}</strong>
                    <div className="dash-muted">
                      {st.code} · {stationRegion(st)}
                    </div>
                  </td>
                  <td>
                    <strong className={isLowFill(fill) ? "text-danger" : ""}>
                      {percentLabel(fill)}
                    </strong>
                  </td>
                  <td>
                    {rem == null ? "замера нет" : liters(rem)} / {liters(cap)}
                  </td>
                  <td>
                    <strong>{safe == null ? "—" : liters(safe)}</strong>
                  </td>
                  <td>{free == null ? "—" : liters(free)}</td>
                  <td>
                    {hasLive && live ? (
                      <SensorStatusBadge level={live} />
                    ) : (
                      <span className="badge warn">нет датчика</span>
                    )}
                  </td>
                  <td onClick={(event) => event.stopPropagation()}>
                    <button
                      type="button"
                      className="btn small"
                      onClick={() => onPlanShipment(st.id, safe)}
                    >
                      Отгрузить сюда →
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>
    </div>
  );
}
