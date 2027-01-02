"use strict";
const $ = (s, root = document) => root.querySelector(s);
const el = (tag, props = {}, ...children) => {
  const node = Object.assign(document.createElement(tag), props);
  node.append(...children);
  return node;
};

class ApiError extends Error {
  constructor(message, status, fields) { super(message); this.status = status; this.fields = fields || {}; }
}

async function api(path, data) {
  const options = { method: data === undefined ? "GET" : "POST", headers: { "X-Waechter": "1" } };
  if (data !== undefined) {
    options.headers["Content-Type"] = "application/json";
    options.body = JSON.stringify(data);
  }
  let response, body;
  try {
    response = await fetch(path, options);
    body = await response.json();
  } catch {
    throw new ApiError("Der Wächter ist gerade nicht erreichbar.", 0);
  }
  if (response.status === 401) showGate(false);
  if (!response.ok) throw new ApiError(body.error || "Das hat nicht geklappt.", response.status, body.fields);
  return body;
}

// --- Anmeldung ---
let firstRun = false, running = false, timer = 0, status = null;

function showGate(setup) {
  firstRun = setup;
  running = false;
  $("#app").hidden = true;
  $("#gate").hidden = false;
  $("#gate-text").textContent = setup
    ? "Lege ein Passwort für diese Seite fest. Danach hakst du an, was der Pi machen soll."
    : "Melde dich an.";
  $("#gate-repeat").hidden = !setup;
  $("#gate button").textContent = setup ? "Passwort festlegen" : "Anmelden";
  $("#gate-form").password.autocomplete = setup ? "new-password" : "current-password";
  $("#gate-form").password.focus();
}

$("#gate-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const form = e.target, error = $(".error", form), button = $("button", form);
  error.textContent = "";
  if (firstRun && form.password.value !== form.repeat.value) {
    error.textContent = "Die beiden Passwörter sind verschieden.";
    return;
  }
  button.disabled = true;
  try {
    await api(firstRun ? "/api/setup" : "/api/login", { password: form.password.value });
    const view = firstRun ? "setup" : "home";
    form.reset();
    showApp(view);
  } catch (err) {
    error.textContent = err.message;
  } finally {
    button.disabled = false;
  }
});

function showApp(view) {
  $("#gate").hidden = true;
  $("#app").hidden = false;
  running = true;
  openView(view);
  refresh();
}

function openView(view) {
  for (const name of ["home", "history", "setup"]) $("#" + name).hidden = name !== view;
  for (const b of document.querySelectorAll("nav button")) {
    if (b.dataset.view === view) b.setAttribute("aria-current", "page"); else b.removeAttribute("aria-current");
  }
  if (view === "history") loadHistory().catch(() => {});
  if (view === "setup") loadSettings().catch(() => {});
  scrollTo(0, 0);
}
for (const b of document.querySelectorAll("nav button")) b.addEventListener("click", () => openView(b.dataset.view));

// --- Status ---
const clock = (ts) => new Date(ts * 1000).toLocaleTimeString("de", { hour: "2-digit", minute: "2-digit" });
const day = (ts) => {
  const d = new Date(ts * 1000), today = new Date(), yesterday = new Date();
  yesterday.setDate(today.getDate() - 1);
  if (d.toDateString() === today.toDateString()) return "Heute";
  if (d.toDateString() === yesterday.toDateString()) return "Gestern";
  return d.toLocaleDateString("de", { weekday: "long", day: "numeric", month: "long" });
};
const since = (ts) => (day(ts) === "Heute" ? "" : `${day(ts)}, `) + clock(ts);

function headline(s) {
  const down = s.targets.filter((t) => t.down);
  if (s.offline) return ["warn", "Kein Netz", `Der Wächter erreicht seit ${since(s.offline)} die Fritzbox nicht. Solange meldet er nichts.`];
  if (s.adguard.active) return ["warn", "Ersatz läuft", "AdGuard ist weg. Dieser Pi hat übernommen."];
  if (!s.watch && s.adguard.on) return s.adguard.main_ok ? ["ok", "Steht bereit", "AdGuard läuft. Fällt er aus, springt dieser Pi ein."]
    : ["warn", "AdGuard stumm", s.adguard.error || "Der Haupt-AdGuard antwortet nicht."];
  if (!s.watch) return s.bluetooth.on
    ? ["ok", s.bluetooth.near ? "Handy ist nah" : "Lauscht", "Dieser Pi erkennt nur dein Handy. Die Überwachung ist aus."]
    : ["warn", "Nichts zu tun", "Hake in den Einstellungen an, was dieser Pi machen soll."];
  if (down.length) return ["down", down.length === 1 ? `${down[0].name} ist weg` : `${down.length} Geräte weg`,
    down.map((t) => `${t.name} seit ${since(t.down)}`).join(", ")];
  if (!s.last_round) return ["wait", "Prüft …", "Die erste Runde läuft."];
  return ["ok", "Alles läuft", `Zuletzt geprüft um ${clock(s.last_round)}.`];
}

