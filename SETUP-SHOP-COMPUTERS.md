# Setting up the main computer and the shop computers

One computer, at the main shop, is the **main computer**. It holds the company's data and is the
admin. Every other shop gets a **shop computer** that keeps its own full copy of the data, so the
shop keeps working when the internet is down. When the connection is up, each shop computer swaps
changes with the main computer every few seconds, by itself.

Every computer uses the same setup file. Which kind of computer it is gets chosen the first time the app opens.

---

## What you need

- A Windows computer for each shop (Windows 11, or Windows 10 version 1903 or later), with internet.
- A free **Tailscale** account (https://tailscale.com). Tailscale links the computers privately over
  the internet, so the shops can reach the main computer without opening anything on the router.
- The setup file: `SilvanEyeWorld-Setup-<version>.exe` from the project's GitHub Releases.
- For the main computer: a UPS (battery backup) is strongly advised.

---

## 1. The main computer (do this first)

1. **Tailscale:** install Tailscale and sign in with the company's Tailscale account.
2. **Install:** double-click the setup file and follow it.
   - If Windows says "Windows protected your PC", press **More info**, then **Run anyway**. It says
     this because the file is not signed with a paid certificate.
   - If this computer ran the earlier version (the folder with `start.bat`), setup finds that folder
     and brings its data along. Check that the folder it shows is the right one. The earlier folder
     is kept as it is.
3. **Open** Silvan Eye World from the desktop.
4. On a new install it asks what this computer is: press **This is the main computer**.
5. **Sign in** as `admin`.
6. **Passwords:** under Admin → User Accounts, set new passwords for every account you keep. The
   starting passwords are in the program's code, so anyone who has seen the code knows them.
7. **Nothing to start by hand:** the program runs in the background from the moment Windows starts,
   also when nobody is signed in and when the app window is closed. The shops depend on that.
8. **Stay on:** in Windows Settings → Power, set **Sleep: Never**, so the shops can always reach it.
9. **Address:** open **Sync** (in the menu under Others). Under "This computer's address", note the
   address that says **Over Tailscale**, for example `http://100.92.147.89:8001`. The shops need it.

## 2. Each shop computer

On the **main computer**:

1. Open **Sync** and press **Connect its computer** next to the shop.
2. An 8-letter **pairing code** appears. It works once, for one day.

On the **shop's computer**:

1. **Tailscale:** install Tailscale and sign in with the **same** Tailscale account as the main computer.
2. **Install:** double-click the same setup file. For a new shop computer choose
   **No, this computer starts new**.
3. **Open** Silvan Eye World from the desktop and choose **Shop computer**.
4. **Pair:** type the main computer's address and the pairing code, then press
   **Pair and download the data**. Downloading takes a minute or two.
5. **Sign in:** the program restarts by itself as that shop's computer and shows the sign-in page.
   Everyone signs in with the same user names and passwords as on the main computer.

Repeat for every shop. To replace a shop's computer later, press **Connect a new computer** for
that shop and pair the new one the same way.

---

## Day-to-day use

**The app window**

- **Tabs:** press **+** (or Ctrl+T) for a new tab. Right-click any link or menu item and choose
  **Open in new tab** to keep the page you are on. Close a tab with its **x** or Ctrl+W.
- **New window** (top right, or Ctrl+N) opens a window that starts signed out, with its own sign-in.
  Two people can work side by side on one computer, each under their own name. Closing that window
  signs it out.
- Tabs of the same window share one sign-in.
- Closing the window does not stop the program; shops and phones stay connected.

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

## The label printer (frame tags)

Print tags from the Silvan Eye World app, on the computer the label printer is connected to. The app
tells the printer the size of the stickers by itself, so nothing has to be set in Windows.

**Once on each computer with a label printer:**

1. Load the roll, close the cover and press the printer's **feed** button once, so the printer finds
   the start of a sticker.
2. In the app open **Print Barcode Labels**. Under **Label printer**, choose the printer. It should
   say **Ready for 85 × 11.8 mm stickers**.
3. Press **Print a test sticker**. The frame on it belongs 1 mm inside the edges of the sticker.
4. If the frame sits off, open **Print sits off the sticker? Move it**, press the arrows and print
   another test sticker. The app remembers this for the printer.

**After changing the roll**, press **feed** once and print a test sticker before a long job.

| What you see | What to do |
|---|---|
| Tags print across two stickers | Press **feed** once, then print a test sticker. |
| The app says the printer does not take 85 × 11.8 mm | Another printer is chosen. If it is the right one, press **Printer settings** and set its paper (stock) to 85 × 11.8 mm. |
| Print is faint, or parts of letters are missing | This is the printer, not the app. Switch it off, put the ribbon back in without creases, wipe the print head with a little alcohol and close the cover until it clicks on both sides. If it is still faint, raise the darkness a little in **Printer settings**. |
| "Sent, but nothing comes out yet" | The line after it says why, for example that the printer is off or out of stickers. |

**A roll with other stickers:** set its sizes under **Barcode & Label Settings**. **Use the standard
sizes** goes back to the usual roll.

**From a web browser** (Chrome or Edge), set the printer's paper in Windows once, on the computer with
the label printer. A browser prints on whatever paper the printer is set to and cannot change it.

1. Open **Printers & scanners**, choose the label printer, then **Printing preferences**.
2. On the **Stock** tab press **New**: name **Frame tag**, width **85 mm**, height **11.8 mm** (in inches
   3.35 × 0.46). Press OK.
3. On the **Page Setup** tab choose **Frame tag** and press OK.
4. Press **feed** once, open **Print Barcode Labels** and press **Print a test sticker**.

If the print window shows instructions instead of tags, open **More settings** there and choose
**Frame tag** under **Paper size**.

---

## Backups

- **Daily copy:** every computer copies its data every day into
  `C:\ProgramData\SilvanEyeWorld\data\backups` and keeps the last 14 days.
- **Second copy:** the main computer can also copy to a USB drive or to a Google Drive / OneDrive
  folder. Add this to `C:\ProgramData\SilvanEyeWorld\config.yaml` (with that folder's path), then restart the
  computer:

  ```yaml
  backup:
    extra_folder: "D:\\SilvanBackups"
  ```

- **Check and back up by hand:** the Sync page shows when the last copy was made and has
  **Back up now**.
- **Where the data is:** `C:\ProgramData\SilvanEyeWorld`. Only a Windows administrator can open it.
  Never delete it.
- **Restoring a copy:**
  1. In the Start menu type `cmd`, right-click **Command Prompt**, choose **Run as administrator**, and
     type `schtasks /end /tn SilvanEyeWorld`.
  2. In `C:\ProgramData\SilvanEyeWorld\data`, delete `optiflow_hq.db-wal` and `optiflow_hq.db-shm` if
     they are there, and copy the backup file over `optiflow_hq.db` (main computer).
  3. Type `schtasks /run /tn SilvanEyeWorld`.

  The shop computers then pick up from it. A shop computer never needs restoring: pair it again and
  it downloads everything.

## Updating the program

Update **every computer on the same day, the main computer first**:

1. When the internet is on, the app looks for a new version by itself and says **New version available**.
2. Finish the sale on the screen, press **Update**, and press **Yes** when Windows asks for permission.
   A Windows account that is not an administrator needs an administrator's password here.
3. The app closes, backs the data up, installs the new version and opens again.

**Later** asks again the next day, or the next time the app opens.

A shop computer is only offered a version that the main computer already runs. If a shop does not get
the message, update the main computer first and check that it is switched on.

You can also run a newer setup file by hand; it does the same. The data stays. A shop computer that is still on the old version keeps working, but
update it the same day.

## If something goes wrong

- **The window says it is not answering:** press **Start it** and agree when Windows asks, or restart the
  computer. The log is in `C:\ProgramData\SilvanEyeWorld\logs`.
- **Setup could not bring the data along:** it says why, and the earlier version still works as before.
  Fix the cause and run setup again.
- **A shop stays Offline:**
  - Check that the main computer is on and that Tailscale shows "Connected" on both computers.
  - On the main computer, open Sync: each shop shows when it was last heard from.
- **Windows firewall:** if the shops still can't connect, run the setup file again on the main
  computer: it lets the shops through the Windows firewall.
- **"The main computer does not recognise this shop computer":** the shop was paired again from
  another computer. Pair this one again with a new code.
- **Problems listed on the Sync page:** "Changes that could not be applied" lists any change that
  failed, for example the same thing changed on two computers at once. The rest of the data is not
  affected.

## Legacy standalone OptiFlow.exe installations only

Place windows/register-startup.bat and windows/register-startup.ps1 beside OptiFlow.exe and run the batch file as administrator to register the Windows startup task. Skip this for the desktop app installer.
