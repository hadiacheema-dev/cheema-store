export const business = Object.freeze({
  name: "Cheema Atta Chakki & Store",
  nameUrdu: "چیمہ آٹا چکی اینڈ سٹور",
  trainingLabel: "Sample records — not live"
});

export const environmentLabel = value => value === "demo" ? business.trainingLabel : value === "original" ? "Original" : value;
export const sampleLogin = value => /^demo(?:[._-]|$)/i.test(value);

const aliases = new Map(Object.entries({"Demo Owner":"Dildar Cheema","Dildar Ahmed":"Dildar Cheema","Demo Branch Manager":"Muhammad Usman",
  "Demo Cashier":"Muhammad Usman","Ali Raza":"Muhammad Usman","Demo Chakki Worker":"Muhammad Bilal","Demo Cash Register":"Main Cash Register",
  "Demo JazzCash":"JazzCash Collections","Demo EasyPaisa":"EasyPaisa Collections","Demo Bank Account":"Business Bank Account",
  "DEMO_ACCOUNT_SETUP":"ACCOUNT_SETUP"}));
const displayFields = new Set(["name","name_urdu","full_name","branch","branches","branch_name","account","account_name",
  "cashier","cashier_name","employee","employee_name","product","product_name","supplier","supplier_name","customer","customer_name",
  "nameUrdu","label","title","metric","description","message","detail","notes","reason"]);
const trainingProducts = new Map([
  ["Loose Tea Variety 1",["Loose Black Tea","کھلی کالی چائے"]],
  ["Loose Tea Variety 2",["Strong Loose Black Tea","تیز کھلی کالی چائے"]],
  ["methi",["Methi","میتھی"]],
]);

export function displayLabel(value, training = true) {
  const alias = training && aliases.get(value);
  if (alias) return alias;
  const separator = value.lastIndexOf(" · ");
  if (training && separator >= 0 && aliases.has(value.slice(separator + 3))) return value.slice(0,separator+3) + aliases.get(value.slice(separator+3));
  if (!training) return value;
  return value.replace(/\s*\(demo\)\s*$/i, "").replace(/\b(?:training (?:environment|data)|demo)\b/gi, "sample");
}

export function presentationData(value, key, training = false) {
  if (typeof value === "string" && displayFields.has(key)) {
    if (training && ["name","account","account_name"].includes(key)) {
      if (key !== "name" && /^03\d{9}$/.test(value)) return "JazzCash Counter Wallet";
      value = value.replace(/(?<=· )03\d{9}$/, "JazzCash Counter Wallet");
    }
    if (training && ["name","product","product_name"].includes(key) && trainingProducts.has(value)) return trainingProducts.get(value)[0];
    return displayLabel(value,training);
  }
  if (Array.isArray(value)) return value.map(item => presentationData(item, key, training));
  if (value && Object.getPrototypeOf(value) === Object.prototype) {
    const result = Object.fromEntries(Object.entries(value).map(([field,item]) => [field,presentationData(item,field,training)]));
    const product = training && trainingProducts.get(value.name ?? value.product_name);
    if (product && Object.hasOwn(value,"name_urdu")) result.name_urdu = product[1];
    if (training && value.method === "JAZZCASH" && /^03\d{9}$/.test(value.name)) result.name = "JazzCash Counter Wallet";
    return result;
  }
  return value;
}
