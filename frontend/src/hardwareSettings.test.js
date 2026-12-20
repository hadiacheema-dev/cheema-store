import assert from "node:assert/strict";
import test from "node:test";
import { validateScaleReading } from "./hardwareSettings.js";

test("scale readings require stability, supported units, positive values and supported precision", () => {
  assert.equal(validateScaleReading("1.250", "kg", true).valid, true);
  assert.equal(validateScaleReading("250", "gram", true).valid, true);
  assert.equal(validateScaleReading("1.250", "kg", false).valid, false);
  assert.equal(validateScaleReading("1.2", "gram", true).valid, false);
  assert.equal(validateScaleReading("1.2345", "kg", true).valid, false);
  assert.equal(validateScaleReading("0", "kg", true).valid, false);
  assert.equal(validateScaleReading("2", "lb", true).valid, false);
});
