"use strict";
const $ = (id) => document.getElementById(id);

// Build elements with text nodes only, so metadata can never inject markup.
function h(tag, props = {}, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) {
    if (v === null || v === undefined || v === false) continue;
    if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else if (k === "value" || k === "checked" || k === "className") el[k] = v;
    else if (k === "css") for (const [n, x] of Object.entries(v)) el.style.setProperty(n, x);
    else el.setAttribute(k, v === true ? "" : v);
  }
  el.append(...kids.flat().filter((x) => x !== null && x !== undefined && x !== false));
  return el;
}

let app, batchId, items = [], openId = null, preview = null, pollTimer;
const picked = new Set();
const store = {
  get: (k) => { try { return localStorage.getItem(k); } catch { return null; } },
  set: (k, v) => { try { localStorage.setItem(k, v); } catch { /* storage is optional */ } },
};

function toast(msg) {
  $("toast").textContent = msg;
  $("toast").classList.add("on");
  clearTimeout(toast.t);
  toast.t = setTimeout(() => $("toast").classList.remove("on"), 5000);
}

async function api(method, url, data) {
  let r;
  try {
    r = await fetch(url, { method, headers: { "Content-Type": "application/json" },
      body: data === undefined ? undefined : JSON.stringify(data) });
  } catch {
    toast("ISBN Desk is not running. Start it again, then reload this page.");
    throw new Error("offline");
  }
  if (!r.ok) {
    const e = await r.json().catch(() => ({}));
    toast(e.error || "That did not work. Reload the page and try again.");
    throw new Error(e.error || r.status);
  }
  return r.json();
}

/* ---- batches ---- */
const CLOTH = ["#1d4e6b", "#8a2f3c", "#3f6b4a", "#5b3f78", "#7a4a1e", "#2f5d62", "#4a4f5c"];

async function loadState() {
  app = await api("GET", "/api/state");
  if (!app.batches.some((b) => b.id === batchId)) {
    const last = Number(store.get("batch"));
    batchId = app.batches.some((b) => b.id === last) ? last : app.batches[0]?.id;
  }
  drawStack();
}

function drawStack() {
  const most = Math.max(1, ...app.batches.map((b) => b.count));
  $("stack").replaceChildren(...app.batches.map((b) =>
    h("button", { className: "spine", "aria-current": String(b.id === batchId), onclick: () => openBatch(b.id),
      css: { "--c": CLOTH[b.id % CLOTH.length], width: `${68 + 32 * Math.sqrt(b.count / most)}%` } },
    h("span", {}, b.name), h("span", {}, String(b.count)))));
}

async function openBatch(id) {
  batchId = id;
  store.set("batch", id);
  picked.clear();
  closeDrawer();
  items = [];
  $("rows").replaceChildren();
  await refresh();
}

async function newBatch(name = "") {
  const b = await api("POST", "/api/batches", { name });
  await loadState();
  await openBatch(b.id);
}

async function refresh() {
  clearTimeout(pollTimer);
  await loadState();
  if (batchId) {
    const asked = batchId;
    const got = await api("GET", `/api/batches/${asked}/items`);
    if (asked !== batchId) return;
    items = got;
  } else items = [];
  draw();
  if (items.some((i) => waiting(i))) pollTimer = setTimeout(() => refresh().catch(() => {}), 1200);
}

const waiting = (i) => i.status === "queued" || i.status === "looking";
const STATUS = { queued: "Waiting for lookup", looking: "Looking up", missing: "No source has this ISBN",
  failed: "Lookup failed" };

/* ---- table ---- */
function draw() {
  const batch = app.batches.find((b) => b.id === batchId);
  $("batch").hidden = !batch || !items.length;
  $("empty").hidden = Boolean(batch && items.length);
  $("empty").textContent = batch
    ? `“${batch.name}” is empty. Scan a barcode above, or paste a list of ISBNs. Repeat an ISBN to add another copy.`
    : "Scan a barcode above, or paste a list of ISBNs. Your first batch is created for you.";
  if (!batch) return;
  if (document.activeElement !== $("batch-name")) $("batch-name").value = batch.name;
  const left = items.filter(waiting).length;
  const n = `${items.length} ${items.length === 1 ? "book" : "books"}`;
  $("progress").textContent = left ? `${n}, ${left} still being looked up` : n;

  const body = $("rows"), ids = new Set(items.map((i) => i.id));
  for (const tr of [...body.children]) if (!ids.has(Number(tr.dataset.id))) tr.remove();
  for (const id of [...picked]) if (!ids.has(id)) picked.delete(id);
  const have = new Map([...body.children].map((tr) => [Number(tr.dataset.id), tr]));
  items.forEach((item, n) => {
    let tr = have.get(item.id);
    const editing = tr && tr.contains(document.activeElement) && document.activeElement.matches("input:not([type=checkbox]),select");
    if (!tr || (tr.dataset.rev !== String(item.rev) && !editing)) {
      const fresh = row(item);
      if (tr) tr.replaceWith(fresh);
      tr = fresh;
    }
    if (body.children[n] !== tr) body.insertBefore(tr, body.children[n] || null);
    tr.classList.toggle("open", item.id === openId);
  });
  drawBulk();
  if (openId) {
    const item = items.find((i) => i.id === openId);
    if (!item) closeDrawer();
    else if ($("drawer").dataset.rev !== String(item.rev) && !$("drawer").contains(document.activeElement)) drawDrawer(item);
  }
}

function chosenCover(item) {
  // A cover picked by hand comes first, then a scan of the actual copy.
  return item.covers.find((c) => c.large === item.fields.cover) || scans(item)[0] || item.covers[0] ||
    photos(item).map((u) => ({ thumb: u, large: u }))[0] || null;
}
const scans = (item) => (item.scans || []).map((p) => ({ id: p.id, scan: true, thumb: `/photos/${p.id}/thumb?v=${p.rev}`, large: `/photos/${p.id}/full?v=${p.rev}` }));
const photos = (item) => (item.fields.photos || "").match(/https?:\/\/\S+/g) || [];

