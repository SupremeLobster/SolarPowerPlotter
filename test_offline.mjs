import test from "node:test";
import assert from "node:assert/strict";
import {
  charts,
  savedPair,
  savePair,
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

test("only seven daily comparisons survive and logout removes them", () => {
  for (let i = 0; i < 8; i++)
    savePair("date=2026-03-1" + i + "&reference=average", {
      selected: [i],
      reference: [null],
    });
  assert.equal(savedPair("date=2026-03-10&reference=average"), undefined);
  assert.deepEqual(
    savedPair("date=2026-03-17&reference=average").selected,
    [7],
  );
  clearReadings();
  assert.equal(savedPair("date=2026-03-17&reference=average"), undefined);
});
