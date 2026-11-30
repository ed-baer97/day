import assert from "node:assert/strict";
import type { DispenseReading } from "./src/api/client";
import {
  columnDispenseReport,
  isColumnReportStation,
  stationColumnCount,
} from "./src/columnReport";
import { resolveRange, todayPeriod } from "./src/period";

const now = new Date(2026, 10, 18, 8, 30, 0);
const today = resolveRange(todayPeriod(now), now);

assert.equal(isColumnReportStation({ code: "AGZS-AKT-12", name: "REKON" }), true);
assert.equal(isColumnReportStation({ code: "AKT-12MKR", name: "Актау" }), true);
assert.equal(isColumnReportStation({ code: "AGZS-FILE", name: "Жетыбай" }), false);
assert.equal(
  isColumnReportStation({ code: "AGZS-AKT-12", name: "REKON", columns_mode: "none" }),
  false,
);
assert.equal(
  isColumnReportStation({ code: "AGZS-FILE", name: "Жетыбай", columns_mode: "virtual" }),
  true,
);
assert.equal(
  isColumnReportStation({ code: "AGZS-FILE", name: "Жетыбай", columns_mode: "edge" }),
  true,
);
assert.equal(stationColumnCount({}), 2);
assert.equal(stationColumnCount({ columns_count: 4 }), 4);
assert.equal(stationColumnCount({ columns_count: 12 }), 8);

const report = columnDispenseReport(today);

assert.equal(report.source, "edge");
assert.equal(report.columnCount, 2);
assert.equal(report.columns[0].total, 0);
assert.equal(report.columns[1].total, 0);
assert.equal(report.total, 0);
assert.equal(report.tankOutflowLiters, 0);
assert.equal(report.discrepancyLiters, 0);
assert.equal(report.status, "ok");
assert.equal(report.opsTotal, 0);

const fallbackReport = columnDispenseReport(today, [], { sensorOutflowLiters: 251 });
assert.equal(fallbackReport.columns[0].total, 0);
assert.equal(fallbackReport.columns[1].total, 0);
assert.equal(fallbackReport.total, 0);
assert.equal(fallbackReport.tankOutflowLiters, 251);
assert.equal(fallbackReport.discrepancyLiters, -251);
assert.equal(fallbackReport.status, "ok");
assert.match(fallbackReport.sensorNote, /вне полосы/);
assert.equal(fallbackReport.opsTotal, 0);

const realDispenses: DispenseReading[] = [
  {
    id: "d-1",
    station_id: "st-1",
    tank_id: "tank-r1",
    dispenser_id: "disp-1",
    pump_address: 1,
    mode: "dose",
    volume_liters: 20,
    price_kzt_per_liter: 72,
    started_at: new Date(2026, 10, 18, 2, 10, 0).toISOString(),
    finished_at: new Date(2026, 10, 18, 2, 11, 0).toISOString(),
    external_txn_id: "aska-1",
  },
  {
    id: "d-2",
    station_id: "st-1",
    tank_id: "tank-r1",
    dispenser_id: "disp-2",
    pump_address: 2,
    mode: "full_tank",
    volume_liters: 12.75,
    price_kzt_per_liter: 72,
    started_at: new Date(2026, 10, 18, 4, 20, 0).toISOString(),
    finished_at: new Date(2026, 10, 18, 4, 21, 0).toISOString(),
    external_txn_id: "aska-2",
  },
];
const edgeReport = columnDispenseReport(today, realDispenses);
assert.equal(edgeReport.source, "edge");
assert.equal(edgeReport.columns[0].total, 20);
assert.equal(edgeReport.columns[1].total, 12.75);
assert.equal(edgeReport.total, 32.75);
assert.equal(edgeReport.opsTotal, 2);

const strictEdgeEmpty = columnDispenseReport(today, [], {
  columnCount: 3,
  mode: "edge",
  sensorOutflowLiters: 300,
});
assert.equal(strictEdgeEmpty.source, "edge");
assert.equal(strictEdgeEmpty.columnCount, 3);
assert.equal(strictEdgeEmpty.total, 0);
assert.equal(strictEdgeEmpty.tankOutflowLiters, 300);
assert.equal(strictEdgeEmpty.discrepancyLiters, -300);
assert.equal(strictEdgeEmpty.status, "warn");
assert.equal(strictEdgeEmpty.sensorNote, "уход без колонки");

const virtualFourCols = columnDispenseReport(today, [], {
  columnCount: 4,
  mode: "virtual",
  sensorOutflowLiters: 400,
});
assert.equal(virtualFourCols.source, "edge");
assert.equal(virtualFourCols.columnCount, 4);
assert.equal(virtualFourCols.total, 0);
assert.equal(virtualFourCols.tankOutflowLiters, 400);
assert.equal(virtualFourCols.columns[3].total, 0);

