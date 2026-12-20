/** Classify keystrokes only within a focused barcode input. */
export function barcodeKeyAction(event, value, { acceptTab = false, readOnly = false } = {}) {
  if (event.isComposing || event.keyCode === 229) return null;
  const plain = !event.ctrlKey && !event.altKey && !event.metaKey && !event.shiftKey;
  const ready = plain && !event.repeat && !readOnly && Boolean(value.trim());
  if (event.key === "Enter") return ready ? "scan" : "consume";
  if (event.key === "Tab" && acceptTab && ready) return "scan";
  return null;
}
