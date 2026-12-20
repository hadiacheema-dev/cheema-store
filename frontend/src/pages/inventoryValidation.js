const fieldNames = {
  name: ["product name", "چیز کا نام"],
  name_urdu: ["Urdu name", "اردو نام"],
  barcode: ["barcode", "بارکوڈ"],
  category: ["category", "زمرہ"],
  product_type: ["product type", "چیز کی قسم"],
  unit: ["unit", "اکائی"],
  pack_unit: ["pack size unit", "پیک کی اکائی"],
  pack_size: ["pack size", "پیک کا سائز"],
  purchase_price: ["purchase price", "قیمتِ خرید"],
  selling_price: ["selling price", "قیمتِ فروخت"],
  stock_quantity: ["stock quantity", "اسٹاک کی مقدار"],
  minimum_stock: ["minimum stock", "کم از کم اسٹاک"],
  quantity: ["quantity", "مقدار"],
  from_unit: ["original unit", "اصل اکائی"],
  to_unit: ["target unit", "مطلوبہ اکائی"]
};

const legacyCodes = {
  missing: "required", string_too_short: "required", string_too_long: "text_too_long",
  greater_than: "positive_required", greater_than_equal: "non_negative",
  decimal_max_places: "decimal_precision", decimal_max_digits: "number_too_large",
  decimal_whole_digits: "number_too_large", decimal_parsing: "invalid_number", decimal_type: "invalid_number",
  finite_number: "invalid_number", enum: "invalid_choice"
};

function decimal(value) {
  const match = /^([+-]?)(\d*)(?:\.(\d*))?$/.exec(String(value).trim());
  if (!match || !(match[2] || match[3])) return null;
  const whole = match[2].replace(/^0+/, "");
  const fraction = (match[3] ?? "").replace(/0+$/, "");
  return { whole, fraction, negative: match[1] === "-", zero: !whole && !fraction };
}

export function paisa(value) {
  const parts = decimal(value);
  if (!parts || parts.negative || parts.whole.length > 10 || parts.fraction.length > 2) return null;
  return Number(parts.whole) * 100 + Number(parts.fraction.padEnd(2, "0"));
}

function numberError(value, places, { positive = false, whole = false } = {}) {
  if (!String(value ?? "").trim()) return "required";
  const parts = decimal(value);
  if (!parts) return "invalid_number";
  if (positive && (parts.negative || parts.zero)) return "positive_required";
  if (parts.negative && !parts.zero) return "non_negative";
  if (whole && parts.fraction) return "whole_quantity";
  if (parts.fraction.length > places) return "decimal_precision";
  if (parts.whole.length > 12 - places) return "number_too_large";
  return null;
}

export function validateInventory(form) {
  const errors = {};
  const service = form.product_type === "SERVICE";
  const packaged = form.product_type === "PACKAGED";
  if (!form.name.trim()) errors.name = "required";
  if (!form.category.trim()) errors.category = "required";
  if (!["WEIGHT_OR_VOLUME", "PACKAGED", "SERVICE"].includes(form.product_type)) errors.product_type = "invalid_choice";
  const units = service ? ["kg"] : packaged ? ["packet", "bottle", "piece"] : ["kg", "litre"];
  if (!units.includes(form.unit)) errors.unit = "invalid_unit";

  const checkNumber = (field, places, rules) => {
    const error = numberError(form[field], places, rules);
    if (error) errors[field] = error;
  };
  if (!service) {
    checkNumber("purchase_price", 2, { positive: true });
    checkNumber("stock_quantity", 3, { whole: packaged });
    checkNumber("minimum_stock", 3, { whole: packaged });
  }
  checkNumber("selling_price", 2, { positive: true });
  if (!service && !errors.selling_price && !errors.purchase_price && paisa(form.selling_price) <= paisa(form.purchase_price)) {
    errors.selling_price = "price_order";
  }

  if (packaged) {
    if (form.pack_size.trim() || form.pack_unit) checkNumber("pack_size", 3, { positive: true });
    if (form.pack_size.trim() && !form.pack_unit) errors.pack_unit = "required";
    if (form.pack_unit && !["kg", "gram", "litre", "ml"].includes(form.pack_unit)) errors.pack_unit = "invalid_unit";
  }
  return errors;
}

