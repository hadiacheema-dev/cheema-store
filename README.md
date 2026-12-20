# Cheema Atta Chakki & Store

A shop management system for a family flour mill and grocery store: sales, stock, customer credit (Udhaar), expenses, salaries and reports for three branches, in English and Urdu.

I built this as a practice project, starting from a real problem: my father found the first version too complicated. This version has fewer buttons, bigger text and one clear job per screen. It runs on made-up sample data and is not used in a live shop.

**[Try the live demo](https://hadiacheema.pythonanywhere.com)**: press **Try as owner** or **Try as staff**. No password needed, and the sample records reset every day.

![Owner home screen](docs/screenshots/home.png)

## What it does

- **Quick sales.** Tap or scan items, choose how the customer paid, and print a receipt.
- **Small goods in grams.** Spices, dry fruits and tea are priced per 100 g, with pack prices from 25 g to 1 kg. Flour and rice stay in kilos.
- **Separate owner and staff accounts.** Staff can sell and look up items. Cost, profit, salaries and reports are blocked on the server, not just hidden on the screen.
- **Voice help.** Say "100 gram haldi", "do kilo chini" or "price of sugar". It can add an item to the bill, check a price or stock, open a page, or send a message to the owner. It cannot change prices or finish a sale.
- **Money that adds up.** Sales, purchases, expenses, salaries and credit are posted to a double-entry ledger, in whole paisa.
- **English and Urdu.** The layout turns right-to-left in Urdu, and works on phones.

| New sale | Voice help |
|---|---|
| ![New sale](docs/screenshots/new-sale.png) | ![Voice help](docs/screenshots/voice-help.png) |
| **Prices in grams** | **Reports** |
| ![Prices in grams](docs/screenshots/item-in-grams.png) | ![Reports](docs/screenshots/reports.png) |

<p>
  <img src="docs/screenshots/phone-sale.png" width="260" alt="Selling on a phone">
  <img src="docs/screenshots/phone-urdu.png" width="260" alt="Owner home screen in Urdu on a phone">
</p>

## Built with

- **Screens:** React, Vite, Recharts
- **Server:** Python, FastAPI, SQLAlchemy
- **Data:** SQLite
- **Voice:** the browser's speech recognition, plus a small rule-based parser ([voiceModel.js](frontend/src/voice/voiceModel.js)). There is no AI model behind it.

## Run it on your computer

You need Python 3.12 and a recent Node.js. I have only tested this on Windows.

```powershell
python -m venv backend/venv
backend/venv/Scripts/python -m pip install -r backend/requirements.txt -r backend/requirements-windows.txt
cd frontend
npm ci
cd ..
backend/venv/Scripts/python demo/start.py
```

The first start builds 30 days of sample trading, which takes a few minutes. It then shows the address to open and a random password for `demo.owner` and `demo.cashier`.

Voice help needs Chrome or Edge with the microphone allowed. The browser may send speech to its own online service to turn it into text. You can type the same requests instead.


### Online demo

`Dockerfile` and `render.yaml` put the sample store on the web as one site. Visitors press **Try as owner** or **Try as staff**, with no password. The sample records start again every day and whenever the site wakes up, and their dates move so the shop always looks open today. Passwords, staff accounts, backups and file uploads are switched off there.

On PythonAnywhere, which has no Docker, `demo/wsgi_app.py` runs the same site and `demo/screens` holds the built screens. After changing the screens, build them and copy `frontend/dist` over `demo/screens`.

To try it on your own computer, build the screens once with `npm run build -- --mode windows` inside `frontend`, then run `backend/venv/Scripts/python demo/online.py` and open http://127.0.0.1:10000.

## Tests

```powershell
cd frontend
npm test
cd ../backend
venv/Scripts/python -m unittest discover -p "test_*.py"
```

## Where things are

| Folder | Contents |
|---|---|
| `frontend/src/pages` | The screens |
| `frontend/src/voice` | Voice help |
| `backend` | Server, accounting rules and tests |
| `demo` | Builds and starts the sample store |
| `windows`, `deployment` | Windows installer and server setup files |

## Limits

- It has not been tested with a real receipt printer or barcode scanner.
- Voice recognition quality depends on the browser, the microphone and shop noise.
- The accounting has not been reviewed by an accountant.

## How I made it

I built this with the help of an AI coding assistant (Claude Code). I set the requirements and tried the screens, and the feedback behind the simpler design came from my family.
