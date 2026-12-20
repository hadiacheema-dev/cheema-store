import assert from "node:assert/strict";
import test from "node:test";
import { barcodeKeyAction } from "./barcodeKeys.js";

test("Enter accepts barcode text and consumes empty or held Enter in a form", () => {
  assert.equal(barcodeKeyAction({ key: "Enter" }, "0001001"), "scan");
  assert.equal(barcodeKeyAction({ key: "Enter" }, ""), "consume");
  assert.equal(barcodeKeyAction({ key: "Enter", repeat: true }, "1001"), "consume");
  assert.equal(barcodeKeyAction({ key: "Enter" }, "1001", { readOnly: true }), "consume");
});

test("Tab capture is opt-in and preserves keyboard navigation when there is no scan", () => {
  assert.equal(barcodeKeyAction({ key: "Tab" }, "0001001"), null);
  assert.equal(barcodeKeyAction({ key: "Tab" }, "0001001", { acceptTab: true }), "scan");
  assert.equal(barcodeKeyAction({ key: "Tab" }, " ", { acceptTab: true }), null);
  assert.equal(barcodeKeyAction({ key: "Tab", shiftKey: true }, "1001", { acceptTab: true }), null);
});

test("normal input and composition keystrokes are left to the browser", () => {
  for (const event of [{ key: "0" }, { key: "/" }, { key: "ArrowLeft" }, { key: "Enter", isComposing: true }]) {
    assert.equal(barcodeKeyAction(event, "0001001"), null);
  }
});