function coverEl(cover, title, cls = "") {
  if (!cover) return h("div", { className: `cover ${cls}` }, "No cover");
  const box = h("button", { type: "button", className: `cover ${cls}`, "aria-label": `Large cover of ${title}`,
    onclick: () => viewCover(cover, title) });
  box.append(h("img", { src: cover.thumb, alt: "", loading: "lazy", onerror: () => box.replaceChildren("No cover") }));
  return box;
}

function viewCover(cover, title) {
  const note = h("p", { className: "soft" }, "Loading the large image");
  const img = h("img", { alt: `Cover of ${title}` });
  img.onload = () => { note.textContent = `${img.naturalWidth} by ${img.naturalHeight} pixels${cover.source ? `, from ${app.sources[cover.source].name}` : cover.scan ? ", your scan" : ""}`; };
  img.onerror = () => {
    if (!img.dataset.retried) { img.dataset.retried = "1"; img.src = cover.thumb; }
    else note.textContent = "This image could not be loaded.";
  };
  img.src = cover.large;
  $("viewer").replaceChildren(img, note, h("div", { className: "actions" },
    h("a", { href: cover.thumb, target: "_blank", rel: "noreferrer" }, "Open thumbnail"),
    h("a", { href: cover.large, target: "_blank", rel: "noreferrer" }, "Open large image"),
    h("button", { onclick: () => $("viewer").close(), autofocus: true }, "Close")));
  $("viewer").showModal();
}

function input(item, field, props = {}) {
  const save = (e) => saveField(item, field, e.target.value);
  if (app.vocab[field]) {
    const now = item.fields[field] || "";
    const opts = ["", ...app.vocab[field]];
    if (!opts.includes(now)) opts.push(now);
    const el = h("select", { ...props, className: now ? "" : "blank", onchange: (e) => { el.classList.toggle("blank", !el.value); save(e); } },
      opts.map((o) => h("option", { value: o }, o || "Not set")));
    el.value = now;
    return el;
  }
  if (["description", "synopsis", "notes", "photos"].includes(field)) {
    return h("textarea", { rows: field === "synopsis" ? 5 : 3, value: item.fields[field] || "", ...props, onchange: save });
  }
  return h("input", { value: item.fields[field] || "", autocomplete: "off", ...props, onchange: save });
}

async function saveField(item, field, value) {
  item.fields[field] = value;
  if (item.id === undefined) return;
  // Save in order, so quick changes to one field cannot overtake each other.
  saves += 1;
  const mine = saveQueue.then(() => api("PATCH", `/api/items/${item.id}`, { [field]: value }));
  saveQueue = mine.catch(() => {});
  try { await mine; } finally { saves -= 1; }
  if (!saves) await refresh();
}
let saves = 0, saveQueue = Promise.resolve();

function row(item) {
  const f = item.fields, title = f.title || (item.isbn ? item.isbn : "Untitled book");
  const cell = (cls, field, label, props) => h("td", { className: cls }, input(item, field, { "aria-label": `${label} for ${title}`, ...props }));
  const errs = Object.keys(item.errors);
  const sent = Object.keys(item.exported).map((k) => ({ homebase: "HomeBase", biblio: "Biblio" })[k]).filter(Boolean);
  return h("tr", { "data-id": item.id, "data-rev": item.rev },
    h("td", {}, h("input", { type: "checkbox", checked: picked.has(item.id), "aria-label": `Select ${title}`,
      onchange: (e) => { e.target.checked ? picked.add(item.id) : picked.delete(item.id); drawBulk(); } })),
    h("td", {}, coverEl(chosenCover(item), title)),
    h("td", { className: "book" }, h("b", {}, title),
      h("span", { className: "soft" }, [f.author, f.publisher, f.year].filter(Boolean).join(", ")),
      item.isbn && f.title && h("span", { className: "soft" }, item.isbn),
      STATUS[item.status] && h("span", { className: waiting(item) ? "soft" : "bad" }, STATUS[item.status]),
      !waiting(item) && errs.length > 0 && h("span", { className: "warn soft" }, `No answer from ${errs.map((s) => app.sources[s]?.name || s).join(", ")}`),
      item.sku_owner && !item.sku_same && h("span", { className: "bad" }, `Item ID ${f.sku} is used by another listing in HomeBase`),
      item.stock.length > 0 && h("span", { className: "warn" }, stockNote(item)),
      sent.length > 0 && h("span", { className: "soft" }, `Exported to ${sent.join(" and ")}`)),
    cell("c-id", "sku", "Item ID"), cell("c-sel", "condition", "Condition"), cell("c-sel", "jacket", "Jacket"),
    cell("c-sel", "binding", "Binding"), cell("c-price", "price", "Price", { inputmode: "decimal" }),
    cell("c-qty", "quantity", "Quantity", { inputmode: "numeric" }), cell("c-loc", "location", "Location"),
    h("td", {}, h("button", { "aria-label": `Details for ${title}`, onclick: () => openDrawer(item.id) }, "Details")));
}

/* ---- bulk edit ---- */
const LABELS = { condition: "Condition", jacket: "Jacket condition", binding: "Binding", price: "Price",
  quantity: "Quantity", location: "Location", catalog: "Catalog", edition: "Edition", printing: "Printing", signed: "Signed",
  type: "Listing type", language: "Language", description: "Description", keywords: "Keywords", cost: "Cost", notes: "Private notes" };

