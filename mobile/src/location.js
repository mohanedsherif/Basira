// expo-location, when it is installed; null otherwise. The SOS works either way: without the module
// the alert is sent with location_status "unavailable" (src/sos.js).
//
// Install it with:  npx expo install expo-location
// (kept out of package.json until that change is approved). Metro treats a require inside
// try/catch as optional, so the app still bundles without the package.
let Location = null;
try {
  // eslint-disable-next-line global-require
  Location = require('expo-location');
} catch {
  Location = null;
}

export default Location;