const zeroSensorEdge = columnDispenseReport(
  today,
  [
    {
      ...realDispenses[0],
      id: "d-zero-1",
      volume_liters: 80,
      external_txn_id: "aska-zero-1",
    },
  ],
  { columnCount: 2, mode: "edge", sensorOutflowLiters: 0 },
);
assert.equal(zeroSensorEdge.source, "edge");
assert.equal(zeroSensorEdge.total, 80);
assert.equal(zeroSensorEdge.tankOutflowLiters, 0);
assert.equal(zeroSensorEdge.discrepancyLiters, 80);
assert.equal(zeroSensorEdge.status, "ok");
assert.match(zeroSensorEdge.sensorNote, /ориентир/);

const silentSensorEdge = columnDispenseReport(today, realDispenses, {
  columnCount: 2,
  mode: "edge",
  sensorOutflowLiters: null,
});
assert.equal(silentSensorEdge.source, "edge");
assert.equal(silentSensorEdge.total, 32.75);
assert.equal(silentSensorEdge.tankOutflowLiters, null);
assert.equal(silentSensorEdge.discrepancyLiters, null);
assert.equal(silentSensorEdge.status, "ok");
assert.equal(silentSensorEdge.sensorNote, "датчик недоступен");

const silentSensorIdle = columnDispenseReport(today, [], {
  columnCount: 2,
  mode: "edge",
  sensorOutflowLiters: null,
});
assert.equal(silentSensorIdle.tankOutflowLiters, null);
assert.equal(silentSensorIdle.discrepancyLiters, null);
assert.equal(silentSensorIdle.status, "ok");

const zeroSensorUnder50 = columnDispenseReport(
  today,
  [
    {
      ...realDispenses[0],
      id: "d-zero-40",
      volume_liters: 40,
      external_txn_id: "aska-zero-40",
    },
  ],
  { columnCount: 2, mode: "edge", sensorOutflowLiters: 0 },
);
assert.equal(zeroSensorUnder50.total, 40);
assert.equal(zeroSensorUnder50.tankOutflowLiters, 0);
assert.equal(zeroSensorUnder50.discrepancyLiters, 40);
assert.equal(zeroSensorUnder50.status, "ok");

const zeroSensorIdle = columnDispenseReport(today, [], {
  columnCount: 2,
  mode: "edge",
  sensorOutflowLiters: 0,
});
assert.equal(zeroSensorIdle.tankOutflowLiters, 0);
assert.equal(zeroSensorIdle.discrepancyLiters, 0);
assert.equal(zeroSensorIdle.status, "ok");

const activeSensorWithinTolerance = columnDispenseReport(
  today,
  [
    {
      ...realDispenses[0],
      id: "d-act-140",
      volume_liters: 140,
      external_txn_id: "aska-act-140",
    },
  ],
  { columnCount: 2, mode: "edge", sensorOutflowLiters: 100 },
);
assert.equal(activeSensorWithinTolerance.total, 140);
assert.equal(activeSensorWithinTolerance.tankOutflowLiters, 100);
assert.equal(activeSensorWithinTolerance.discrepancyLiters, 40);
assert.equal(activeSensorWithinTolerance.status, "ok");

const activeSensorOverTolerance = columnDispenseReport(
  today,
  [
    {
      ...realDispenses[0],
      id: "d-act-160",
      volume_liters: 160,
      external_txn_id: "aska-act-160",
    },
  ],
  { columnCount: 2, mode: "edge", sensorOutflowLiters: 100 },
);
assert.equal(activeSensorOverTolerance.total, 160);
assert.equal(activeSensorOverTolerance.tankOutflowLiters, 100);
assert.equal(activeSensorOverTolerance.discrepancyLiters, 60);
assert.equal(activeSensorOverTolerance.status, "ok");

assert.deepEqual(report.operations, []);

const sameHourStart1 = new Date(2026, 10, 18, 2, 10, 5);
const sameHourEnd1 = new Date(2026, 10, 18, 2, 11, 12);
const sameHourStart2 = new Date(2026, 10, 18, 2, 35, 0);
const sameHourEnd2 = new Date(2026, 10, 18, 2, 35, 45);
const thirdStart = new Date(2026, 10, 18, 4, 20, 0);
const thirdEnd = new Date(2026, 10, 18, 4, 21, 0);
const noFinishStart = new Date(2026, 10, 18, 3, 15, 20);
const nullPriceStart = new Date(2026, 10, 18, 1, 5, 10);