function drawBulk() {
  $("bulk").hidden = !picked.size;
  $("bulk-count").textContent = `${picked.size} selected`;
  $("all").checked = picked.size > 0 && picked.size === items.length;
  $("all").indeterminate = picked.size > 0 && picked.size < items.length;
}
function bulkValue() {
  const el = input({ fields: {} }, $("bulk-field").value, { "aria-label": "New value" });
  if (el.tagName === "TEXTAREA") el.rows = 1;
  $("bulk-value-slot").replaceChildren(el);
}
async function bulk(action, extra = {}) {
  await api("POST", "/api/items/bulk", { ids: [...picked], action, ...extra });
  await refresh();
}

/* ---- drawer ---- */
const DETAIL = [
  ["title", "Title", 1], ["author", "Author", 1], ["publisher", "Publisher", 1], ["place", "Place published"], ["year", "Year"],
  ["condition", "Condition"], ["jacket", "Jacket condition"], ["binding", "Binding"], ["price", "Price"],
  ["edition", "Edition"], ["printing", "Printing"], ["signed", "Signed"], ["quantity", "Quantity"],
  ["description", "Description of this copy", 1], ["synopsis", "Publisher’s synopsis", 1],
  ["photos", "Links to your own photos, one per line", 1],
  ["illustrator", "Illustrator"], ["language", "Language"], ["pages", "Pages"], ["weight", "Weight in pounds"],
  ["volume", "Volume"], ["size", "Size"], ["type", "Listing type"], ["catalog", "Catalog"], ["keywords", "Keywords", 1],
  ["sku", "Item ID"], ["location", "Location"], ["cost", "Cost"], ["notes", "Private notes", 1]];

function openDrawer(id) {
  openId = id;
  preview = null;
  drawDrawer(items.find((i) => i.id === id));
  draw();
  $("drawer").querySelector("button").focus();
}
function closeDrawer() {
  openId = preview = null;
  $("drawer").hidden = true;
  document.body.classList.remove("with-drawer");
  document.querySelectorAll("tr.open").forEach((r) => r.classList.remove("open"));
}

function drawDrawer(item) {
  const f = item.fields, title = f.title || item.isbn || "Untitled book", cover = chosenCover(item);
  const pick = async (c) => { await saveField(item, "cover", c.large); drawDrawer(items.find((i) => i.id === item.id) || item); };
  const alternatives = (field) => {
    const seen = new Set([f[field] || ""]), out = [];
    for (const [sid, vals] of Object.entries(item.sources)) {
      const v = vals[field];
      if (!v || seen.has(v)) continue;
      seen.add(v);
      out.push(h("button", { type: "button", className: "link", onclick: async () => {
        await saveField(item, field, v);
        drawDrawer(items.find((i) => i.id === item.id) || item);
      } }, `Use ${app.sources[sid].name}: ${v.length > 90 ? v.slice(0, 90) + "…" : v}`));
    }
    return out.length ? h("div", { className: "others" }, out) : null;
  };
  const isbn = encodeURIComponent(item.isbn);
  const errors = Object.entries(item.errors).map(([s, e]) => h("p", { className: "warn" }, `${app.sources[s]?.name || s}: ${e}`));
  $("drawer").dataset.rev = item.rev || "";
  $("drawer").replaceChildren(...[
    h("div", { className: "drawer-head" }, h("h2", {}, title), h("button", { onclick: closeDrawer }, "Close")),
    preview && h("p", {}, "Not saved yet. ", h("button", { className: "primary", onclick: () => addText(item.isbn).then(closeDrawer) }, "Add to batch")),
    h("div", { className: "covers" }, coverEl(cover, title, "main"),
      (item.covers.length > 1 || (item.scans?.length && item.covers.length)) && item.covers.map((c) => h("button", { type: "button", className: `cover alt${c === cover ? " on" : ""}`,
        "aria-label": `Use this cover from ${app.sources[c.source].name}`, onclick: () => pick(c) }, h("img", { src: c.thumb, alt: "" })))),
    item.id && h("section", { id: "scans" }, scanSection(item)),
    ...(item.isbn ? [h("p", { className: "soft" }, `ISBN ${item.isbn}`),
      h("div", { className: "links" },
        h("a", { href: `https://www.abebooks.com/servlet/SearchResults?isbn=${isbn}`, target: "_blank", rel: "noreferrer" }, "Prices on AbeBooks"),
        h("a", { href: `https://www.biblio.com/search.php?stage=1&isbn=${isbn}`, target: "_blank", rel: "noreferrer" }, "Prices on Biblio"))] : []),
    stockList(item),
    ...errors,
    h("div", { className: "fields" }, DETAIL.map(([field, label, wide]) => {
      const box = input(item, field);
      return h("div", { className: wide ? "wide" : "" }, h("label", {}, label, box), alternatives(field),
        field === "description" && item.id && descriptionBuilder(item, box));
    }))].filter(Boolean));
  $("drawer").hidden = false;
  document.body.classList.add("with-drawer");
}

/* ---- HomeBase inventory ---- */
const plural = (n, word) => `${n.toLocaleString()} ${word}${n === 1 ? "" : "s"}`;
function stockNote(item) {
  if (item.sku_same) return `In HomeBase as ${item.sku_owner.sku}`;
  const live = item.stock.filter((s) => !s.sold).length;
  const same = item.isbn ? "" : " with this title";
  return live ? `Already have ${live === 12 ? "12 or more copies" : live === 1 ? "1 copy" : `${live} copies`}${same} for sale` : `Sold before${same}`;
}
function stockList(item) {
  if (!item.stock?.length) return null;
  return h("section", {}, h("h3", {}, item.isbn ? "This book in HomeBase" : "Same title in HomeBase"),
    h("ul", { className: "problems" }, item.stock.map((s) => h("li", {}, h("b", {}, s.sku), " ",
      [s.sold ? "Sold" : "For sale", s.condition, s.price && `$${s.price}`, !s.sold && s.location && `at ${s.location}`].filter(Boolean).join(", ")))));
}

