import test from "node:test";
import assert from "node:assert/strict";
import {
  charts,
  saveChart,
  cachedEnergy,
  saveEnergy,
  clearReadings,
} from "./static/offline.js";

const storage = new Map();
Object.defineProperty(globalThis, "localStorage", {
  value: {
    getItem: (key) => storage.get(key) ?? null,
    setItem: (key, value) => storage.set(key, value),
    removeItem: (key) => storage.delete(key),
  },
});

test("rolling snapshots replace older frames and date history stays bounded", () => {
  for (const hours of [1, 6, 12, 24]) saveChart("hours=" + hours, { end: 100 });
  saveChart("hours=1", { end: 200 });
  for (let day = 10; day <= 16; day++)
    saveChart("date=2026-12-" + day, { end: day });
  saveChart("date=2026-12-10", { end: 20 });
  saveChart("date=2026-12-17", { end: 17 });
  const saved = charts();
  assert.equal(Object.keys(saved).length, 11);
  assert.equal(saved["hours=1"].end, 200);
  assert.equal(saved["date=2026-12-10"].end, 20);
  assert.equal(saved["date=2026-12-11"], undefined);
});

test("summary replacement and sign-out remove readings but preserve preferences", () => {
  storage.set("theme", "dark");
  saveChart("hours=1", { end: 10 });
  saveChart("date=2026-01-01", { end: 12 });
  saveEnergy({ 2020: { kwh: 1 } });
  saveEnergy({ 2026: { kwh: 2 } });
  assert.deepEqual(cachedEnergy(), { 2026: { kwh: 2 } });
  clearReadings();
  assert.deepEqual(charts(), {});
  assert.deepEqual(cachedEnergy(), {});
  assert.equal(storage.get("theme"), "dark");
});
