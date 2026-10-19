# Basira mobile app

A phone app with an **SOS** button for the wearer, and for managing the people Basira recognises. It is built from Omi's
**omiGlass** app (Expo / React Native). The theme, round button and the Omi
Glass Web Bluetooth photo code are ported from
[omiGlass/sources](https://github.com/BasedHardware/omi/tree/29b3c322998ccc9e9b65114003a87f3509353348/omiGlass/sources) (MIT).

| Tab | What it does |
|---|---|
| **SOS** | One tap on **SOS / طلب مساعدة** asks Basira to send a photo, the time and a map link to the phone's location to the caregiver on Telegram (location needs the phone's location permission, asked when the SOS tab first opens). The tab shows whether the request is on its way, accepted by Basira, sending, accepted by Telegram, failed or uncertain, the cooldown time left, and a link to the SOS history. The Telegram token stays on the Pi. See [docs/sos.md](../docs/sos.md). |
| **Faces** | Add a person: type a name, then take a photo, choose one from the gallery, or use what the glasses see right now. The tab also lists saved people with their photo, and lets you add more photos or delete someone. |
| **Settings** | The Basira address and pairing code, with a connection test, and the SOS language (English / العربية). |
| **Glasses** | Web version only, in Chrome. Connects straight to Omi Glass over Bluetooth, like the omiGlass app. Tap a photo from the glasses to save that face to Basira. |

The phone talks to Basira over WiFi through `src/basira/api/mobile.py`. The
faces themselves stay on the Pi or laptop.

## Run it on your phone (Expo Go, no build needed)

1. **Start Basira** on the Pi or laptop. Either run the full app, or run only
   the faces API:

   ```powershell
   $env:PYTHONPATH="src"
   python -m basira.api.mobile --serve
   ```

   It prints the address and the pairing code, for example
   `http://192.168.1.147:8080  pairing code S9Y5UQY4`.

2. **Start the app** from this folder:

   ```powershell
   cd mobile
   npm install
   npx expo start
   ```

3. **Open it on the phone.** Install **Expo Go** from the Play Store or App
   Store, then scan the QR code shown in the terminal. The phone must be on the
   same WiFi.

4. **Connect.** Go to **Settings**, enter the address and pairing code, and tap
   **Save and test**.

If the phone can't connect to a Windows laptop, allow Python through Windows
Firewall. You can also run this once in an admin PowerShell:

```powershell
New-NetFirewallRule -DisplayName "Basira mobile API" -Direction Inbound -Protocol TCP -LocalPort 8080 -Action Allow
```

## Web version (and direct Omi Glass)

```powershell
npx expo start --web
```

Open the page in Chrome. The **Glasses** tab appears when the browser supports
Web Bluetooth.

## Develop

```powershell
npm run typecheck
npx expo lint
npm test          # SOS logic, with Node's built-in test runner (no device or Pi needed)
```

This app uses Expo SDK 57 with Expo Router; the screens are in `src/app/`. A
standalone APK can be built with `npx eas-cli@latest build -p android --profile preview`.