$("open-inventory").onclick = () => {
  const inv = app.inventory, file = h("input", { type: "file", accept: ".csv,.txt,.tab,text/*", "aria-label": "HomeBase export file" });
  const load = h("button", { className: "primary", disabled: true }, inv ? "Replace inventory" : "Load inventory");
  file.onchange = () => { load.disabled = !file.files.length; };
  load.onclick = async () => {
    load.disabled = true;
    const bytes = await file.files[0].arrayBuffer();
    let text; // HomeBase writes Windows-1252; a file saved again elsewhere may be UTF-8
    try { text = new TextDecoder("utf-8", { fatal: true }).decode(bytes); } catch { text = new TextDecoder("windows-1252").decode(bytes); }
    let r;
    try { r = await api("PUT", "/api/inventory", { text }); } catch { load.disabled = false; return; }
    closeDialog();
    await refresh();
    toast(`Loaded ${plural(r.count, "listing")}, ${r.for_sale.toLocaleString()} for sale.`);
  };
  showDialog(h("h2", {}, "HomeBase inventory"),
    h("p", {}, "Load your HomeBase listings to see which books you already have, and to stop new item IDs from clashing with existing ones. This only reads the file. HomeBase is not changed."),
    h("p", { className: inv ? "" : "soft" }, inv ? `${plural(inv.count, "listing")} loaded on ${new Date(inv.at * 1000).toLocaleString([], { dateStyle: "long", timeStyle: "short" })}. Load a new export whenever HomeBase has changed.` : "No inventory is loaded."),
    h("h3", {}, "Load an export"),
    h("p", { className: "soft" }, "In HomeBase, choose File, Export, Listings, then All, and save as CSV or tab-delimited."), file,
    h("div", { className: "actions" }, inv && h("button", { className: "danger", onclick: async () => { await api("DELETE", "/api/inventory"); closeDialog(); await refresh(); toast("Inventory removed from this app."); } }, "Forget inventory"),
      h("button", { onclick: closeDialog }, "Cancel"), load));
};

/* ---- description builder ---- */
const phrasePattern = (p) => new RegExp(`(^|[.!?]\\s+|\\n\\s*)${p.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}([.!?]+(?=\\s|$)|$)`, "i");
const hasPhrase = (text, p) => phrasePattern(p).test(text.trimEnd());

// Each phrase is its own sentence, so it can be taken out again cleanly.
function togglePhrase(text, p) {
  text = text.trimEnd();
  if (hasPhrase(text, p)) return text.replace(phrasePattern(p), "$1").replace(/ {2,}/g, " ").trim();
  if (text && !/[.!?]$/.test(text)) text += ".";
  return `${text} ${p}${/[.!?]$/.test(p) ? "" : "."}`.trim();
}

function phraseButtons(isOn, toggle) {
  const all = [];
  const sync = () => all.forEach(([p, b]) => b.setAttribute("aria-pressed", String(isOn(p))));
  const el = h("div", {}, app.settings.phrases.map((g) => h("div", { className: "phrases", role: "group", "aria-label": g.group },
    h("span", { className: "soft" }, g.group),
    g.phrases.map((p) => {
      const b = h("button", { type: "button", className: "phrase", onclick: () => { toggle(p); sync(); } }, p);
      all.push([p, b]);
      return b;
    }))));
  sync();
  return { el, sync };
}

function descriptionBuilder(item, box) {
  const buttons = phraseButtons((p) => hasPhrase(box.value, p), (p) => {
    box.value = togglePhrase(box.value, p);
    saveField(item, "description", box.value);
  });
  box.addEventListener("input", buttons.sync);
  return h("details", { className: "builder", open: store.get("builder") !== "closed",
    ontoggle: (e) => store.set("builder", e.target.open ? "open" : "closed") },
  h("summary", {}, "Build from phrases"), buttons.el,
  h("button", { type: "button", className: "link", onclick: editPhrases }, "Edit phrases"));
}

function describeSelected() {
  const chosen = new Set(), n = picked.size;
  const go = h("button", { className: "primary", disabled: true, onclick: async () => {
    closeDialog();
    await bulk("describe", { phrases: [...chosen] });
    toast(`Added to ${n} ${n === 1 ? "description" : "descriptions"}.`);
  } }, "Add to descriptions");
  const buttons = phraseButtons((p) => chosen.has(p), (p) => { chosen.delete(p) || chosen.add(p); go.disabled = !chosen.size; });
  showDialog(h("h2", {}, `Add to ${n} ${n === 1 ? "description" : "descriptions"}`),
    h("p", { className: "soft" }, "Phrases go after any text already there. A book that already has a phrase is not given it twice."),
    buttons.el, h("div", { className: "actions" }, h("button", { onclick: closeDialog }, "Cancel"), go));
}

function editPhrases() {
  const list = h("div");
  const add = (g) => {
    const name = h("input", { value: g.group, "aria-label": "Group name" });
    const text = h("textarea", { rows: Math.max(3, g.phrases.length), value: g.phrases.join("\n"), "aria-label": "Phrases, one per line" });
    const el = h("div", { className: "phrase-group" }, name, text);
    el.read = () => ({ group: name.value, phrases: text.value.split("\n") });
    list.append(el);
    return name;
  };
  app.settings.phrases.forEach(add);
  showDialog(h("h2", {}, "Edit phrases"),
    h("p", { className: "soft" }, "Put one phrase on each line. Empty a group to remove it. Descriptions you have already written do not change."), list,
    h("div", { className: "tools" },
      h("button", { onclick: () => add({ group: "", phrases: [] }).focus() }, "Add a group"),
      h("button", { onclick: () => { list.replaceChildren(); app.standard_phrases.forEach(add); } }, "Go back to the standard phrases")),
    h("div", { className: "actions" }, h("button", { onclick: closeDialog }, "Cancel"),
      h("button", { className: "primary", onclick: async () => {
        await api("PUT", "/api/settings", { phrases: [...list.children].map((el) => el.read()) });
        closeDialog();
        await refresh();
        const item = items.find((i) => i.id === openId);
        if (item) drawDrawer(item);
        toast("Phrases saved.");
      } }, "Save phrases")));
}

