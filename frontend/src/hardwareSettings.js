export const DEFAULT_HARDWARE_SETTINGS = Object.freeze({
  scannerTerminator: "enter",
  receiptPaperWidth: "80",
  preferredPrinter: "",
});

const isValidSettings = value => value && typeof value === "object"
  && ["enter", "tab"].includes(value.scannerTerminator)
  && ["58", "80", "a4"].includes(value.receiptPaperWidth)
  && typeof value.preferredPrinter === "string";

export function hardwareSettingsKey(branchId) {
  return `cheema-hardware-settings:${branchId}`;
}

export function loadHardwareSettings(branchId) {
  const raw = localStorage.getItem(hardwareSettingsKey(branchId));
  if (raw === null) return { ...DEFAULT_HARDWARE_SETTINGS };
  const value = JSON.parse(raw);
  if (!isValidSettings(value)) throw new Error("Saved hardware settings have an unsupported format.");
  return { ...DEFAULT_HARDWARE_SETTINGS, ...value };
}

export function saveHardwareSettings(branchId, settings) {
  if (!isValidSettings(settings)) throw new Error("Hardware settings are invalid.");
  localStorage.setItem(hardwareSettingsKey(branchId), JSON.stringify(settings));
}

export function validateScaleReading(value, unit, stable) {
  if (!stable) return { valid: false, message: "Wait for a stable scale reading." };
  if (!["kg", "gram"].includes(unit)) return { valid: false, message: "Use kg or gram units." };
  const text = String(value).trim();
  const match = /^(?:0|[1-9]\d*)(?:\.(\d+))?$/.exec(text);
  if (!match || Number(text) <= 0) return { valid: false, message: "Enter a positive weight." };
  const maxDecimals = unit === "kg" ? 3 : 0;
  if ((match[1] || "").length > maxDecimals) {
    return { valid: false, message: `Use at most ${maxDecimals} decimal places for ${unit}.` };
  }
  return { valid: true, value: text, unit };
}
