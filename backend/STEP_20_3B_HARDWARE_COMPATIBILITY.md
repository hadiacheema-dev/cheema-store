# Step 20.3B — Hardware Compatibility and POS Equipment Integration

## Scope and compatibility boundary

The application supports keyboard-wedge barcode scanners and Windows-installed
printers through the standard browser interface. It does not install drivers,
connect to USB/serial devices directly, query hardware status, or send
device-specific commands. Compatibility with a particular physical device is
not established until that device passes the acceptance checklist below.

Step 20.3A installation, local database identity, offline startup, update and
rollback behavior remain unchanged. No database schema change or data
migration is required for this step.

## Barcode scanners

- **Supported interface:** standard USB keyboard/HID (keyboard-wedge) scanners
  that type the scanned barcode into the focused text field and append Enter
  or Tab.
- Keep barcode values as text. Leading zeroes are preserved; the exact barcode
  is looked up against the catalogue and is not converted to a number.
- An owner can choose Enter or Tab termination under **Hardware Settings**.
  Settings are kept in this browser profile for the active branch. Enter is the
  default. Tab termination prevents normal focus navigation only in the POS
  barcode field; other fields retain normal Tab behavior.
- The POS input clears after each accepted scan and remains available for the
  next scan. Lookups are serialized so fast scans do not race each other.
  Packaged products add one unit per scan; loose goods retain manual quantity
  entry. Existing checkout recovery uses the same operation identifier on a
  retry and prevents duplicate sale creation.
- Unknown and branch-unavailable barcodes show English and Urdu guidance.
  Cashiers can type a barcode and press Enter, use Tab if configured, or select
  **Scan / Add**.

## Receipt printers

- **Supported interface:** any printer installed in Windows and available to
  the browser's system print dialog. Select the target printer and its paper
  size in that dialog. The saved preferred printer name is a reminder only;
  browser security does not permit this application to enumerate or force a
  printer.
- Receipt layouts: 58 mm, 80 mm, and A4. On thermal printers, configure the
  matching paper width and margins in the Windows printer preferences as well
  as the app layout. A4 uses a bounded page-width layout. Text wraps, and
  receipt rows are kept together where the print engine permits.
- Receipts include business and branch, invoice, cashier, Pakistan-local date
  and time, items, quantity, unit rate, line totals, total, payment method,
  payment status, cash received, and change. English and Urdu labels/names are
  rendered using browser fonts.
- Reprinting an existing receipt reads the existing invoice. The test preview
  is explicitly marked and never creates a sale. Printing is separate from
  checkout: a print problem cannot reverse or repeat a completed transaction.
- Browser printing cannot reliably report a disconnected printer or paper-out
  state, nor distinguish a cancelled print dialog from a physical print
  failure. Check the Windows queue and printer display. Retry **Print /
  Reprint Receipt** for the same invoice; do not complete checkout again.

## Cash drawer

Many receipt printers offer a drawer port, but its connector, electrical
requirements, pulse configuration and support are model/driver-dependent.
This application does **not** send a drawer pulse or undocumented printer
command and cannot detect whether a drawer is connected.

If an authorized owner manually opens a drawer with its key, the owner-only
Hardware Settings action records the reason, branch and actor in employee
activity. It records an event only; it does not physically open the drawer.
Automatic opening on sale completion and cashier non-sale opening are not
implemented without documented, device-specific support and an approved
authorization workflow.

## Electronic weighing scales

Manual quantity/weight entry remains the default. No model or communication
protocol is assumed. The settings diagnostics can validate a simulated,
stable positive reading in kg (up to 0.001 kg precision) or whole grams.
This is not a scale connection. Before a future optional adapter is approved,
document the scale model, interface/protocol, stable-reading signal, units,
precision, disconnection behavior and independent acceptance results. Do not
send commands to an unverified scale.

## Configuration and diagnostics

1. Sign in as an owner and open **Hardware Settings**. Cashiers do not see the
   page; the manual drawer audit endpoint independently requires owner
   authorization.
2. Select barcode Enter/Tab termination and receipt layout, optionally enter
   a preferred printer name for reference, and save. These preferences are
   local to the current browser profile and branch; changing workstations
   requires configuring that workstation too.
3. Use **Scanner input test** to check simulated keyboard input. Validate
   simulated scale readings with the stable checkbox. Inspect the 58 mm,
   80 mm or A4 receipt preview and use **Print test preview** to open the
   Windows print dialog.