/* ---- scanning photos ---- */
let scanning = null; // id of the book being scanned
const scannerName = () => store.get("scanner-name");

function scanSection(item) {
  const shots = scans(item), busy = scanning !== null;
  return [h("h3", {}, "Photos of this copy"),
    shots.length > 0 && h("div", { className: "covers" }, shots.map((p, n) => h("button", { type: "button", className: "cover shot",
      "aria-label": `Edit photo ${n + 1}`, onclick: () => editPhoto(item.id, p.id) }, h("img", { src: p.thumb, alt: "" })))),
    h("div", { className: "scan-actions" },
      h("button", { disabled: busy, onclick: () => (store.get("scanner") ? scanPhoto(item.id) : chooseScanner(item.id)) },
        busy ? (scanning === item.id ? "Scanning" : "Scanning another book") : shots.length ? "Scan another photo" : "Scan a photo"),
      h("button", { className: "link", disabled: busy, onclick: () => chooseScanner(null) }, scannerName() ? `${scannerName()}, ${store.get("scan-dpi")} dpi` : "Choose a scanner"))]
    .filter(Boolean);
}
// Redraw only this part, so text being typed elsewhere in the panel is not lost.
function drawScans() {
  const item = items.find((i) => i.id === openId);
  if (item && $("scans")) $("scans").replaceChildren(...scanSection(item));
}

async function scanPhoto(id) {
  scanning = id;
  drawScans();
  try {
    await api("POST", `/api/items/${id}/scan`, { scanner: store.get("scanner"), dpi: Number(store.get("scan-dpi")) });
    await refresh();
    toast("Photo added.");
  } catch { /* already shown */ } finally { scanning = null; drawScans(); }
}

async function chooseScanner(thenScan) {
  const list = h("div"), dpi = h("select"), go = h("button", { className: "primary", disabled: true }, thenScan ? "Scan" : "Use this scanner");
  let pick = null;
  const look = async () => {
    list.replaceChildren(h("p", { className: "soft" }, "Looking for scanners"));
    go.disabled = true;
    let r;
    try { r = await api("GET", "/api/scanners"); }
    catch { list.replaceChildren(h("p", { className: "bad" }, "The search for scanners failed.")); return; }
    pick = r.scanners.find((s) => s.id === store.get("scanner")) || r.scanners[0] || null;
    go.disabled = !pick;
    dpi.replaceChildren(...r.resolutions.map((d) => h("option", { value: d }, `${d} dpi`)));
    dpi.value = store.get("scan-dpi") || 200;
    list.replaceChildren(...r.scanners.map((s) => h("label", { className: "choice" },
      h("input", { type: "radio", name: "scanner", checked: s === pick, onchange: () => { pick = s; } }), h("span", {}, s.name))),
    ...(r.scanners.length ? [] : [h("p", {}, "No scanner found. Connect it by USB, switch it on, and make sure it works in your computer’s own scanning app.")]),
    ...r.messages.map((m) => h("p", { className: "warn" }, m)));
  };
  go.onclick = () => {
    store.set("scanner", pick.id);
    store.set("scanner-name", pick.name);
    store.set("scan-dpi", dpi.value);
    closeDialog();
    drawScans();
    if (thenScan) scanPhoto(thenScan);
  };
  showDialog(h("h2", {}, "Choose a scanner"), list,
    h("label", { className: "inline" }, "Resolution", dpi),
    h("p", { className: "soft" }, "200 dpi suits most covers. Higher settings scan more slowly."),
    h("div", { className: "actions" }, h("button", { onclick: closeDialog }, "Cancel"), h("button", { onclick: look }, "Search again"), go));
  await look();
}

function editPhoto(itemId, photoId) {
  let box = null, version = Date.now();
  const img = h("img", { alt: "The whole scan", draggable: "false" }), sel = h("div", { className: "sel", hidden: true }), result = h("img", { alt: "Cropped photo" });
  const stage = h("div", { className: "stage" }, img, sel);
  const apply = h("button", { disabled: true, onclick: () => change({ crop: box }) }, "Crop to selection");
  const show = () => {
    version += 1;
    img.src = `/photos/${photoId}/whole?v=${version}`;
    result.src = `/photos/${photoId}/full?v=${version}`;
    box = null; sel.hidden = true; apply.disabled = true;
  };
  const change = async (what) => { try { await api("PATCH", `/api/photos/${photoId}`, what); } catch { return; } show(); await refresh(); drawScans(); };
  const at = (e) => {
    const r = img.getBoundingClientRect();
    return [Math.min(1, Math.max(0, (e.clientX - r.left) / r.width)), Math.min(1, Math.max(0, (e.clientY - r.top) / r.height))];
  };
  stage.onpointerdown = (e) => {
    const [x, y] = at(e);
    stage.setPointerCapture(e.pointerId);
    stage.onpointermove = (m) => {
      const [a, b] = at(m);
      box = [Math.min(x, a), Math.min(y, b), Math.max(x, a), Math.max(y, b)];
      sel.hidden = false;
      for (const [k, v] of Object.entries({ left: box[0], top: box[1], width: box[2] - box[0], height: box[3] - box[1] })) sel.style[k] = `${v * 100}%`;
      apply.disabled = box[2] - box[0] < 0.02 || box[3] - box[1] < 0.02;
    };
  };
  stage.onpointerup = stage.onpointercancel = () => { stage.onpointermove = null; };
  show();
  showDialog(h("h2", {}, "Edit photo"),
    h("p", { className: "soft" }, "The book’s edges are found automatically. To change them, drag across the whole scan on the left."),
    h("div", { className: "editor" }, h("div", {}, h("p", {}, "Whole scan"), stage), h("div", {}, h("p", {}, "Photo"), result)),
    h("div", { className: "tools" }, apply,
      h("button", { onclick: () => change({ crop: "auto" }) }, "Find edges again"),
      h("button", { onclick: () => change({ crop: "none" }) }, "Use whole scan"),
      h("button", { onclick: () => change({ turn: -90 }) }, "Rotate left"),
      h("button", { onclick: () => change({ turn: 90 }) }, "Rotate right"),
      h("button", { onclick: () => change({ first: true }).then(() => toast("This is now the main photo.")) }, "Make main photo")),
    h("div", { className: "actions" },
      h("button", { className: "danger", onclick: () => confirmDialog("Delete this photo?", "You would need to scan it again.", "Delete photo",
        async () => { await api("DELETE", `/api/photos/${photoId}`); await refresh(); drawScans(); }) }, "Delete photo"),
      h("button", { className: "primary", onclick: closeDialog }, "Done")));
}