function quality(dbm) {
  return dbm >= -60 ? "sehr gut" : dbm >= -70 ? "gut" : dbm >= -78 ? "schwach" : "sehr schwach";
}

function targetRow(t) {
  const shaky = t.error && !t.down;
  const kind = t.down ? "down" : shaky ? "shaky" : t.checked && !t.unknown ? "" : "open";
  const text = t.down ? (t.error ? `weg seit ${since(t.down)}` : "kommt wieder") : shaky ? "wackelt" : t.unknown ? "ohne Internet nicht prüfbar" : t.checked ? `${t.ms} ms` : "wird geprüft";
  const detail = [t.address, t.error].filter(Boolean).join(", ");
  return el("li", { className: kind }, el("i"), el("strong", { textContent: t.name }), el("span", { textContent: text }),
    ...(detail ? [el("small", { textContent: detail })] : []));
}

function draw(s) {
  const [lamp, word, why] = headline(s);
  $("#lamp").dataset.state = lamp;
  if ($("#state").textContent !== word) $("#state").textContent = word;
  $("#why").textContent = why;
  $("#node").textContent = s.name;
  document.title = lamp === "down" ? `${word} (${s.name})` : s.name;

  $("#watching").hidden = !s.watch;
  $("#targets").replaceChildren(...s.targets.map(targetRow));
  $("#quiet").textContent = s.quiet ? `Pause beenden (${Math.ceil(s.quiet / 60)} min)` : "1 Stunde nichts melden";

  const b = s.bluetooth;
  $("#bt").hidden = !b.on;
  if (b.on) {
    $("#bt-text").textContent = b.error || (!b.set ? "Trage in den Einstellungen noch die Kennung deines Handys ein."
      : b.near ? "Dein Handy ist ganz nah." : b.seen ? "Dein Handy ist in Reichweite." : "Dein Handy ist nicht zu sehen.");
    $("#meter").hidden = b.rssi === null;
    const place = (dbm) => Math.max(0, Math.min(100, (dbm + 100) / 70 * 100)) + "%";
    if (b.rssi !== null) {
      $("#level").style.width = place(b.rssi);
      $("#level").className = b.near ? "near" : "";
      $("#mark").style.left = place(b.limit);
      $("#meter").setAttribute("aria-label", `Signal ${b.rssi} dBm`);
    }
    $("#bt-hint").textContent = b.rssi === null ? "" : `Signal ${b.rssi} dBm. Der Strich zeigt, ab wann „ganz nah“ gilt (${b.limit} dBm).`;
  }

  const a = s.adguard;
  $("#ag").hidden = !a.on;
  if (a.on) {
    $("#ag-text").textContent = a.active ? `Eingesprungen seit ${since(a.active)}. Der Haupt-AdGuard ist weg, das Internet läuft über diesen Pi.`
      : a.note || a.error || (a.main_ok ? "Steht bereit. Der Haupt-AdGuard läuft." : a.main_ok === null ? "Startet …" : "Der Haupt-AdGuard antwortet gerade nicht.");
    $("#ag-hint").textContent = a.synced ? `Zuletzt abgeglichen: ${since(a.synced)}` : "Noch nicht abgeglichen";
  }

  drawUpdates(s.updates);

  const facts = [];
  if (s.wifi !== null) facts.push(["WLAN-Empfang", `${quality(s.wifi)} (${s.wifi} dBm)`]);
  facts.push(["Telegram", !s.telegram.set ? "nicht eingetragen" : s.waiting ? `${s.waiting} Meldungen warten` : "bereit"],
    ["Home Assistant", !s.ha.set ? "nicht eingetragen" : s.ha.connected ? "verbunden" : "nicht verbunden"],
    ["Läuft seit", since(s.started)], ["Version", s.version]);
  $("#facts").replaceChildren(...facts.map(([k, v]) => el("div", {}, el("dt", { textContent: k }), el("dd", { textContent: v }))));

  const notices = [];
  if (s.watch && !s.telegram.set) notices.push("Telegram fehlt noch, deshalb bekommst du keine Meldungen. Trage Bot-Token und Chat-ID in den Einstellungen ein.");
  else if (s.telegram.error) notices.push(s.telegram.error);
  if (s.updates.newer) notices.push(`Für den Wächter gibt es Version ${s.updates.newer}. Unten unter „Updates“ spielst du sie ein.`);
  if (s.updates.security) notices.push(`${s.updates.security} Sicherheitsupdates für das Betriebssystem warten. Unten unter „Updates“ spielst du sie ein.`);
  if (s.updates.reboot && !s.updates.busy) notices.push("Der Pi braucht einen Neustart, damit Updates wirken. Den Knopf findest du unten unter „Updates“.");
  if (s.ha.set && s.ha.error) notices.push(`Home Assistant: ${s.ha.error}`);
  if (notices.join() !== $("#notices").dataset.shown) {
    $("#notices").dataset.shown = notices.join();
    $("#notices").replaceChildren(...notices.map((t) => el("p", { textContent: t })));
  }
}