const detailedDispenses: DispenseReading[] = [
  {
    id: "op-1",
    station_id: "st-1",
    tank_id: "tank-r1",
    dispenser_id: "disp-1",
    pump_address: 1,
    mode: "dose",
    volume_liters: 18.5,
    price_kzt_per_liter: 72,
    started_at: sameHourStart1.toISOString(),
    finished_at: sameHourEnd1.toISOString(),
    external_txn_id: "aska-op-1",
  },
  {
    id: "op-2",
    station_id: "st-1",
    tank_id: "tank-r1",
    dispenser_id: "disp-1",
    pump_address: 1,
    mode: "full_tank",
    volume_liters: 12.25,
    price_kzt_per_liter: 72,
    started_at: sameHourStart2.toISOString(),
    finished_at: sameHourEnd2.toISOString(),
    external_txn_id: "aska-op-2",
  },
  {
    id: "op-3",
    station_id: "st-1",
    tank_id: "tank-r1",
    dispenser_id: "disp-2",
    pump_address: 2,
    mode: "dose",
    volume_liters: 25,
    price_kzt_per_liter: 74,
    started_at: thirdStart.toISOString(),
    finished_at: thirdEnd.toISOString(),
    external_txn_id: "aska-op-3",
  },
  {
    id: "op-no-finish",
    station_id: "st-1",
    tank_id: "tank-r1",
    dispenser_id: "disp-1",
    pump_address: 1,
    mode: null,
    volume_liters: 5.5,
    price_kzt_per_liter: 0,
    started_at: noFinishStart.toISOString(),
    finished_at: null,
    external_txn_id: "aska-op-no-finish",
  },
  {
    id: "op-null-price",
    station_id: "st-1",
    tank_id: "tank-r1",
    dispenser_id: "disp-2",
    pump_address: 2,
    mode: "recovered_stop",
    volume_liters: 7,
    price_kzt_per_liter: null,
    started_at: nullPriceStart.toISOString(),
    finished_at: null,
    external_txn_id: "aska-op-null-price",
  },
  {
    id: "op-zero-vol",
    station_id: "st-1",
    tank_id: "tank-r1",
    dispenser_id: "disp-1",
    pump_address: 1,
    mode: "dose",
    volume_liters: 0,
    price_kzt_per_liter: 72,
    started_at: sameHourStart1.toISOString(),
    finished_at: sameHourEnd1.toISOString(),
    external_txn_id: "aska-op-zero",
  },
  {
    id: "op-outside",
    station_id: "st-1",
    tank_id: "tank-r1",
    dispenser_id: "disp-1",
    pump_address: 1,
    mode: "dose",
    volume_liters: 30,
    price_kzt_per_liter: 72,
    started_at: new Date(2026, 10, 17, 23, 50, 0).toISOString(),
    finished_at: new Date(2026, 10, 17, 23, 51, 0).toISOString(),
    external_txn_id: "aska-op-outside",
  },
];

const detailedReport = columnDispenseReport(today, detailedDispenses);
assert.equal(detailedReport.operations.length, 5);
assert.deepEqual(
  detailedReport.operations.map((op) => op.id),
  ["op-3", "op-no-finish", "op-2", "op-1", "op-null-price"],
);
for (let i = 1; i < detailedReport.operations.length; i++) {
  assert.ok(detailedReport.operations[i - 1].occurredAtMs >= detailedReport.operations[i].occurredAtMs);
}

const op3 = detailedReport.operations[0];
assert.equal(op3.columnNumber, 2);
assert.equal(op3.columnCode, "ТРК-2");
assert.equal(op3.columnName, "Колонка 2");
assert.equal(op3.startedAt, thirdStart.toISOString());
assert.equal(op3.finishedAt, thirdEnd.toISOString());
assert.equal(op3.occurredAt, thirdEnd.toISOString());
assert.equal(op3.occurredAtMs, thirdEnd.getTime());
assert.equal(op3.volumeLiters, 25);
assert.equal(op3.mode, "dose");
assert.equal(op3.priceKztPerLiter, 74);
assert.equal(op3.amountKzt, 1850);

const opNoFinish = detailedReport.operations[1];
assert.equal(opNoFinish.startedAt, noFinishStart.toISOString());
assert.equal(opNoFinish.finishedAt, null);
assert.equal(opNoFinish.occurredAt, noFinishStart.toISOString());
assert.equal(opNoFinish.priceKztPerLiter, null);
assert.equal(opNoFinish.amountKzt, null);

const op2 = detailedReport.operations[2];
const op1 = detailedReport.operations[3];
assert.equal(op2.columnNumber, 1);
assert.equal(op2.columnCode, "ТРК-1");
assert.equal(op2.columnName, "Колонка 1");
assert.equal(op2.occurredAt, sameHourEnd2.toISOString());
assert.equal(op2.volumeLiters, 12.25);
assert.equal(op2.mode, "full_tank");
assert.equal(op2.priceKztPerLiter, 72);
assert.equal(op2.amountKzt, 882);

assert.equal(op1.columnNumber, 1);
assert.equal(op1.occurredAt, sameHourEnd1.toISOString());
assert.equal(op1.volumeLiters, 18.5);
assert.equal(op1.amountKzt, 1332);
assert.equal(detailedReport.columns[0].amountKzt, 2214);
assert.equal(detailedReport.columns[1].amountKzt, 1850);

const opNullPrice = detailedReport.operations[4];
assert.equal(opNullPrice.priceKztPerLiter, null);
assert.equal(opNullPrice.amountKzt, null);
assert.equal(opNullPrice.mode, "recovered_stop");

console.log("columnReport.check ok");