/* ---- adding ---- */
async function addText(text) {
  if (!text.trim()) return;
  if (!batchId) await newBatch();
  const r = await api("POST", `/api/batches/${batchId}/items`, { text });
  const n = r.added.length;
  if (r.rejected.length) toast(`${n ? `Added ${n}. ` : ""}Not valid ISBNs: ${r.rejected.slice(0, 5).join(", ")}${r.rejected.length > 5 ? ` and ${r.rejected.length - 5} more` : ""}`);
  else if (!n) toast("No ISBN found in that text.");
  else if (n > 1) toast(`Added ${n} books.`);
  await refresh();
  return r;
}

$("scan").addEventListener("submit", async (e) => {
  e.preventDefault();
  const box = $("scan-box"), text = box.value;
  box.value = ""; // clear at once so the next scan is not appended
  box.rows = 1;
  try {
    const r = await addText(text);
    if (r && !r.added.length && !box.value) { box.value = text; box.select(); }
  } catch { if (!box.value) box.value = text; }
  box.focus();
});
$("scan-box").addEventListener("keydown", (e) => {
  if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); $("scan").requestSubmit(); }
});
$("scan-box").addEventListener("input", (e) => { e.target.rows = Math.min(8, e.target.value.split("\n").length); });

$("preview").onclick = async () => {
  const isbn = $("scan-box").value.trim();
  if (!isbn) { toast("Type an ISBN first."); $("scan-box").focus(); return; }
  $("preview").disabled = true;
  try {
    const r = await api("GET", `/api/lookup?isbn=${encodeURIComponent(isbn)}`);
    closeDrawer();
    preview = { ...r, fields: { ...r.fields } };
    drawDrawer(preview);
    if (!Object.keys(r.sources).length) toast("No source has this ISBN.");
  } catch { /* already shown */ } finally { $("preview").disabled = false; }
};
$("pick-file").onclick = () => $("file").click();
$("file").onchange = async (e) => {
  const file = e.target.files[0];
  e.target.value = "";
  if (file) await addText(await file.text());
};
$("add-blank").onclick = async () => {
  if (!batchId) await newBatch();
  const r = await api("POST", `/api/batches/${batchId}/items`, { blank: true });
  await refresh();
  openDrawer(r.added[0]);
  $("drawer").querySelector(".fields input").focus();
};

$("find-title").onclick = () => {
  const box = h("input", { "aria-label": "Title or author", autofocus: true }), out = h("div");
  const go = async (e) => {
    e.preventDefault();
    out.replaceChildren(h("p", { className: "soft" }, "Searching Open Library"));
    let hits;
    try { hits = await api("GET", `/api/search?q=${encodeURIComponent(box.value)}`); }
    catch { out.replaceChildren(h("p", { className: "bad" }, "The search failed. Try again in a minute.")); return; }
    out.replaceChildren(...(hits.length ? hits.map((x) => {
      const pick = h("select", { "aria-label": `Edition of ${x.title}` }, x.isbns.map((i) => h("option", { value: i }, i)));
      return h("div", { className: "hit" }, x.cover ? h("div", { className: "cover" }, h("img", { src: x.cover, alt: "" })) : h("div", { className: "cover" }, "No cover"),
        h("div", {}, h("b", {}, x.title), h("div", { className: "soft" }, [x.authors.slice(0, 3).join("; "), x.year && `first published ${x.year}`].filter(Boolean).join(", "))),
        pick, h("button", { onclick: () => addText(pick.value).then(() => toast(`Added ${x.title}.`)) }, "Add"));
    }) : [h("p", {}, "Nothing with an ISBN matched. Try fewer words, or add the book without an ISBN.")]));
  };
  showDialog(h("h2", {}, "Find by title or author"),
    h("p", { className: "soft" }, "A title can have many editions. Check the ISBN against your copy before adding it."),
    h("form", { className: "search-row", onsubmit: go }, box, h("button", { className: "primary" }, "Search")), out,
    h("div", { className: "actions" }, h("button", { onclick: closeDialog }, "Close")));
};

/* ---- dialogs ---- */
function showDialog(...kids) {
  $("dialog").replaceChildren(...kids);
  if (!$("dialog").open) $("dialog").showModal();
}
const closeDialog = () => $("dialog").close();

