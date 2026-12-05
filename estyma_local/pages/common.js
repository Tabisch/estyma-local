// Shared by every page with the navigation bar; web.py puts it in front of
// the page's own script (see layout.py).

// Navigation bar labels (the bar itself is built in layout.py).
const NAV_I18N = {
  en: { "nav.monitor": "Monitor", "nav.heating": "Heating settings", "nav.batches": "Pellet batches", "nav.events": "Events",
        "nav.registers": "Registers", "nav.logs": "Logs", "nav.app": "Settings" },
  de: { "nav.monitor": "Monitor", "nav.heating": "Heizungseinstellungen", "nav.batches": "Pelletchargen", "nav.events": "Ereignisse",
        "nav.registers": "Register", "nav.logs": "Logs", "nav.app": "Einstellungen" },
};

// A page's translations plus the navigation labels.
function withNav(i18n) {
  for (const l of Object.keys(NAV_I18N)) i18n[l] = Object.assign({}, NAV_I18N[l], i18n[l] || {});
  return i18n;
}

// The language chosen on any page (kept in this browser), else the browser's.
function initialLang(i18n) {
  let l = "";
  try { l = localStorage.getItem("estyma-lang") || ""; } catch (e) {}
  if (i18n[l]) return l;
  return (navigator.languages || [navigator.language || "en"]).map((x) => String(x).slice(0, 2).toLowerCase()).find((x) => i18n[x]) || "en";
}

function saveLang(l) {
  try { localStorage.setItem("estyma-lang", l); } catch (e) {}
}