// --- Updates ---
const QUESTIONS = {
  system: "Das Betriebssystem jetzt aktualisieren? Das kann bis zu einer halben Stunde dauern. Den Pi solange nicht ausstecken.",
  alles: "Jetzt alles aktualisieren? Das kann bis zu einer halben Stunde dauern. Den Pi solange nicht ausstecken.",
  neustart: "Den Pi jetzt neu starten? Er ist dann etwa eine Minute weg.",
};
let upKey = "", pageVersion = null;

async function order(what, button) {
  if (QUESTIONS[what] && !confirm(QUESTIONS[what])) return;
  button.disabled = true;
  try {
    await api("/api/updates", { what });
  } catch (err) {
    $("#up-text").textContent = err.message;
    $("#up-text").className = "error";
    button.disabled = false;
    return;
  }
  refresh();
}

function drawUpdates(u) {
  if (pageVersion && pageVersion !== u.version) { location.reload(); return; }   // neue Fassung, neue Seite
  pageVersion = u.version;
  const key = JSON.stringify(u);
  if (key === upKey) return;
  upKey = key;
  const n = u.packages.length;
  const line = (name, isNew, text) => el("li", { className: isNew ? "new" : "" }, el("strong", { textContent: name }), el("span", { textContent: text }));
  $("#up-list").replaceChildren(
    line("Wächter", u.newer, u.newer ? `${u.version}, neu ist ${u.newer}` : `${u.version}, aktuell`),
    line("AdGuard", u.adguard, u.adguard ? "neue Version da" : "aktuell"),
    line("Betriebssystem", n, n ? `${n} ${n === 1 ? "Paket" : "Pakete"}${u.security ? `, davon ${u.security} für die Sicherheit` : ""}` : "aktuell"));

  if (!auto.contains(document.activeElement)) {
    auto.auto_update.checked = u.auto;
    auto.auto_time.value = u.auto_time;
  }

  const buttons = [];
  const add = (what, text, primary) => {
    const b = el("button", { type: "button", textContent: text, className: primary ? "primary" : "" });
    b.addEventListener("click", () => order(what, b));
    buttons.push(b);
  };
  const own = u.newer || u.adguard;
  if (!u.busy) {
    if (u.reboot) add("neustart", "Pi neu starten", true);
    if (own && n) add("alles", "Alles aktualisieren", true);
    if (own) add("waechter", u.newer ? "Nur den Wächter" : "Nur AdGuard", !n);
    if (n) add("system", "Nur das Betriebssystem", !own);
    if (own && !n) buttons.at(-1).textContent = u.newer ? "Wächter aktualisieren" : "AdGuard aktualisieren";
    if (n && !own) buttons.at(-1).textContent = "Betriebssystem aktualisieren";
    add("suchen", "Nach Updates suchen");
  }
  $("#up-buttons").replaceChildren(...buttons);

  const j = u.job, text = $("#up-text");
  text.className = !u.busy && j && j.state === "failed" ? "error" : "";
  text.textContent = u.busy ? `${j && j.state === "running" ? j.text : "Startet"} …`
    : [j && j.job !== "suchen" && j.state === "failed" ? `${j.text}.` : j && j.job !== "suchen" ? `Letztes Update um ${since(j.finished)}: fertig.` : "",
      u.error || "", u.checked ? `Zuletzt nachgesehen: ${since(u.checked)}` : "Sieht gerade nach …"].filter(Boolean).join(" ");
  $("#up-log").hidden = !j;
  if ($("#up-log").open) loadLog();
}
async function loadLog() {
  try {
    const box = $("#up-log pre");
    box.textContent = (await api("/api/updates/log")).join("\n") || "Noch leer.";
    box.scrollTop = box.scrollHeight;
  } catch { /* beim nächsten Mal */ }
}
$("#up-log").addEventListener("toggle", () => { if ($("#up-log").open) loadLog(); });
setInterval(() => { if (running && !document.hidden && status && status.updates.busy && $("#up-log").open) loadLog(); }, 3000);