function confirmDialog(title, text, action, run) {
  showDialog(h("h2", {}, title), h("p", {}, text), h("div", { className: "actions" },
    h("button", { onclick: closeDialog, autofocus: true }, "Cancel"),
    h("button", { className: "danger", onclick: async () => { closeDialog(); await run(); } }, action)));
}

const EXPORT_HELP = {
  homebase: "A CSV with the same columns as HomeBase 3’s own export. In HomeBase, use File, Import, then choose a different file type.",
  biblio: "Tab-delimited text with a header line, for Biblio’s inventory upload. Biblio needs about a day to set up a new file layout the first time.",
  csv: "Every field, for Excel or any other program.", tsv: "Every field, separated by tabs." };

$("export").onclick = async () => {
  let fmt = store.get("format");
  if (!app.formats[fmt]) fmt = "homebase";
  const ids = picked.size ? [...picked] : null;
  const report = h("div"), actions = h("div", { className: "actions" });
  const syn = h("input", { type: "checkbox" }), stock = h("input", { type: "checkbox" });
  const synRow = h("label", { className: "choice" }, syn, h("span", {}, "Add the publisher’s synopsis to the description"));
  const stockRow = h("label", { className: "choice" }, stock, h("span", {}, "Use the looked-up cover when a book has no photo of its own. Check that you have the right to use these images."));

  const shot = items.filter((i) => i.scans.length && (!ids || ids.includes(i.id))).length;
  const photoRow = shot > 0 && h("p", {}, h("button", { onclick: () => download("/api/photos/zip", { batch: batchId, ids }) },
    `Download scanned photos for ${shot} ${shot === 1 ? "book" : "books"}`),
  h("span", { className: "soft" }, " A ZIP with each photo named by item ID. Photos are not part of the listing file."));

  const download = async (path, data) => {
    const r = await fetch(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(data) });
    if (!r.ok) { toast((await r.json().catch(() => ({}))).error || "The export failed."); return null; }
    const name = r.headers.get("Content-Disposition").match(/filename="?([^";]+)"?/)[1];
    const url = URL.createObjectURL(await r.blob());
    h("a", { href: url, download: name }).click();
    setTimeout(() => URL.revokeObjectURL(url), 10000);
    return { r, name };
  };
  const save = async (skip) => {
    const done = await download("/api/export", { batch: batchId, ids, format: fmt, skip, options: { synopsis: syn.checked, stock_covers: stock.checked } });
    if (!done) return;
    const { r, name } = done;
    closeDialog();
    const n = r.headers.get("X-Item-Count");
    toast(`Exported ${n} ${n === "1" ? "book" : "books"} to ${name}`);
    await refresh();
  };
  const check = async () => {
    const asked = fmt;
    store.set("format", fmt);
    synRow.hidden = fmt !== "biblio";
    stockRow.hidden = fmt === "homebase";
    const r = await api("POST", "/api/export/check", { batch: batchId, ids, format: fmt });
    if (asked !== fmt) return;
    const errors = r.problems.filter((p) => p.level === "error"), warnings = r.problems.filter((p) => p.level !== "error");
    const badBooks = new Set(errors.map((p) => p.id)).size, ready = r.count - badBooks;
    const list = (ps) => h("ul", { className: "problems" }, ps.slice(0, 200).map((p) => h("li", {},
      h("button", { className: "link", onclick: () => { closeDialog(); openDrawer(p.id); } }, p.title), ` ${p.text}`)));
    const clashes = [...new Set(r.problems.filter((p) => p.kind === "clash").map((p) => p.id))];
    const fix = clashes.length > 0 && h("p", {}, h("button", { onclick: async () => {
      await api("POST", "/api/items/bulk", { ids: clashes, action: "newid" });
      await refresh();
      await check();
    } }, `Give ${clashes.length === 1 ? "1 book a new ID" : `${clashes.length} books new IDs`}`));
    const checked = fmt === "homebase" && h("p", { className: "soft" }, r.inventory
      ? `Compared with the HomeBase inventory loaded on ${new Date(r.inventory.at * 1000).toLocaleDateString([], { dateStyle: "long" })}.`
      : "Not compared with HomeBase. Load your inventory from the sidebar to check for item IDs already in use.");
    report.replaceChildren(h("p", {}, EXPORT_HELP[fmt]), checked || "", fix || "",
      ...(errors.length ? [h("h3", { className: "bad" }, `${badBooks} of ${r.count} cannot be exported yet`), list(errors)] : []),
      ...(warnings.length ? [h("h3", { className: "warn" }, "Worth checking"), list(warnings)] : []),
      ...(!r.problems.length ? [h("p", {}, `${r.count} ready to export.`)] : []));
    actions.replaceChildren(h("button", { onclick: closeDialog }, "Cancel"),
      errors.length && ready ? h("button", { className: "primary", onclick: () => save(true) }, `Export the ${ready} without errors`) : "",
      !errors.length ? h("button", { className: "primary", onclick: () => save(false) }, `Export ${r.count}`) : "");
  };
  showDialog(h("h2", {}, ids ? `Export ${ids.length} selected` : "Export this batch"),
    ...Object.entries(app.formats).map(([k, name]) => h("label", { className: "choice" },
      h("input", { type: "radio", name: "fmt", value: k, checked: k === fmt, onchange: () => { fmt = k; check(); } }), h("span", {}, name))),
    synRow, stockRow, photoRow || "", report, actions);
  await check();
};