export function fieldFeedback(field, code, form) {
  const service = form.product_type === "SERVICE";
  const [label, urdu] = (service && field === "name" && ["service name", "خدمت کا نام"])
    || (service && field === "selling_price" && ["grinding charge", "پسائی کا معاوضہ"])
    || fieldNames[field] || ["value", "قدر"];
  switch (code) {
    case "required":
      return [`Please ${["category", "unit", "pack_unit", "product_type"].includes(field) ? "select" : "enter"} the ${label}.`,
        `براہِ کرم ${urdu} درج کریں۔`];
    case "positive_required":
      return [`${label[0].toUpperCase() + label.slice(1)} must be greater than zero.`, `${urdu} صفر سے زیادہ ہونا چاہیے۔`];
    case "price_order":
      return ["Selling price must be greater than purchase price.", "قیمتِ فروخت، قیمتِ خرید سے زیادہ ہونی چاہیے۔"];
    case "non_negative":
      return [`${label[0].toUpperCase() + label.slice(1)} cannot be negative.`, `${urdu} منفی نہیں ہو سکتا۔`];
    case "whole_quantity": {
      const count = { packet: "packets", bottle: "bottles", piece: "pieces" }[form.unit] ?? "packages";
      return [`Enter a whole number of ${count}.`, "تعداد پوری ہونی چاہیے، اعشاریہ کے بغیر۔"];
    }
    case "duplicate_barcode":
      return ["This barcode is already assigned to another product.", "یہ بارکوڈ پہلے سے کسی اور چیز کے لیے استعمال ہو رہا ہے۔"];
    case "decimal_precision": {
      const places = ["purchase_price", "selling_price"].includes(field) ? 2 : 3;
      return [`Use up to ${places} decimal places.`, `اعشاریہ کے بعد زیادہ سے زیادہ ${places} ہندسے درج کریں۔`];
    }
    case "number_too_large":
    case "quantity_out_of_range":
      return ["Enter a smaller number.", "اس سے چھوٹا عدد درج کریں۔"];
    case "invalid_number":
      return [`Enter a valid number for ${label}.`, `${urdu} کے لیے درست عدد درج کریں۔`];
    case "invalid_unit":
      return ["Choose a valid measurement unit.", "درست پیمائشی اکائی منتخب کریں۔"];
    case "incompatible_units":
      return ["These units cannot be converted for this product.", "اس چیز کے لیے یہ اکائیاں تبدیل نہیں ہو سکتیں۔"];
    case "text_too_long":
      return [`Enter a shorter ${label}.`, `${urdu} مختصر لکھیں۔`];
    default:
      return [`Check the ${label} and try again.`, `${urdu} چیک کر کے دوبارہ کوشش کریں۔`];
  }
}

export function inventoryFailure(failure, action) {
  const { response } = failure;
  const { status, data } = response ?? {};
  const code = data?.error?.code;
  const retry = (text, urdu) => ({ text, urdu, retryable: true });

  if (!response) {
    return failure.code === "ECONNABORTED" || failure.code === "ETIMEDOUT"
      ? retry("The local store system took too long to respond. Please try again.",
        "مقامی اسٹور سسٹم نے وقت پر جواب نہیں دیا۔ دوبارہ کوشش کریں۔")
      : retry("Cannot connect to the store system. Please check whether the backend is running.",
        "اسٹور سسٹم سے رابطہ نہیں ہو سکا۔ چیک کریں کہ مقامی سرور چل رہا ہے۔");
  }
  if (code === "database_unavailable") {
    return retry("The local store database could not complete the operation. Please try again.",
      "مقامی ڈیٹا بیس کام مکمل نہیں کر سکا۔ دوبارہ کوشش کریں۔");
  }
  if (status === 404 || code === "branch_unavailable") {
    return {
      text: "This product or branch is unavailable. Reload inventory and try again.",
      urdu: "یہ چیز یا برانچ دستیاب نہیں۔ اسٹاک کا صفحہ دوبارہ کھولیں۔"
    };
  }
  if (status === 409 || status === 403) {
    return {
      text: "This change could not be accepted. Check the current product or branch and try again.",
      urdu: "یہ تبدیلی قبول نہیں ہوئی۔ موجودہ چیز یا برانچ چیک کریں۔"
    };
  }
  return action === "load"
    ? retry("Unable to load inventory. Please try again.", "اسٹاک لوڈ نہیں ہو سکا۔ دوبارہ کوشش کریں۔")
    : retry("Unable to save. Please try again.", "محفوظ نہیں ہو سکا۔ دوبارہ کوشش کریں۔");
}

export function inventorySaveFailure(failure, visibleFields) {
  const data = failure.response?.data;
  const fields = {};
  const structured = data?.error?.fields;
  const issues = Array.isArray(structured) && structured.length
    ? structured
    : Array.isArray(data?.detail)
      ? data.detail.map(issue => ({ field: issue.loc?.at(-1), code: legacyCodes[issue.type] ?? "invalid_value" }))
      : [];
  const duplicate = failure.response?.status === 409
    && (data?.error?.code === "duplicate_barcode" || data?.detail === "Barcode already exists");
  if (duplicate && visibleFields.has("barcode")) fields.barcode = "duplicate_barcode";
  for (const { field, code } of issues) {
    if (visibleFields.has(field) && !Object.hasOwn(fields, field)) fields[field] = code;
  }
  const notice = Object.keys(fields).length
    ? issues.some(issue => !visibleFields.has(issue.field))
      ? { text: "Check the highlighted fields and try again.", urdu: "نمایاں خانوں کو چیک کر کے دوبارہ کوشش کریں۔" }
      : null
    : inventoryFailure(failure, "save");
  return { fields, notice };
}
