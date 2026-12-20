import { barcodeKeyAction } from "./barcodeKeys.js";

export default function BarcodeInput({ onScan, acceptTab = false, readOnly, ...input }) {
  const onKeyDown = event => {
    const barcode = event.currentTarget.value;
    const action = barcodeKeyAction(event.nativeEvent, barcode, {
      acceptTab: acceptTab && Boolean(onScan), readOnly
    });
    if (!action) return;
    // Enter in an editor's barcode field must never submit the product form.
    event.preventDefault();
    if (action === "scan") onScan?.(barcode.trim());
  };

  return (
    <input {...input} type="text" readOnly={readOnly} autoComplete="off"
      autoCapitalize="none" spellCheck={false} onKeyDown={onKeyDown} />
  );
}