$("open-settings").onclick = () => {
  const s = app.settings, order = s.sources.map((x) => ({ ...x })), keys = {}, list = h("div");
  const drawSources = () => list.replaceChildren(...order.map((src, n) => {
    const info = app.sources[src.id], state = s.keys[src.id];
    const move = (d) => { [order[n], order[n + d]] = [order[n + d], order[n]]; drawSources(); };
    return h("div", { className: "source" },
      h("input", { type: "checkbox", checked: src.on, "aria-label": `Use ${info.name}`, onchange: (e) => { src.on = e.target.checked; } }),
      h("div", {}, h("b", {}, info.name), h("p", { className: "soft" }, info.about, " ",
        h("a", { href: info.url, target: "_blank", rel: "noreferrer" }, info.needs_key ? "Get a key" : "About this source"))),
      h("div", { className: "move" }, h("button", { disabled: n === 0, "aria-label": `Move ${info.name} up`, onclick: () => move(-1) }, "↑"), " ",
        h("button", { disabled: n === order.length - 1, "aria-label": `Move ${info.name} down`, onclick: () => move(1) }, "↓")),
      info.needs_key && h("div", { className: "key" },
        state === "environment" ? h("span", { className: "soft" }, "The key comes from an environment variable.")
          : [h("input", { type: "password", autocomplete: "off", "aria-label": `${info.name} API key`, value: keys[src.id] ?? "",
            placeholder: state ? "Key saved. Type to replace it." : "No key, so this source is skipped",
            oninput: (e) => { if (e.target.value) keys[src.id] = e.target.value; else delete keys[src.id]; } }),
          state && h("button", { onclick: async () => { s.keys = (await api("PUT", "/api/settings", { keys: { [src.id]: "" } })).keys; delete keys[src.id]; drawSources(); } }, "Remove key")]));
  }));
  drawSources();
  const flip = h("input", { type: "checkbox", checked: s.author_last_first });
  const prefix = h("input", { value: s.sku_prefix }), next = h("input", { type: "number", min: 1, value: s.sku_next }), width = h("input", { type: "number", min: 1, max: 12, value: s.sku_width });
  showDialog(h("h2", {}, "Sources and settings"),
    h("p", { className: "soft" }, "When sources disagree, the one nearest the top wins. You can still pick another value for each book."), list,
    h("h3", {}, "Item IDs"),
    h("p", { className: "soft" }, "Keep a prefix that HomeBase does not already use. Importing an ID that exists there could change that listing."),
    h("div", { className: "fields" }, h("label", {}, "Prefix", prefix), h("label", {}, "Next number", next), h("label", {}, "Digits", width)),
    h("label", { className: "choice" }, flip, h("span", {}, "Write authors as Surname, First name")),
    h("div", { className: "actions" }, h("button", { onclick: closeDialog }, "Cancel"),
      h("button", { className: "primary", onclick: async () => {
        await api("PUT", "/api/settings", { sources: order, keys, sku_prefix: prefix.value, sku_next: Number(next.value) || 1,
          sku_width: Number(width.value) || 6, author_last_first: flip.checked });
        closeDialog();
        await refresh();
        toast("Settings saved.");
      } }, "Save settings")));
};

$("open-defaults").onclick = () => {
  const draft = { fields: { ...app.settings.defaults } };
  const wide = (k) => k === "description" || k === "notes";
  showDialog(h("h2", {}, "Defaults for new books"),
    h("p", { className: "soft" }, "Every book you add starts with these values, and you can change them on each book. When a lookup finds a binding or language, that is used instead. Books already in a batch keep their values."),
    h("div", { className: "fields" }, Object.keys(draft.fields).map((k) =>
      h("label", { className: wide(k) ? "wide" : "" }, LABELS[k], input(draft, k)))),
    h("div", { className: "actions" }, h("button", { onclick: closeDialog }, "Cancel"),
      h("button", { className: "primary", onclick: async () => {
        await api("PUT", "/api/settings", { defaults: draft.fields });
        closeDialog();
        await refresh();
        toast("Defaults saved.");
      } }, "Save defaults")));
};

/* ---- wiring ---- */
$("new-batch").onclick = () => newBatch().then(() => { $("scan-box").focus(); });
$("batch-name").onchange = async (e) => { await api("PATCH", `/api/batches/${batchId}`, { name: e.target.value }); await refresh(); };
$("delete-batch").onclick = () => {
  const b = app.batches.find((x) => x.id === batchId);
  confirmDialog(`Delete “${b.name}”?`, `This removes ${b.count} ${b.count === 1 ? "book" : "books"} and everything you entered for them, including scanned photos. Files you exported are not affected.`,
    "Delete batch", async () => { await api("DELETE", `/api/batches/${batchId}`); batchId = undefined; closeDrawer(); $("rows").replaceChildren(); await refresh(); });
};
$("all").onchange = (e) => {
  picked.clear();
  if (e.target.checked) items.forEach((i) => picked.add(i.id));
  document.querySelectorAll("#rows tr").forEach((tr) => { tr.querySelector("input").checked = e.target.checked; });
  drawBulk();
};
$("bulk-field").append(...Object.entries(LABELS).map(([k, v]) => h("option", { value: k }, v)));
$("bulk-field").onchange = bulkValue;
$("bulk").onsubmit = (e) => {
  e.preventDefault();
  bulk("set", { fields: { [$("bulk-field").value]: $("bulk-value-slot").firstChild.value } });
};
$("bulk").onclick = (e) => {
  const act = e.target.dataset?.act;
  if (act === "delete") confirmDialog(`Remove ${picked.size} from this batch?`, "Everything you entered for them is lost, including scanned photos.", "Remove", () => bulk("delete"));
  else if (act === "describe") describeSelected();
  else if (act) bulk(act);
};
const size = $("cover-size");
size.value = store.get("cover-size") || "small";
const setSize = () => { $("rows").className = `size-${size.value}`; store.set("cover-size", size.value); };
size.onchange = setSize;
setSize();
document.addEventListener("keydown", (e) => { if (e.key === "Escape" && !document.querySelector("dialog[open]")) closeDrawer(); });
window.addEventListener("unhandledrejection", (e) => { if (e.reason instanceof Error) e.preventDefault(); });

refresh().then(bulkValue);