// Haken und Uhrzeit gelten sofort, ohne Speichern-Knopf
const auto = $("#auto");
auto.addEventListener("submit", (e) => e.preventDefault());
auto.addEventListener("change", async () => {
  if (!auto.auto_time.value) return;
  const output = $("output", auto);
  try {
    await api("/api/settings", { auto_update: auto.auto_update.checked, auto_time: auto.auto_time.value });
    say(output, auto.auto_update.checked ? `Gespeichert. Jeden Tag um ${auto.auto_time.value} Uhr.` : "Gespeichert. Automatisch passiert nichts mehr.", true);
  } catch (err) {
    say(output, err.message, false);
  }
});

async function refresh() {
  clearTimeout(timer);
  if (!running) return;
  if (!document.hidden) {
    try {
      status = await api("/api/status");
      draw(status);
    } catch (err) {
      if (err.status !== 401) {
        $("#lamp").dataset.state = "warn";
        $("#state").textContent = "Offline";
        $("#why").textContent = err.message;
      }
    }
  }
  if (running) timer = setTimeout(refresh, status && status.bluetooth.on ? 1500 : 4000);
}
document.addEventListener("visibilitychange", () => { if (!document.hidden) refresh(); });

$("#check").addEventListener("click", async (e) => {
  e.target.disabled = true;
  try { await api("/api/check", {}); } catch { /* steht schon oben */ }
  setTimeout(() => { e.target.disabled = false; refresh(); }, 3000);
});
$("#quiet").addEventListener("click", async () => {
  try { await api("/api/quiet", { minutes: status && status.quiet ? 0 : 60 }); } catch { /* steht schon oben */ }
  refresh();
});

// --- Verlauf ---
async function loadHistory() {
  const events = await api("/api/events");
  const out = [];
  let list = null, last = "";
  for (const e of events) {
    if (day(e.time) !== last) {
      last = day(e.time);
      list = el("ul");
      out.push(el("h2", { textContent: last }), list);
    }
    list.append(el("li", { className: e.kind }, el("time", { textContent: clock(e.time) }), el("p", { textContent: e.text })));
  }
  $("#entries").replaceChildren(...(out.length ? out : [el("p", { textContent: "Noch ist nichts passiert." })]));
}

// --- Einstellungen ---
const form = $("#settings");
const KINDS = { http: "Webseite", tcp: "Port", dns: "DNS-Server", ping: "Ping", internet: "Internet" };
const HINTS = { http: "https://192.168.178.107:8123", tcp: "192.168.178.121:8006", dns: "192.168.178.5", ping: "192.168.178.20", internet: "" };

function row(t) {
  const name = el("input", { value: t.name, className: "name", placeholder: "Name", ariaLabel: "Name" });
  const kind = el("select", { className: "kind", ariaLabel: "Art" }, ...Object.entries(KINDS).map(([value, textContent]) => el("option", { value, textContent })));
  kind.value = t.kind;
  const address = el("input", { value: t.address, className: "address", ariaLabel: "Adresse", autocapitalize: "off", spellcheck: false });
  const fit = () => { address.placeholder = HINTS[kind.value]; address.disabled = kind.value === "internet"; if (address.disabled) address.value = ""; };
  kind.addEventListener("change", fit);
  fit();
  const remove = el("button", { type: "button", textContent: "Entfernen", ariaLabel: `${t.name || "Gerät"} entfernen` });
  const node = el("div", { className: "target" }, name, kind, address, remove);
  remove.addEventListener("click", () => node.remove());
  return node;
}
$("#add").addEventListener("click", () => {
  const node = row({ name: "", kind: "http", address: "" });
  $("#rows").append(node);
  $(".name", node).focus();
});

