import test from "node:test";
import assert from "node:assert/strict";
import { annualSeries, lastYear, rolling, shiftDay } from "./static/periods.js";
const sample = (kwh) => ({ covered: 10, kwh, elapsed: 10 });
test("calendar dates and rolling windows include zeros but skip gaps", () => {
  assert.equal(shiftDay("2026-01-01", -1), "2025-12-31");
  assert.equal(lastYear("2024-02-29"), "2023-02-28");
  const rows = {
    "2026-01-01": sample(2),
    "2025-12-30": sample(0),
    "2025-12-02": sample(9),
    "2025-01-01": sample(5),
  };
  assert.deepEqual(rolling(rows, "2026-01-01", 30), { days: 2, kwh: 2 });
  assert.deepEqual(rolling(rows, "2026-01-01", 365), { days: 3, kwh: 11 });
});
test("annual changes use paired past days and monthly means include observed zero", () => {
  const rows = {
    2026: sample(10),
    2025: sample(4),
    "2026-01": sample(0),
    "2026-03": sample(10),
    "2025-01": sample(2),
    "2025-03": sample(2),
    "2026-03-01": sample(3),
    "2025-03-01": sample(2),
    "2026-03-02": sample(7),
    "2025-03-02": sample(0),
  };
  const { series, means } = annualSeries(rows, "2026-03-02");
  assert.deepEqual(means.slice(0, 3), [1, null, 6]);
  assert.deepEqual(series[0].cumulative.slice(0, 3), [0, null, 10]);
  assert.equal(series[0].change, 0.5);
  assert.equal(series[0].days, 1);
  assert.equal(series[1].change, null);
});
