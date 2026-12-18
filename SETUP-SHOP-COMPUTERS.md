# Setting up the main computer and the shop computers

One computer, at the main shop, is the **main computer**. It holds the company's data and is the
admin. Every other shop gets a **shop computer** that keeps its own full copy of the data, so the
shop keeps working when the internet is down. When the connection is up, each shop computer swaps
changes with the main computer every few seconds, by itself.

Every computer runs the same program (`OptiFlow.exe`). Which kind it is gets chosen on its first start.

---

## What you need

- A Windows computer for each shop (Windows 10 or 11), with internet.
- A free **Tailscale** account (https://tailscale.com). Tailscale links the computers privately over
  the internet, so the shops can reach the main computer without opening anything on the router.
- The program: `OptiFlow-Windows-<version>.zip` from the project's GitHub Releases.
- For the main computer: a UPS (battery backup) is strongly advised.

---

## 1. The main computer (do this first)

1. **Tailscale:** install Tailscale and sign in with the company's Tailscale account.
2. **Unzip:** unzip the program into a folder that stays put, for example `C:\SilvanEyeWorld`.
   Never delete the `data` folder inside it: that is the company's data.
3. **Existing data (optional):** to keep data you already have, copy the old `data` folder into
   `C:\SilvanEyeWorld` before the first start.
4. **First start:** double-click `start.bat`. The browser opens.
   - On a new install it asks what this computer is: press **This is the main computer**.
   - If Windows asks whether to let OptiFlow.exe use the network, press **Allow**.
5. **Sign in** as `admin`.
6. **Passwords:** under Admin → User Accounts, set new passwords for every account you keep. The
   starting passwords are in the program's code, so anyone who has seen the code knows them.
7. **Start with Windows:** right-click `register-startup.bat` and choose **Run as administrator**.
   The program then starts by itself whenever the computer is switched on, and keeps running
   (also on a UPS's battery). Keep `register-startup.ps1` next to it: the `.bat` uses it.
8. **Stay on:** in Windows Settings → Power, set **Sleep: Never**, so the shops can always reach it.
9. **Address:** open **Sync** (in the menu under Others). Under "This computer's address", note the
   address that says **Over Tailscale**, for example `http://100.92.147.89:8001`. The shops need it.

## 2. Each shop computer

On the **main computer**:

1. Open **Sync** and press **Connect its computer** next to the shop.
2. An 8-letter **pairing code** appears. It works once, for one day.

On the **shop's computer**:

1. **Tailscale:** install Tailscale and sign in with the **same** Tailscale account as the main computer.
2. **Unzip** the program into `C:\SilvanEyeWorld`. Start with an empty folder: do not copy any data.
3. **First start:** double-click `start.bat` and choose **Shop computer**.
4. **Pair:** type the main computer's address and the pairing code, then press
   **Pair and download the data**. Downloading takes a minute or two.
5. **Sign in:** the program restarts by itself as that shop's computer and shows the sign-in page.
   Everyone signs in with the same user names and passwords as on the main computer.
6. **Start with Windows:** right-click `register-startup.bat` → **Run as administrator**.

Repeat for every shop. To replace a shop's computer later, press **Connect a new computer** for
that shop and pair the new one the same way.

---

## Day-to-day use

**The light at the top** of a shop computer shows:

| Light | Meaning |
|---|---|
| **Online** (green) | Connected. Changes go to the main computer within seconds. |
| **Offline** (amber) | The internet or the main computer is down. Work carries on; changes wait on this computer and go up by themselves when the connection is back. The light shows how many are waiting. |

**While offline, the shop can still:**
- sell at the till, and take payments;
- make sales orders, eye tests and prescriptions;
- receive parcels;
- ask head office for stock.

**While offline, these are greyed out** (they are only safe with the main computer reachable):
- **Spending loyalty points**: points are shared by all shops, so they could be spent twice.
- **Sending stock to another shop**: head office may have moved that stock already.
- **Cancelling a request to head office**: head office may be buying it at that moment.

**Only on the main computer**, online or not: products and prices, users and passwords, suppliers,
shops, settings and all head office work. On a shop computer these pages are for looking only, with
a link to open them on the main computer.

**Bills, orders and visits for a shop** are made on that shop's own computer, so each shop keeps
one unbroken series of bill numbers. Documents made on a shop computer carry its number (for example
`REQ-S2-000014` from shop 2), so two computers never give out the same number.

**When two shops change the same customer** while offline, both changes are kept if they changed
different details. If they changed the same detail, the later change wins on every computer.
Loyalty points earned at different shops are added up.

---

## Backups

- **Daily copy:** every computer copies its data every day into `data\backups` and keeps the last 14 days.
- **Second copy:** the main computer can also copy to a USB drive or to a Google Drive / OneDrive
  folder. Add this to `config.yaml` (with that folder's path), then restart the program:

  ```yaml
  backup:
    extra_folder: "D:\\SilvanBackups"
  ```

- **Check and back up by hand:** the Sync page shows when the last copy was made and has
  **Back up now**.
- **Restoring a copy:** stop the program, delete `data\optiflow_hq.db-wal` and
  `data\optiflow_hq.db-shm` if they are there, copy the backup file over `data\optiflow_hq.db`
  (main computer), and start it again. The shop computers then pick up from it. A shop computer never needs restoring: pair it again and it
  downloads everything.

## Updating the program

Update **every computer on the same day, the main computer first**:

1. Stop the program.
2. Replace `OptiFlow.exe` with the new one, and `register-startup.bat` and `register-startup.ps1`
   with the ones from the new zip.
3. Start it again.

Nothing in `data` is touched. A shop computer that is still on the old version keeps working, but
update it the same day.

Computers set up with v2.21.0 or earlier: right-click the new `register-startup.bat` once and choose
**Run as administrator**. The old start-up task stopped the program after 3 days, and when the
computer ran on battery.

## If something goes wrong

- **A shop stays Offline:**
  - Check that the main computer is on and that Tailscale shows "Connected" on both computers.
  - On the main computer, open Sync: each shop shows when it was last heard from.
- **Windows firewall:** if the shops still can't connect, open Windows Defender Firewall → Allow an
  app on the main computer and tick OptiFlow.exe for both Private and Public networks.
- **"The main computer does not recognise this shop computer":** the shop was paired again from
  another computer. Pair this one again with a new code.
- **Problems listed on the Sync page:** "Changes that could not be applied" lists any change that
  failed, for example the same thing changed on two computers at once. The rest of the data is not
  affected.
