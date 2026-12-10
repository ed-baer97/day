import { useEffect, useRef, useState, type Dispatch, type SetStateAction } from "react";
import { api, BATCH_LIST_LIMIT, type BatchRecord } from "../../api/client";
import { messageOf } from "../../catalog";
import { useToast } from "../../components/Toast";
import { batchStatusLabel, dateTime, liters, trailNodeLabel } from "../../format";
import { formatTonnes, litersToTonnes, type Refinery } from "../../refineries";
import type { BatchTrail } from "../../types";

const STATUS_OPTIONS = ["formed", "in_transit", "delivered", "closed"] as const;
type StatusFilter = "all" | (typeof STATUS_OPTIONS)[number];

export default function RefineryBatchesTab({
  refinery,
  batches,
  defaultDensity,
  requestedTrailCode,
  onClearRequestedTrail,
  onBatchesChange,
  onReloadBatches,
}: {
  refinery: Refinery;
  batches: BatchRecord[];
  defaultDensity: number;
  requestedTrailCode: string | null;
  onClearRequestedTrail: () => void;
  onBatchesChange?: Dispatch<SetStateAction<BatchRecord[]>>;
  onReloadBatches?: () => Promise<void>;
}) {
  const toast = useToast();
  const [query, setQuery] = useState("");
  const [statusFilter, setStatusFilter] = useState<StatusFilter>("all");
  const [updatingId, setUpdatingId] = useState<string | null>(null);

  const [activeTrail, setActiveTrail] = useState<BatchTrail | null>(null);
  const [trailLoading, setTrailLoading] = useState(false);
  const [trailError, setTrailError] = useState<string | null>(null);

  const [eventNode, setEventNode] = useState<"factory" | "truck" | "route">("factory");
  const [eventTitle, setEventTitle] = useState("");
  const [eventDesc, setEventDesc] = useState("");
  const [eventSaving, setEventSaving] = useState(false);
  const trailReqRef = useRef(0);

  useEffect(() => {
    setActiveTrail(null);
    setTrailError(null);
    setQuery("");
    setStatusFilter("all");
  }, [refinery.id]);

  async function openTrail(code: string) {
    const cleaned = code.trim();
    if (!cleaned) return;
    const reqId = ++trailReqRef.current;
    setTrailLoading(true);
    setTrailError(null);
    try {
      const trail = await api.trailByCode(cleaned);
      if (trailReqRef.current !== reqId) return;
      setActiveTrail(trail);
    } catch (err) {
      if (trailReqRef.current !== reqId) return;
      setActiveTrail(null);
      setTrailError(messageOf(err, "Цифровой след партии не найден"));
    } finally {
      if (trailReqRef.current === reqId) setTrailLoading(false);
    }
  }

  useEffect(() => {
    if (!requestedTrailCode) return;
    void openTrail(requestedTrailCode);
    onClearRequestedTrail();
  }, [requestedTrailCode, onClearRequestedTrail]);

  async function handleStatusChange(batchId: string, status: string) {
    setUpdatingId(batchId);
    try {
      const updated = await api.updateBatchStatus(batchId, { status });
      onBatchesChange?.((prev) => prev.map((row) => (row.id === batchId ? updated : row)));
      if (activeTrail?.batch.id === batchId) {
        await openTrail(updated.trail_code);
      }
      toast.ok(`Статус партии ${updated.trail_code}: ${batchStatusLabel(status)}`);
    } catch (err) {
      toast.err(messageOf(err));
    } finally {
      setUpdatingId(null);
    }
  }

  async function handleAddFactoryEvent() {
    if (!activeTrail) return;
    const title = eventTitle.trim();
    if (!title) {
      toast.err("Укажите описание события");
      return;
    }
    setEventSaving(true);
    try {
      const updated = await api.addBatchEvent(activeTrail.batch.id, {
        node_type: eventNode,
        title,
        description: eventDesc.trim() || `${refinery.shortName} · ${refinery.city}`,
        ref_entity_type: eventNode === "factory" ? "factory" : undefined,
        ref_entity_id: eventNode === "factory" ? refinery.factoryUuid : undefined,
      });
      setActiveTrail(updated);
      setEventTitle("");
      setEventDesc("");
      toast.ok("Событие добавлено в цифровой след");
    } catch (err) {
      toast.err(messageOf(err));
    } finally {
      setEventSaving(false);
    }
  }

  const filtered = batches.filter((b) => {
    if (statusFilter !== "all" && b.status !== statusFilter) return false;
    const q = query.trim().toLowerCase();
    if (!q) return true;
    return [b.trail_code, b.product_grade, b.notes].some((part) => part?.toLowerCase().includes(q));
  });

  const completedNodes = new Set(activeTrail?.events.map((ev) => ev.node_type) ?? []);

  return (
    <div className="admin-workspace">
      <section className="dash-card">
        <div className="card-head-inline">
          <div>
            <h3 style={{ margin: 0 }}>
              Реестр партий {refinery.shortName} ({filtered.length}
              {batches.length >= BATCH_LIST_LIMIT ? `, макс. ${BATCH_LIST_LIMIT}` : ""})
            </h3>
            <p className="dash-muted" style={{ margin: "4px 0 0" }}>
              Все отгрузки завода и их статус в цепочке Завод → Газовоз → АГЗС.
            </p>
          </div>
          {onReloadBatches ? (
            <button type="button" className="btn secondary small" onClick={() => void onReloadBatches()}>
              Обновить реестр
            </button>
          ) : null}
        </div>

        <div className="st-filter-bar" style={{ margin: "10px 0 12px" }}>
          <input
            type="search"
            className="st-search-input"
            value={query}
            placeholder="Поиск по коду партии, марке или маршруту…"
            onChange={(event) => setQuery(event.target.value)}
          />
          <select
            className="st-select"
            value={statusFilter}
            aria-label="Фильтр по статусу партии"
            onChange={(event) => setStatusFilter(event.target.value as StatusFilter)}
          >
            <option value="all">Все статусы ({batches.length})</option>
            {STATUS_OPTIONS.map((st) => (
              <option key={st} value={st}>
                {batchStatusLabel(st)} ({batches.filter((b) => b.status === st).length})
              </option>
            ))}
          </select>
        </div>

        {filtered.length === 0 ? (
          <p className="empty" style={{ margin: 0 }}>
            <strong>Партий по {refinery.shortName} не найдено</strong>
            <span>Оформите отгрузку во вкладке «Налив» или измените фильтр поиска.</span>
          </p>
        ) : (
          <div className="dash-table-wrap">
            <table className="dash-table">
              <thead>
                <tr>
                  <th>Код партии</th>
                  <th>Марка и плотность</th>
                  <th>Объём / Масса</th>
                  <th>Статус</th>
                  <th>Оформлена</th>
                  <th>Примечание</th>
                  <th>След</th>
                </tr>
              </thead>
              <tbody>
                {filtered.map((b) => {
                  const density =
                    b.density_kg_per_liter != null && b.density_kg_per_liter > 0
                      ? b.density_kg_per_liter
                      : defaultDensity;
                  const tonnes =
                    b.mass_kg != null ? b.mass_kg / 1000 : litersToTonnes(b.volume_liters, density);
                  return (
                    <tr key={b.id}>
                      <td>
                        <strong>{b.trail_code}</strong>
                      </td>
                      <td>
                        <div>{b.product_grade || "ПБТ"}</div>
                        <div className="dash-muted">{density.toFixed(3)} кг/л</div>
                      </td>
                      <td>
                        <strong>{liters(b.volume_liters)}</strong>
                        <div className="dash-muted">{formatTonnes(tonnes)}</div>
                      </td>
                      <td>
                        <select
                          className="st-select"
                          aria-label={`Статус партии ${b.trail_code}`}
                          value={b.status}
                          disabled={updatingId === b.id}
                          onChange={(event) => void handleStatusChange(b.id, event.target.value)}
                        >
                          {STATUS_OPTIONS.map((st) => (
                            <option key={st} value={st}>
                              {batchStatusLabel(st)}
                            </option>
                          ))}
                        </select>
                      </td>
                      <td>{dateTime(b.formed_at || b.created_at)}</td>
                      <td className="dash-muted">{b.notes || "—"}</td>
                      <td>
                        <button
                          type="button"
                          className="btn secondary small"
                          disabled={trailLoading}
                          onClick={() => void openTrail(b.trail_code)}
                        >
                          Цифровой след
                        </button>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </section>

      {trailError ? <p className="tank-error">{trailError}</p> : null}

      {activeTrail ? (
        <section className="dash-card">
          <div className="card-head-inline">
            <div>
              <p className="kicker">Цифровой след партии</p>
              <h4 style={{ margin: 0 }}>
                {activeTrail.batch.trail_code} · {liters(activeTrail.batch.volume_liters)} ·{" "}
                {batchStatusLabel(activeTrail.batch.status)}
              </h4>
            </div>
            <button
              type="button"
              className="btn secondary small"
              onClick={() => setActiveTrail(null)}
            >
              Закрыть след
            </button>
          </div>

          <div className="trail-chain" style={{ marginTop: 12 }}>
            {activeTrail.chain.map((node) => (
              <span key={node} className={`badge ${completedNodes.has(node) ? "ok" : ""}`}>
                {trailNodeLabel(node)}
              </span>
            ))}
          </div>

          {activeTrail.events.length === 0 ? (
            <p className="dash-muted" style={{ marginTop: 10 }}>
              Событий по цепочке пока не зафиксировано.
            </p>
          ) : (
            <ul className="trail-list" style={{ marginTop: 12 }}>
              {activeTrail.events.map((ev) => (
                <li key={ev.id}>
                  <span className="title">
                    {trailNodeLabel(ev.node_type)}: {ev.title}
                    {ev.volume_liters != null ? ` (${liters(ev.volume_liters)})` : ""}
                  </span>
                  <span className="desc">
                    {dateTime(ev.occurred_at)}
                    {ev.description ? ` · ${ev.description}` : ""}
                  </span>
                </li>
              ))}
            </ul>
          )}

          <form
            className="admin-form"
            style={{ marginTop: 16, paddingTop: 14, borderTop: "1px solid var(--line)" }}
            onSubmit={(event) => {
              event.preventDefault();
              void handleAddFactoryEvent();
            }}
          >
            <label>
              Этап цепочки
              <select
                value={eventNode}
                onChange={(event) =>
                  setEventNode(event.target.value as "factory" | "truck" | "route")
                }
              >
                <option value="factory">Завод (НПЗ)</option>
                <option value="truck">Газовоз</option>
                <option value="route">Маршрут / КПП</option>
              </select>
            </label>
            <label>
              Событие НПЗ
              <input
                maxLength={200}
                placeholder="Паспорт качества оформлен / весовой контроль"
                value={eventTitle}
                onChange={(event) => setEventTitle(event.target.value)}
                required
              />
            </label>
            <label>
              Комментарий
              <input
                maxLength={240}
                placeholder="Пломба, № паспорта, весы…"
                value={eventDesc}
                onChange={(event) => setEventDesc(event.target.value)}
              />
            </label>
            <div className="quick-fill-row span-3">
              <span className="dash-muted">Шаблоны НПЗ:</span>
              <button
                type="button"
                className="filter-pill"
                onClick={() => setEventTitle("Паспорт качества оформлен")}
              >
                Паспорт качества
              </button>
              <button
                type="button"
                className="filter-pill"
                onClick={() => setEventTitle("Весовой контроль пройден")}
              >
                Весовой контроль
              </button>
              <button
                type="button"
                className="filter-pill"
                onClick={() => {
                  setEventNode("route");
                  setEventTitle(`Выезд с КПП ${refinery.shortName}`);
                }}
              >
                Выезд с КПП
              </button>
            </div>
            <div className="admin-actions span-3">
              <button type="submit" className="btn secondary small" disabled={eventSaving}>
                {eventSaving ? "Записываем…" : "Добавить событие в след"}
              </button>
            </div>
          </form>
        </section>
      ) : null}
    </div>
  );
}
