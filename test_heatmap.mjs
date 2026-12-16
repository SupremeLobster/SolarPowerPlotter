import test from "node:test";
import assert from "node:assert/strict";
import { heatIntensity, heatLimit } from "./static/heatmap.js";

const today = "2026-12-16";
const day = (kwh, covered = 86400, elapsed = 86400) => ({
  kwh,
  covered,
  elapsed,
});

test("nearest rank spans years and switches from maximum at 20 days", () => {
  const rows = {};
  for (let i = 1; i <= 19; i++)
    rows["2025-12-" + String(i).padStart(2, "0")] = day(i);
  assert.equal(heatLimit(rows, today), 19);
  rows["2026-01-01"] = day(300);
  assert.equal(heatLimit(rows, today), 19);
  rows["2026-01-02"] = day(27);
  assert.equal(heatLimit(rows, today), 27);
});

test("ignore aggregates, today, gaps and missing days, allowing DST and minor outages", () => {
  const rows = {
    2026: day(900),
    "2026-12": day(700),
    "2026-03-29": day(20, 82800, 82800),
    "2026-10-25": day(30, 85500, 90000),
    "2026-12-01": day(50, 85500, 90100),
    "2026-12-02": day(70, 0),
    [today]: day(100, 3600, 3600),
  };
  assert.equal(heatLimit(rows, today), 30);
  delete rows["2026-10-25"];
  assert.equal(heatLimit(rows, today), 20);
});

test("empty, zero and first-day histories have finite colors", () => {
  assert.equal(heatLimit({}, today), 0);
  assert.equal(heatLimit({ "2025-12-01": day(0) }, today), 0);
  assert.equal(heatLimit({ [today]: day(3) }, today), 3);
  assert.equal(heatIntensity(0, 0), 0);
});

test("gamma preserves small differences and saturates at the shared limit", () => {
  assert.equal(heatIntensity(15, 30), 0.5 ** 0.8);
  assert.ok(heatIntensity(15.1, 30) > heatIntensity(15, 30));
  assert.equal(heatIntensity(30, 30), 1);
  assert.equal(heatIntensity(100, 30), 1);
});
