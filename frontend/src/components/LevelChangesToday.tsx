import { useEffect, useState } from "react";
import { api, type LevelReading, type TankDevice } from "../api/client";
import { dateTime, liters, percentLabel, signedLiters } from "../format";
import { useViewPeriod } from "../liveLevels";
import { fineFillPercent, POLL_MS, SENSOR_POLL_SECONDS } from "../policy";
import PeriodSwitch from "./PeriodSwitch";

function withFineBottom(rows: LevelReading[], capacity: number): LevelReading[] {
  const chronological = [...rows].sort(
    (a, b) => new Date(a.recorded_at).getTime() - new Date(b.recorded_at).getTime()
  );
  let previous: number | null = null;
  const next = chronological.map((row, index) => {
    const fine = fineFillPercent(row.volts);
    const useFine = fine != null && (row.fill_percent == null || row.fill_percent < 1);
    const remainder =
      useFine && capacity > 0 ? (fine / 100) * capacity : row.remainder_liters;
    const fill = useFine ? fine : row.fill_percent;
    const delta = index === 0 || previous == null ? row.delta_liters : remainder - previous;
    previous = remainder;
    return { ...row, remainder_liters: remainder, fill_percent: fill, delta_liters: delta };
  });
  next.reverse();
  return next;
}

export default function LevelChangesToday({ stationId }: { stationId: string }) {
  const { range } = useViewPeriod();
  const [devices, setDevices] = useState<TankDevice[]>([]);
  const [devicesLoading, setDevicesLoading] = useState(true);
  const [tankId, setTankId] = useState<string>("");
  const [rows, setRows] = useState<LevelReading[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    let live = true;
    setDevicesLoading(true);
    setDevices([]);
    setTankId("");
    setRows([]);
    api
      .tankDevices(stationId)
      .then((list) => {
        if (!live) return;
        setDevices(list);
        setTankId(list[0]?.id || "");
      })
      .catch(() => {
        if (!live) return;
        setDevices([]);
        setTankId("");
      })
      .finally(() => {
        if (live) setDevicesLoading(false);
      });
    return () => {
      live = false;
    };
  }, [stationId]);

  const sinceMs = range.start.getTime();
  const untilMs = range.end.getTime();
  const followLive = range.includesNow;

  useEffect(() => {
    if (!tankId) {
      setRows([]);
      setLoading(false);
      return;
    }
    let live = true;
    let inFlight = false;
    async function load(background: boolean) {
      if (inFlight) return;
      inFlight = true;
      if (!background) setLoading(true);
      setError(null);
      try {
        const next = await api.tankLevels(stationId, tankId, new Date(sinceMs).toISOString(), 5000);
        if (!live) return;
        setRows(next.filter((row) => new Date(row.recorded_at).getTime() < untilMs));
      } catch (err) {
        if (!live) return;
        if (!background) setRows([]);
        setError(err instanceof Error ? err.message : "Не удалось загрузить журнал");
      } finally {
        inFlight = false;
        if (live && !background) setLoading(false);
      }
    }
    void load(false);
    if (!followLive) {
      return () => {
        live = false;
      };
    }
    const timer = window.setInterval(() => void load(true), POLL_MS);
    return () => {
      live = false;
      window.clearInterval(timer);
    };
  }, [stationId, tankId, sinceMs, untilMs, followLive]);

  if (devicesLoading) {
    return (
      <section className="admin-level-log">
        <h3 className="admin-sub">{range.journalTitle}</h3>
        <p className="dash-muted">Загрузка резервуаров…</p>
      </section>
    );
  }

  if (devices.length === 0) {
    return (
      <section className="admin-level-log">
        <h3 className="admin-sub">{range.journalTitle}</h3>
        <p className="dash-muted">Резервуаров пока нет — журнал появится после добавления датчика.</p>
      </section>
    );
  }

  const capacity = devices.find((device) => device.id === tankId)?.capacity_liters ?? 0;
  const shown = withFineBottom(rows, capacity);

  return (
    <section className="admin-level-log">
      <div className="admin-level-log-head">
        <div>
          <h3 className="admin-sub">{range.journalTitle}</h3>
          <PeriodSwitch />
        </div>
        {devices.length > 1 ? (
          <select
            className="st-select"
            aria-label="Резервуар"
            value={tankId}
            onChange={(event) => setTankId(event.target.value)}
          >
            {devices.map((device) => (
              <option key={device.id} value={device.id}>
                {device.code}
              </option>
            ))}
          </select>
        ) : (
          <span className="dash-muted">Резервуар {devices[0]?.code}</span>
        )}
      </div>
      <p className="dash-muted">
        Датчик опрашивается раз в {SENSOR_POLL_SECONDS / 60} мин. В журнал попадает сдвиг от
        последнего записанного замера на 0,02 В и больше. Ниже 1 %: 0,07 В = 0 %, 0,70 В = 1 %,
        шаг 0,1 %.
      </p>
      {error ? <p className="tank-error">{error}</p> : null}
      {loading && rows.length === 0 ? <p className="dash-muted">Загрузка…</p> : null}
      {!loading && rows.length === 0 && !error ? (
        <p className="dash-muted">{range.emptyJournal}</p>
      ) : null}
      {shown.length > 0 ? (
        <div className="dash-table-wrap">
          <table className="dash-table">
            <thead>
              <tr>
                <th>Время</th>
                <th>Остаток</th>
                <th>%</th>
                <th>Изменение</th>
                <th>В</th>
              </tr>
            </thead>
            <tbody>
              {shown.map((row) => (
                <tr key={row.id}>
                  <td>{dateTime(row.recorded_at)}</td>
                  <td>{liters(row.remainder_liters)}</td>
                  <td>{percentLabel(row.fill_percent)}</td>
                  <td>
                    {row.delta_liters == null ? "старт дня" : signedLiters(row.delta_liters)}
                  </td>
                  <td>
                    {row.volts == null
                      ? "—"
                      : row.volts.toLocaleString("ru-RU", {
                          minimumFractionDigits: 2,
                          maximumFractionDigits: 2,
                        })}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : null}
    </section>
  );
}