4. With a physical printer, confirm printer selection, paper width, scaling,
   margins, text wrapping and Urdu glyph support in the Windows dialog and on
   the printed paper. Browser-based status and paper-out detection are not
   available.

## Final verification

The workspace contained the existing hardware implementation but no Git
metadata, so verification used the current source, tests and disposable
fixtures. The reported baseline was 122 backend tests. This pass changed
only the browser regression and this guide.

| Check | Result |
| --- | --- |
| Targeted hardware and POS backend suite | 6 passed. |
| Frontend unit suite | 14 passed, including scan suffixes and simulated scale input. |
| Windows production build | Passed. |
| Owner and cashier access | Owner changed and saved the branch hardware settings. Cashier navigation hid the hardware page, its direct route showed the denial, and its drawer audit endpoint returned HTTP 403. |
| Barcode and quantity | Edge simulated Enter and configured Tab, rapid consecutive scans, leading zeroes, unknown barcode feedback, and manual entry. Two packaged scans produced quantity two. Loose stock used a manually entered 250 grams. |
| Checkout and reprint | Two rapid checkout clicks produced one completed sale. Sales History reopened the same invoice, and reprint left the sale count at one. |
| Print layout and failure | Receipt contained English and Urdu text. Emulated print media measured 58 mm, 80 mm and the 190 mm receipt content width for A4. A simulated print-dialog exception showed an error and left the invoice available for reprint. |
| Offline | The Windows-mode frontend served through loopback with synchronization disabled and nonlocal hostname resolution blocked in Edge. Local sign-in, scan, checkout and reprint passed. |

The repeatable checks are in `frontend/tests/hardware.browser.mjs`.
The interrupted interaction could not be reproduced as an application
defect. The previous listener on port 8793 used the marked temporary
`fixture.db` and contained one completed sale after the earlier stock
adjustment. The fresh production-mode fixture on port 8794 passed checkout
with sufficient seeded inventory. A direct fixture stock edit was rejected
by the stock-movement guard, and the successful run kept that guard enabled.
Both identified disposable servers were stopped and both fixture directories
were removed.

Working databases matched their existing and pre-test SHA-256 baselines.

| File | SHA-256 |
| --- | --- |
| `store.db` | `775e98b89f5cc200e3e3446f8beb8a91d67c59e6001d3c1c695b036107fab3eb` |
| `store_demo.db` | `878d6e42f5ad29f36900bb326f4a69902bb2aac5f2772c91e2a732fefeaba71a` |

Browser checks used simulated keyboard input and print media. This leaves
physical paper width, Urdu glyph output, paper-out and driver behavior,
cash drawer actuation, and scale communication unverified. No drivers
were installed.

## Physical equipment acceptance checklist

Record workstation, Windows/browser version, equipment make/model, interface,
date, tester and result for each item. Test only owner-approved equipment and
documented vendor settings; do not install unverified drivers.

- [ ] Scanner enumerates as a standard USB keyboard/HID without additional
      software; ordinary keyboard entry still works.
- [ ] Scan a barcode with leading zeroes; confirm the exact existing product
      is selected without losing any zeroes.
- [ ] Confirm Enter termination and configured Tab termination separately.
- [ ] Scan several different barcodes rapidly; verify no missed/reordered
      products, and verify repeated packaged scans add the expected units.
- [ ] Verify unknown and wrong-branch barcodes show English and Urdu guidance;
      verify manual barcode entry.
- [ ] Verify loose weight entry remains manual and packaged quantity behavior
      is correct.
- [ ] Complete one sale; verify invoice, inventory, payment and change. Repeat
      a rapid checkout click and confirm only one sale exists.
- [ ] Print and reprint the same invoice on 58 mm and 80 mm paper, if present;
      check edges, wrapping, Urdu glyphs, legibility, and that no extra blank
      paper is fed.
- [ ] Print an A4 layout, if present; check all invoice fields and page breaks.
- [ ] Disconnect/disable the printer or simulate paper-out using the device's
      documented method. Confirm the application reports no false success,
      and verify retrying print does not create/reverse a sale.
- [ ] Verify a drawer key/manual opening is recorded by an owner with a reason;
      confirm a cashier is denied and no software drawer command is sent.
- [ ] Keep any scale disconnected unless its protocol is documented and a
      separate supported adapter has been approved. Manual entry remains
      available.
- [ ] Disable internet access and verify local login, barcode lookup, checkout,
      inventory update, receipt generation/reprint and local transaction
      history remain available.
