import { useEffect, useState, type Dispatch, type SetStateAction } from "react";
import {
  api,
  type BatchRecord,
  type CatalogStation,
  type CatalogTruck,
} from "../../api/client";
import { messageOf, useCatalog } from "../../catalog";
import { useToast } from "../../components/Toast";
import {
  batchStatusLabel,
  dateTime,
  liters,
  percentLabel,
  phaseLabel,
  stationRegion,
} from "../../format";
import type { LiveLevel } from "../../liveLevels";
import { safeRefillLiters } from "../../policy";
import {
  formatTonnes,
  litersToTonnes,
  nextBatchTrailCode,
  type Refinery,
  type RefineryGas,
} from "../../refineries";

export type LoadingDraftPrefill = {
  key: number;
  truckId?: string;
  stationId?: string;
  volumeLiters?: number;
};

export default function RefineryLoadingTab({
  refinery,
  gas,
  defaultDensity,
  batches,
  allBatches,
  stations,
  trucks,
  byCode,
  draft,
  onBatchesChange,
  onOpenTrail,
}: {
  refinery: Refinery;
  gas: RefineryGas;
  defaultDensity: number;
  batches: BatchRecord[];
  allBatches: BatchRecord[];
  stations: CatalogStation[];
  trucks: CatalogTruck[];
  byCode: Map<string, LiveLevel>;
  draft: LoadingDraftPrefill | null;
  onBatchesChange?: Dispatch<SetStateAction<BatchRecord[]>>;
  onOpenTrail: (trailCode: string) => void;
}) {
  const toast = useToast();
  const catalog = useCatalog();

  const [trailCode, setTrailCode] = useState(() => nextBatchTrailCode(refinery, allBatches));
  const [codeEdited, setCodeEdited] = useState(false);
  const [grade, setGrade] = useState<string>(refinery.grades[0] ?? "ПБТ");
  const [densityStr, setDensityStr] = useState(() => String(defaultDensity || refinery.defaultDensity));
  const [volumeStr, setVolumeStr] = useState("18000");
  const [massStr, setMassStr] = useState(() =>
    String(Math.round(18000 * (defaultDensity || refinery.defaultDensity)))
  );
  const [truckId, setTruckId] = useState("");
  const [stationId, setStationId] = useState("");
  const [notes, setNotes] = useState("");
  const [markInTransit, setMarkInTransit] = useState(true);
  const [saving, setSaving] = useState(false);
  const [updatingId, setUpdatingId] = useState<string | null>(null);

  useEffect(() => {
    setTrailCode(nextBatchTrailCode(refinery, allBatches));
    setCodeEdited(false);
    setGrade(refinery.grades[0] ?? "ПБТ");
    const d = defaultDensity || refinery.defaultDensity;
    setDensityStr(String(d));
    const vol = Number(volumeStr.replace(",", "."));
    if (Number.isFinite(vol) && vol > 0) {
      setMassStr(String(Math.round(vol * d)));
    }
    setNotes("");
  }, [refinery.id]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    if (!codeEdited) {
      setTrailCode(nextBatchTrailCode(refinery, allBatches));
    }
  }, [allBatches, codeEdited, refinery]);

  useEffect(() => {
    if (!draft) return;
    if (draft.truckId !== undefined) setTruckId(draft.truckId);
    if (draft.stationId !== undefined) setStationId(draft.stationId);
    if (draft.volumeLiters != null && draft.volumeLiters > 0) {
      const rounded = Math.round(draft.volumeLiters);
      const d = parseNum(densityStr) ?? defaultDensity;
      setVolumeStr(String(rounded));
      setMassStr(String(Math.round(rounded * d)));
    }
  }, [draft]); // eslint-disable-line react-hooks/exhaustive-deps

  function parseNum(value: string): number | null {
    const parsed = Number(value.replace(",", ".").trim());
    return Number.isFinite(parsed) ? parsed : null;
  }

  function handleVolumeChange(next: string) {
    setVolumeStr(next);
    const v = parseNum(next);
    const d = parseNum(densityStr);
    if (v != null && v > 0 && d != null && d > 0) {
      setMassStr(String(Math.round(v * d)));
    } else if (!next.trim()) {
      setMassStr("");
    }
  }

  function handleMassChange(next: string) {
    setMassStr(next);
    const m = parseNum(next);
    const d = parseNum(densityStr);
    if (m != null && m > 0 && d != null && d > 0) {
      setVolumeStr(String(Math.round(m / d)));
    } else if (!next.trim()) {
      setVolumeStr("");
    }
  }

  function handleDensityChange(next: string) {
    setDensityStr(next);
    const d = parseNum(next);
    const v = parseNum(volumeStr);
    if (d != null && d > 0 && d <= 2 && v != null && v > 0) {
      setMassStr(String(Math.round(v * d)));
    }
  }

  const chosenTruck = trucks.find((t) => t.id === truckId) ?? null;
  const chosenStation = stations.find((s) => s.id === stationId) ?? null;
  const chosenStationLive = chosenStation ? byCode.get(chosenStation.code) : undefined;
  const chosenStationNeed =
    chosenStationLive && chosenStationLive.tanks.length > 0
      ? safeRefillLiters(chosenStationLive.capacity, chosenStationLive.remainder)
      : null;

  const sortedStations = [...stations].sort((a, b) => {
    const fa = byCode.get(a.code)?.fill ?? 101;
    const fb = byCode.get(b.code)?.fill ?? 101;
    return fa - fb || a.name.localeCompare(b.name, "ru");
  });

  const numericVol = parseNum(volumeStr);
  const numericDensity = parseNum(densityStr);
  const numericMass = parseNum(massStr);

  const exceedsQuota =
    gas.allocatedLiters > 0 &&
    numericVol != null &&
    numericVol > 0 &&
    gas.shippedLiters + numericVol > gas.allocatedLiters;

  const activeQueue = batches.filter((b) => b.status === "formed" || b.status === "in_transit");

  async function handleSubmit() {
    const cleanCode = trailCode.trim();
    if (!cleanCode) {
      toast.err("Укажите код партии");
      return;
    }
    if (numericVol == null || numericVol <= 0 || numericVol > 1_000_000) {
      toast.err("Объём налива должен быть от 1 до 1 000 000 л");
      return;
    }
    if (numericDensity == null || numericDensity <= 0 || numericDensity > 2) {
      toast.err("Плотность должна быть в диапазоне (0; 2.0] кг/л");
      return;
    }
    if (numericMass != null && (numericMass <= 0 || numericMass > 1_000_000)) {
      toast.err("Масса должна быть от 1 до 1 000 000 кг");
      return;
    }

    const noteParts = [
      refinery.shortName,
      chosenTruck ? `Газовоз ${chosenTruck.plate_number}` : "",
      chosenStation ? `→ ${chosenStation.name} (${chosenStation.code})` : "",
      notes.trim(),
    ].filter(Boolean);

    setSaving(true);
    try {
      const created = await api.createBatch({
        trail_code: cleanCode,
        factory_id: refinery.factoryUuid,
        product_grade: grade.slice(0, 32),
        density_kg_per_liter: numericDensity,
        volume_liters: numericVol,
        mass_kg: numericMass ?? Math.round(numericVol * numericDensity),
        notes: noteParts.join(" · "),
      });

      await api.addBatchEvent(created.id, {
        node_type: "factory",
        title: `Налив на эстакаде ${refinery.shortName}`,
        description: `${grade}, плотность ${numericDensity.toFixed(3)} кг/л, масса ${formatTonnes(
          litersToTonnes(numericVol, numericDensity)
        )}`,
        ref_entity_type: "factory",
        ref_entity_id: refinery.factoryUuid,
        volume_liters: numericVol,
      });

      let latestStatus = created.status;
      if (chosenTruck) {
        await api.addBatchEvent(created.id, {
          node_type: "truck",
          title: `Отгружен в газовоз ${chosenTruck.plate_number}`,
          description: chosenTruck.carrier_name || "Цистерна опломбирована",
          ref_entity_type: "truck",
          ref_entity_id: chosenTruck.id,
          volume_liters: numericVol,
          status: markInTransit ? "in_transit" : undefined,
        });
        if (markInTransit) {
          latestStatus = "in_transit";
          try {
            await api.updateTruck(chosenTruck.id, { status: "in_transit" });
            void catalog.reload();
          } catch {
            /* не срываем оформление партии при ошибке обновления статуса газовоза */
          }
        }
      }

      if (chosenStation) {
        await api.addBatchEvent(created.id, {
          node_type: "station",
          title: `Пункт назначения: ${chosenStation.name}`,
          description: chosenStation.address || chosenStation.code,
          ref_entity_type: "station",
          ref_entity_id: chosenStation.id,
        });
      }

      const finalRecord: BatchRecord = { ...created, status: latestStatus };
      onBatchesChange?.((prev) => [finalRecord, ...prev]);
      setCodeEdited(false);
      setTrailCode(nextBatchTrailCode(refinery, [finalRecord, ...allBatches]));
      setNotes("");
      toast.ok(`Отгрузка ${finalRecord.trail_code} (${liters(numericVol)}) оформлена`);
    } catch (err) {
      toast.err(messageOf(err));
    } finally {
      setSaving(false);
    }
  }

  async function quickStatus(batch: BatchRecord, status: "in_transit" | "delivered" | "closed") {
    setUpdatingId(batch.id);
    try {
      const updated = await api.updateBatchStatus(batch.id, { status });
      onBatchesChange?.((prev) => prev.map((row) => (row.id === batch.id ? updated : row)));
      toast.ok(`Партия ${updated.trail_code}: ${batchStatusLabel(status)}`);
    } catch (err) {
      toast.err(messageOf(err));
    } finally {
      setUpdatingId(null);
    }
  }

  return (
    <div className="admin-workspace">
      <section className="dash-card">
        <div className="card-head-inline">
          <div>
            <h3 style={{ margin: 0 }}>Оформить отгрузку газовоза (налив на эстакаде)</h3>
            <p className="dash-muted" style={{ margin: "4px 0 0" }}>
              Партия привязывается к {refinery.shortName}, газовозу и АГЗС с автоматической записью в
              цифровой след.
            </p>
          </div>
          <span className="badge">постов налива: {refinery.loadingBays}</span>
        </div>

        {exceedsQuota ? (
          <div className="quota-alert-banner" role="alert">
            <strong>Внимание: превышение квоты</strong>
            <span>
              С учётом этой отгрузки будет выбрано {liters(gas.shippedLiters + (numericVol ?? 0))} при
              лимите {liters(gas.allocatedLiters)}.
            </span>
          </div>
        ) : null}

        <form
          className="admin-form"
          style={{ marginTop: 12 }}
          onSubmit={(event) => {
            event.preventDefault();
            void handleSubmit();
          }}
        >
          <label>
            Код партии (Trail Code)
            <div style={{ display: "flex", gap: 6 }}>
              <input
                style={{ flex: 1, minWidth: 0 }}
                value={trailCode}
                maxLength={64}
                onChange={(event) => {
                  setTrailCode(event.target.value);
                  setCodeEdited(true);
                }}
                required
              />
              <button
                type="button"
                className="btn secondary small"
                title="Сгенерировать следующий код"
                onClick={() => {
                  setCodeEdited(false);
                  setTrailCode(nextBatchTrailCode(refinery, allBatches));
                }}
              >
                Авто
              </button>
            </div>
          </label>

          <label>
            Марка СУГ
            <select value={grade} onChange={(event) => setGrade(event.target.value)}>
              {refinery.grades.map((g) => (
                <option key={g} value={g}>
                  {g}
                </option>
              ))}
            </select>
          </label>

          <label>
            Плотность, кг/л
            <input
              inputMode="decimal"
              value={densityStr}
              onChange={(event) => handleDensityChange(event.target.value)}
              required
            />
          </label>

          <label>
            Объём налива, л
            <input
              inputMode="decimal"
              value={volumeStr}
              onChange={(event) => handleVolumeChange(event.target.value)}
              required
            />
          </label>

          <label>
            Масса по весам, кг ({formatTonnes(numericMass != null ? numericMass / 1000 : null)})
            <input
              inputMode="decimal"
              value={massStr}
              onChange={(event) => handleMassChange(event.target.value)}
            />
          </label>

          <label>
            Примечание (ТТН, эстакада, паспорт)
            <input
              maxLength={240}
              placeholder="ТТН №…, паспорт качества, эстакада 1"
              value={notes}
              onChange={(event) => setNotes(event.target.value)}
            />
          </label>

          <label>
            Газовоз
            <select value={truckId} onChange={(event) => setTruckId(event.target.value)}>
              <option value="">— не выбран —</option>
              {trucks.map((tr) => (
                <option key={tr.id} value={tr.id}>
                  {tr.plate_number} · {liters(tr.capacity_liters)} · {phaseLabel(tr.status)}
                </option>
              ))}
            </select>
          </label>

          <label>
            АГЗС назначения
            <select value={stationId} onChange={(event) => setStationId(event.target.value)}>
              <option value="">— не выбрана —</option>
              {sortedStations.map((st) => {
                const live = byCode.get(st.code);
                const fill = live && live.tanks.length > 0 ? live.fill : null;
                return (
                  <option key={st.id} value={st.id}>
                    {st.name} ({fill != null ? percentLabel(fill) : "нет замера"} ·{" "}
                    {stationRegion(st)})
                  </option>
                );
              })}
            </select>
          </label>

          {chosenTruck ? (
            <label className="admin-check">
              <input
                type="checkbox"
                checked={markInTransit}
                onChange={(event) => setMarkInTransit(event.target.checked)}
              />
              Перевести газовоз в статус «в пути»
            </label>
          ) : (
            <div className="dash-muted" style={{ alignSelf: "end", paddingBottom: 8 }}>
              Можно оформить партию на хранение/самовывоз без выбора газовоза.
            </div>
          )}

          {(chosenTruck || chosenStationNeed != null) && (
            <div className="quick-fill-row span-3">
              <span className="dash-muted">Быстрое заполнение объёма:</span>
              {chosenTruck ? (
                <>
                  <button
                    type="button"
                    className="filter-pill"
                    onClick={() => handleVolumeChange(String(Math.round(chosenTruck.capacity_liters * 0.85)))}
                  >
                    85% цистерны ({liters(chosenTruck.capacity_liters * 0.85)})
                  </button>
                  <button
                    type="button"
                    className="filter-pill"
                    onClick={() => handleVolumeChange(String(Math.round(chosenTruck.capacity_liters)))}
                  >
                    100% цистерны ({liters(chosenTruck.capacity_liters)})
                  </button>
                </>
              ) : null}
              {chosenStationNeed != null && chosenStationNeed > 0 ? (
                <button
                  type="button"
                  className="filter-pill"
                  onClick={() => handleVolumeChange(String(Math.round(chosenStationNeed)))}
                >
                  По потребности АГЗС ({liters(chosenStationNeed)})
                </button>
              ) : null}
            </div>
          )}

          <div className="admin-actions span-3">
            <button type="submit" className="btn small" disabled={saving}>
              {saving ? "Оформляем отгрузку…" : "Оформить отгрузку с НПЗ"}
            </button>
          </div>
        </form>
      </section>

      <section className="dash-card">
        <div className="card-head-inline">
          <h3>Очередь налива и активные рейсы ({activeQueue.length})</h3>
          <span className="dash-muted">
            На погрузке и в пути с {refinery.shortName}
          </span>
        </div>

        {activeQueue.length === 0 ? (
          <p className="dash-muted" style={{ margin: 0 }}>
            Активных отгрузок в очереди налива или в пути сейчас нет.
          </p>
        ) : (
          <div className="dash-table-wrap">
            <table className="dash-table">
              <thead>
                <tr>
                  <th>Партия</th>
                  <th>Марка</th>
                  <th>Объём / Масса</th>
                  <th>Этап</th>
                  <th>Оформлена</th>
                  <th>Маршрут и примечание</th>
                  <th>Действия</th>
                </tr>
              </thead>
              <tbody>
                {activeQueue.map((b) => {
                  const massTonnes =
                    b.mass_kg != null
                      ? b.mass_kg / 1000
                      : litersToTonnes(b.volume_liters, b.density_kg_per_liter || defaultDensity);
                  return (
                    <tr key={b.id}>
                      <td>
                        <strong>{b.trail_code}</strong>
                      </td>
                      <td>{b.product_grade || "ПБТ"}</td>
                      <td>
                        <strong>{liters(b.volume_liters)}</strong>
                        <div className="dash-muted">{formatTonnes(massTonnes)}</div>
                      </td>
                      <td>
                        <span className={`badge ${b.status === "in_transit" ? "ok" : "warn"}`}>
                          {batchStatusLabel(b.status)}
                        </span>
                      </td>
                      <td>{dateTime(b.formed_at || b.created_at)}</td>
                      <td className="dash-muted">{b.notes || "—"}</td>
                      <td>
                        <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
                          {b.status === "formed" ? (
                            <button
                              type="button"
                              className="btn secondary small"
                              disabled={updatingId === b.id}
                              onClick={() => void quickStatus(b, "in_transit")}
                            >
                              В путь
                            </button>
                          ) : null}
                          {b.status !== "delivered" ? (
                            <button
                              type="button"
                              className="btn secondary small"
                              disabled={updatingId === b.id}
                              onClick={() => void quickStatus(b, "delivered")}
                            >
                              Доставлена
                            </button>
                          ) : null}
                          <button
                            type="button"
                            className="btn secondary small"
                            onClick={() => onOpenTrail(b.trail_code)}
                          >
                            След
                          </button>
                        </div>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </section>
    </div>
  );
}