function showRoles() {
  $("#set-watch").hidden = !form.role_watch.checked;
  $("#set-bt").hidden = !form.role_bluetooth.checked;
  $("#set-ag").hidden = !form.role_adguard.checked;
}
form.role_watch.addEventListener("change", showRoles);
form.role_bluetooth.addEventListener("change", showRoles);
form.role_adguard.addEventListener("change", showRoles);

async function loadSettings() {
  const s = await api("/api/settings");
  for (const input of form.elements) {
    if (!input.name) continue;
    if (input.type === "checkbox") input.checked = s[input.name];
    else if (input.type === "password") {
      input.value = "";
      input.placeholder = s[input.name + "_set"] ? "gespeichert, leer lassen zum Behalten" : "";
    } else input.value = s[input.name] ?? "";
    input.removeAttribute("aria-invalid");
  }
  $("#rows").replaceChildren(...s.targets.map(row));
  showRoles();
  const around = await api("/api/beacons");
  $("#beacons").replaceChildren(...around.map((b) => el("option", { value: b.uuid, label: `${b.rssi} dBm` })));
  $("#around").textContent = around.length ? `Gerade in der Nähe: ${around.map((b) => `${b.uuid} (${b.rssi} dBm)`).join(", ")}`
    : "Steht in der Home-Assistant-App bei den Sensoren unter „BLE-Transmitter“.";
}

function say(output, text, good) {
  output.textContent = text;
  output.className = good ? "good" : "bad";
}

form.addEventListener("submit", async (e) => {
  e.preventDefault();
  const data = {}, output = $("#save-result"), button = $(".save button");
  for (const input of form.elements) {
    if (!input.name) continue;
    data[input.name] = input.type === "checkbox" ? input.checked : input.value;
    input.removeAttribute("aria-invalid");
  }
  data.targets = [...document.querySelectorAll(".target")].map((n) => ({
    name: $(".name", n).value, kind: $(".kind", n).value, address: $(".address", n).value }));
  $("#targets-error").textContent = "";
  button.disabled = true;
  try {
    await api("/api/settings", data);
    say(output, "Gespeichert.", true);
    await loadSettings();
    refresh();
  } catch (err) {
    for (const [name, text] of Object.entries(err.fields || {})) {
      if (name === "targets") $("#targets-error").textContent = text;
      else form.elements[name].setAttribute("aria-invalid", "true");
    }
    const [first] = Object.entries(err.fields || {});
    say(output, first ? `Nicht gespeichert: ${first[1]}` : err.message, false);
    const bad = $("[aria-invalid=true]", form);
    if (bad) bad.focus();
  } finally {
    button.disabled = false;
  }
});

$("#tg-test").addEventListener("click", async (e) => {
  e.target.disabled = true;
  say($("#tg-result"), "Sendet …", true);
  try {
    await api("/api/telegram/test", { tg_token: form.tg_token.value, tg_chat: form.tg_chat.value });
    say($("#tg-result"), "Angekommen? Dann noch speichern.", true);
  } catch (err) {
    say($("#tg-result"), err.message, false);
  } finally {
    e.target.disabled = false;
  }
});

$("#password").addEventListener("submit", async (e) => {
  e.preventDefault();
  const f = e.target, output = $("output", f);
  try {
    await api("/api/password", { old: f.old.value, new: f.new.value });
    f.reset();
    say(output, "Passwort geändert.", true);
  } catch (err) {
    say(output, err.message, false);
  }
});
$("#logout").addEventListener("click", async () => { try { await api("/api/logout", {}); } catch { /* egal */ } location.reload(); });

(async () => {
  try {
    const me = await api("/api/me");
    if (me.login) showApp("home"); else showGate(me.setup);
  } catch (err) {
    showGate(false);
    $("#gate .error").textContent = err.message;
  }
})();
