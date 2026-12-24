# The customer app

Customers sign up, see what a shop has in stock, order frames and lenses, and book eye tests from
their own phone. Everything they do is in the ERP at once, under **Customer App**.

It is part of this repository. The app's pages are in `optiflow/static/customer`, the main computer
serves them at `/app/`, and an update of the ERP updates the app too.

| Phone | What the customer uses |
|---|---|
| iPhone | The web app: open the address in Safari, then Share, **Add to Home Screen** |
| Android | The same address in Chrome, or the Android app in `mobile/android` |

---

## 1. Get the ERP ready

On the **main computer**:

1. **Prices and stock:** the app shows only items with a price. Items a shop has run out of are
   left out of its list.
2. **Shops:** open **Customer App**, Settings. Untick every shop customers must not pick, such as a
   warehouse. Fill in each shop's address and phone under Shops: customers see them.
3. **Lenses:** a lens price in the ERP is for one lens. The app shows the price of a pair.
4. **Photos:** open a product, then **Photos for the customer app**. Without a photo the app draws
   the frame from its size (for example `51-18-140`).
5. **Hide an item:** untick **Show in the customer app** on the product.

## 2. Try it in the shop

Open **Customer App** on the main computer and scan the code with a phone on the same Wi-Fi. Sign up
as a customer, place an order, and look for it under **Customer App** in the ERP.

## 3. Give it an address on the internet

Customers are not on your Tailscale network, so the app needs a public address. Tailscale **Funnel**
gives one for free. It is a beta feature with a speed limit that Tailscale does not state.

On the main computer, in Command Prompt:

```bash
tailscale funnel --bg --https=8443 --set-path=/app http://127.0.0.1:8001/app
```

The first time, it prints a link to switch Funnel on for your account. Open it, allow it, and run the
command again. It keeps running after a restart.

`tailscale funnel status` shows the address, for example
`https://main-pc.tail1234.ts.net:8443/app`. A new address can take 10 minutes to work.

**Use port 8443 and keep `/app` in both places.** The staff's own address uses port 443. Putting
Funnel on 443, or leaving `/app` out, would offer the whole ERP to the internet.

Then check, on a phone with **Wi-Fi and Tailscale off**:

- `https://…:8443/app/` opens the app.
- `https://…:8443/login` does **not** open the ERP. If it does, run the command below at once.

To take the app off the internet:

```bash
tailscale funnel --https=8443 --set-path=/app off
```

Last, put the address, ending in `/app/`, in **Customer App**, Settings. The code on that page now
opens it: print it for the counter.

**With another service** (your own domain, a tunnel): send only `/app` to the main computer, and name
the address in `config.yaml`, so the ERP refuses everything else that arrives by it. Do not do this
for the Tailscale address, because the staff use the same name.

```yaml
customer_app:
  public_host: app.example.com
```

The main computer must be on and online for the app to work.

## 4. Daily work

- **A new order** shows as a notice on the shop's dashboard. The goods are held for the customer.
  Open it, check the power, press **Confirm order**. If the customer sent a photo of the prescription
  or wants a test first, press **Edit** and fill in the power before confirming.
- **Payment** is at the shop, when the customer collects.
- **A customer can cancel** until the shop has confirmed.
- **Someone who was a customer before** sees their old prescriptions and orders only after typing a
  code from you: open the customer, **Customer app**, make a code. Check who they are first.
- **A forgotten password** is reset with the same kind of code.

## 5. The Android app

Needs the Android SDK and Java 17 or later. In `mobile/android`:

```bash
./gradlew assembleRelease -PappUrl=https://main-pc.tail1234.ts.net:8443/app/
```

The address is built into the app. If it changes, build and give out the app again, so settle the
address first.

**The signing key.** Android only installs signed apps, and every later version needs the same key.
Make it once, and keep a copy of the file and its password somewhere safe:

```bash
keytool -genkeypair -v -keystore silvan.jks -alias silvan -keyalg RSA -keysize 2048 -validity 10000
```

Then create `mobile/android/keystore.properties` (git ignores both files):

```
storeFile=silvan.jks
storePassword=…
keyAlias=silvan
keyPassword=…
```

The app is then `app/build/outputs/apk/release/app-release.apk`. For the **Play Store**, run
`bundleRelease` in place of `assembleRelease` and upload the `.aab` file. You need a Google Play
developer account and a privacy policy page. For each new version, raise `versionCode` in
`app/build.gradle`.

To try it in the Android emulator against an ERP on the same computer: `./gradlew installDebug`.

## Not in the app yet

Trying frames on in 3D, paying online, home delivery, messages to the phone when an order is ready.
