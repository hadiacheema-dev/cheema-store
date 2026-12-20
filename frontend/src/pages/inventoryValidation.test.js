import assert from "node:assert/strict";
import test from "node:test";
import { fieldFeedback, inventoryFailure, inventorySaveFailure, paisa, validateInventory } from "./inventoryValidation.js";

const loose = {
  name: "Atta", category: "Chakki", unit: "kg", product_type: "WEIGHT_OR_VOLUME",
  purchase_price: "100", selling_price: "120", stock_quantity: "0", minimum_stock: "5",
  pack_size: "", pack_unit: ""
};
const packaged = { ...loose, unit: "packet", product_type: "PACKAGED" };
const service = { ...loose, product_type: "SERVICE", purchase_price: "", stock_quantity: "", minimum_stock: "" };

test("required fields, prices and stock receive independent messages", () => {
  assert.deepEqual(validateInventory({
    ...loose, name: "  ", category: "\t", purchase_price: "0", selling_price: "-1",
    stock_quantity: "-0.1", minimum_stock: "-2"
  }), {
    name: "required", category: "required", purchase_price: "positive_required",
    selling_price: "positive_required", stock_quantity: "non_negative", minimum_stock: "non_negative"
  });
  assert.deepEqual(validateInventory(loose), {});
  for (const price of ["100", "99.99"]) {
    assert.equal(validateInventory({ ...loose, selling_price: price }).selling_price, "price_order");
  }
  assert.equal(validateInventory({ ...loose, purchase_price: "0.001" }).purchase_price, "decimal_precision");
  assert.equal(validateInventory({ ...loose, stock_quantity: "0.0001" }).stock_quantity, "decimal_precision");
  assert.equal(paisa("000100.0100"), 10001);
});

test("package count, pack size, and measurement units are checked separately", () => {
  assert.deepEqual(validateInventory({
    ...packaged, stock_quantity: "1.5", minimum_stock: "2.5", pack_size: "0", pack_unit: "piece"
  }), {
    stock_quantity: "whole_quantity", minimum_stock: "whole_quantity",
    pack_size: "positive_required", pack_unit: "invalid_unit"
  });
  assert.equal(validateInventory({ ...packaged, pack_size: "50" }).pack_unit, "required");
  assert.equal(validateInventory({ ...packaged, pack_unit: "gram" }).pack_size, "required");
  assert.equal(validateInventory({ ...loose, unit: "piece" }).unit, "invalid_unit");
  assert.equal(fieldFeedback("stock_quantity", "whole_quantity", packaged)[0], "Enter a whole number of packets.");
});

test("services require a positive grinding charge without a purchase price or stock", () => {
  assert.deepEqual(validateInventory(service), {});
  assert.deepEqual(validateInventory({ ...service, selling_price: "-1" }), { selling_price: "positive_required" });
  const [message, urdu] = fieldFeedback("selling_price", "positive_required", service);
  assert.equal(message, "Grinding charge must be greater than zero.");
  assert.match(urdu, /پسائی/);
});

test("structured and legacy errors select safe field messages", () => {
  const visible = new Set(["name", "barcode", "selling_price"]);
  assert.deepEqual(inventorySaveFailure({ response: {
    status: 409, data: { detail: "Barcode already exists" }
  } }, visible), { fields: { barcode: "duplicate_barcode" }, notice: null });
  assert.deepEqual(inventorySaveFailure({ response: {
    status: 422, data: { error: { fields: [{ field: "name", code: "required", message: "private input" }] } }
  } }, visible), { fields: { name: "required" }, notice: null });
  assert.equal(fieldFeedback("name", "required", loose)[0], "Please enter the product name.");
  assert.equal(fieldFeedback("unit", "incompatible_units", loose)[0], "These units cannot be converted for this product.");
});

test("connection, timeout, database and generic failures have distinct retry messages", () => {
  const cases = [
    [{}, "Cannot connect to the store system."],
    [{ code: "ECONNABORTED" }, "The local store system took too long"],
    [{ response: { status: 503, data: { error: { code: "database_unavailable" } } } }, "The local store database"],
    [{ response: { status: 500, data: { detail: "private SQL" } } }, "Unable to save."]
  ];
  for (const [failure, expected] of cases) {
    const { text, urdu, retryable } = inventoryFailure(failure, "save");
    assert.ok(text.startsWith(expected));
    assert.ok(urdu);
    assert.equal(retryable, true);
  }
  assert.equal(inventoryFailure({ response: { status: 404 } }, "save").retryable, undefined);
});
