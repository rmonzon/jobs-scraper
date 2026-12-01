// remote-data.js (written by `python3 remote.py`) sets window.__JT_REMOTE.
const DATA = window.__JT_REMOTE || {
  missing: true, companies: [], keywords: [], total_jobs: 0, new_count: 0,
  scanned: 0, boards: 0, update_ok: false,
  update_errors: ["dashboard/remote-data.js not found: run python3 remote.py"],
};
const $ = (id) => document.getElementById(id);
const TOKEN = DATA.logo_token;
const COLORS = ["#6f9bff","#8b6fff","#ff6f91","#ffa14a","#34d399","#22b8cf","#e879f9"];
const esc = (s) => String(s ?? "").replace(/[&<>"]/g, c => ({ "&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;" }[c]));
const LS_VIEW = "jt_remote_view";  // { sort, newOnly }
function lsGet(k, def) { try { const v = JSON.parse(localStorage.getItem(k)); return v ?? def; } catch { return def; } }
function lsSet(k, v) { try { localStorage.setItem(k, JSON.stringify(v)); } catch {} }

// ---- Header, stats, banner ---------------------------------------------------
function fmtUpdated(iso) {
  const d = new Date(iso);
  return isNaN(d.getTime()) ? (iso || "") : d.toLocaleString(undefined,
    { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" });
}
if (DATA.generated_at) $("upd").textContent = "Updated " + fmtUpdated(DATA.generated_at);
(function () {
  const s = $("updStatus");
  s.className = "upd-status " + (DATA.update_ok ? "ok" : "warn");
  s.textContent = DATA.update_ok ? "✓" : "!";
  const errs = DATA.update_errors || [];
  s.title = DATA.update_ok
    ? "Last scan completed" + (errs.length ? " (" + errs.join("; ") + ")" : "")
    : "Last scan had problems:\n" + (errs.join("\n") || "see logs");
  s.hidden = false;
})();
$("stNew").textContent = DATA.new_count;
$("stTotal").textContent = DATA.total_jobs;
$("stCos").textContent = DATA.companies.length;
const BS = DATA.board_stats || null;
$("stBoards").textContent = BS ? BS.loaded : 0;
if (BS) $("stBoards").title = `${BS.loaded} of ${BS.known} known boards loaded on their last check`;
if (DATA.keywords && DATA.keywords.length) {
  $("sub").textContent = "Remote, US-based roles from every company hiring on Ashby · titles matching "
    + DATA.keywords.join(", ");
}

const banner = $("banner");
if (DATA.missing) {
  banner.classList.add("none");
  $("bannerTxt").textContent = "No remote feed yet: run python3 remote.py";
} else if (DATA.new_count > 0) {
  banner.classList.add("has");
  $("bannerTxt").textContent = DATA.new_count + (DATA.new_count === 1 ? " new remote role" : " new remote roles") + " found today";
} else {
  banner.classList.add("none");
  $("bannerTxt").textContent = "No new remote roles since the last scan";
}

// ---- Logos (same scheme as the main dashboard) ----------------------------------
function colorFor(name) {
  let h = 0; for (const ch of name) h = (h*31 + ch.charCodeAt(0)) >>> 0;
  return COLORS[h % COLORS.length];
}
function iniHtml(name) {
  return `<span class="ini" style="background:${colorFor(name)}">${esc(name.slice(0,2).toUpperCase())}</span>`;
}
function logoFail(img) { img.parentNode.innerHTML = iniHtml(img.getAttribute("data-co") || "?"); }
function logoHtml(name, domain) {
  if (TOKEN && domain) {
    const src = `https://img.logo.dev/${encodeURIComponent(domain)}?token=${encodeURIComponent(TOKEN)}&size=72&format=png&retina=true`;
    return `<span class="logo"><img src="${src}" alt="" data-co="${esc(name)}" loading="lazy" onerror="logoFail(this)"></span>`;
  }
  return `<span class="logo">${iniHtml(name)}</span>`;
}

// ---- Role classification (from the title; Ashby has no structured level) -------
const EMPLOYMENT = { PartTime: "Part-time", Intern: "Internship", Contract: "Contract", Temporary: "Temporary" };

// "Design Engineer" is engineering; "Product Designer (UI/UX)" is design.
function roleOf(title) {
  if (/\b(?:engineer(?:ing)?|developer|architect|programmer|swe|sde)\b/i.test(title)) return "eng";
  if (/\bdesign(?:er)?\b/i.test(title)) return "design";
  return "other";
}
// First match wins, so "Staff Engineering Manager" is a manager and
// "Senior Staff Engineer" is staff.
const LEVELS = [
  ["lead", /\b(?:lead|manager|head of|director|vp)\b/i],
  ["staff", /\b(?:staff|principal|distinguished|fellow)\b/i],
  ["senior", /\b(?:senior|sr\.?)(?=\s|,|$)/i],
  ["entry", /\b(?:junior|jr\.?|entry[- ]level|new grad(?:uate)?|graduate|intern(?:ship)?|associate|apprentice)(?=\s|,|$)/i],
];
function levelOf(title) {
  for (const [level, re] of LEVELS) if (re.test(title)) return level;
  return "mid";
}
// ---- Salary ---------------------------------------------------------------------
// [min, max] per year in USD for filtering/sorting; null when there's no salary
// or it isn't in USD (other currencies are shown but never converted).
const PER_YEAR = { year: 1, month: 12, week: 52, day: 260, hour: 2080 };
function annualUsd(s) {
  if (!s || s.currency !== "USD") return null;
  const f = PER_YEAR[s.interval] || 1;
  return [s.min * f, s.max * f];
}
function money(v, currency) {
  const sym = currency === "USD" ? "$" : currency === "CAD" ? "CA$" : "";
  const n = v >= 1000 ? (v >= 100000 || v % 1000 === 0 ? Math.round(v / 1000) : (v / 1000).toFixed(1)) + "K" : String(v);
  return sym ? sym + n : `${n} ${currency}`;
}
const PER_LABEL = { hour: "/hr", month: "/mo", week: "/wk", day: "/day" };
function salaryHtml(j) {
  const s = j.salary;
  if (!s) return "";
  const range = s.min === s.max ? money(s.min, s.currency)
    : `${money(s.min, s.currency)}–${money(s.max, s.currency)}`;
  const tip = [];
  if (s.tiers) tip.push(...s.tiers.map(t => (t.title ? t.title + ": " : "") + t.summary));
  if (s.source === "description") tip.push("Read from the job description; check the posting for details.");
  if (s.bonus) tip.push("Bonus offered.");
  const extra = [s.equity ? "+ equity" : "", s.tiers ? `${s.tiers.length} location ranges` : ""].filter(Boolean).join(" · ");
  return `<span class="chip salary-chip${s.source === "description" ? " desc" : ""}"${tip.length ? ` title="${esc(tip.join("\n"))}"` : ""}>${esc(range + (PER_LABEL[s.interval] || ""))}</span>`
    + (extra ? `<div class="salary-extra">${esc(extra)}</div>` : "");
}

const DAY_MS = 86400000;
function ageDays(iso) {
  const t = Date.parse(iso || "");
  return isNaN(t) ? Infinity : (Date.now() - t) / DAY_MS;
}
// Classify once up front; the filters run on every keystroke.
for (const c of DATA.companies) for (const j of c.jobs) {
  j._role = roleOf(j.title); j._level = levelOf(j.title); j._age = ageDays(j.published);
  j._pay = annualUsd(j.salary);
}

// ---- Keywords (browser-local narrowing, same semantics as the main page) -------
// The scan only kept titles matching its keywords, so these can only narrow:
// a new keyword matches roles that also matched one of the scan's keywords.
const LS_KEYWORDS = "jt_remote_keywords";   // absent = use the scan's keywords
const scanKeywords = () => uniqueKeywords(DATA.keywords || []);
function uniqueKeywords(list) {
  const seen = new Set(), out = [];
  for (const item of list) {
    const v = String(item ?? "").trim();
    if (v && !seen.has(v.toLowerCase())) { seen.add(v.toLowerCase()); out.push(v); }
  }
  return out;
}
function keywordOverride() {
  const v = lsGet(LS_KEYWORDS, null);
  return Array.isArray(v) ? uniqueKeywords(v) : null;
}
const effectiveKeywords = () => keywordOverride() ?? scanKeywords();
function keywordRegex(keywords) {
  if (!keywords.length) return null;
  const alts = keywords.map(k => k.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")).join("|");
  return new RegExp(`\\b(?:${alts})\\b`, "i");
}
function setKeywords(list) {
  const next = uniqueKeywords(list), base = scanKeywords();
  const same = next.length === base.length
    && next.every((k, i) => k.toLowerCase() === base[i].toLowerCase());
  if (same) { try { localStorage.removeItem(LS_KEYWORDS); } catch {} }
  else lsSet(LS_KEYWORDS, next);
  renderKeywordTags();
  render();
}
function renderKeywordTags() {
  const box = $("keywordTags"), input = $("keywordInput");
  box.querySelectorAll(".keyword-tag").forEach(el => el.remove());
  for (const tag of effectiveKeywords()) {
    const el = document.createElement("span");
    el.className = "keyword-tag";
    const label = document.createElement("span");
    label.textContent = tag;
    const x = document.createElement("button");
    x.type = "button"; x.className = "keyword-tag-remove"; x.textContent = "×";
    x.title = x.ariaLabel = `Remove ${tag}`;
    x.addEventListener("click", () =>
      setKeywords(effectiveKeywords().filter(k => k.toLowerCase() !== tag.toLowerCase())));
    el.append(label, x);
    box.insertBefore(el, input);
  }
  $("keywordReset").hidden = keywordOverride() === null;
}
function addKeywords(raw) {
  const adds = String(raw || "").split(/[\n,;]+/).map(t => t.trim()).filter(Boolean);
  $("keywordInput").value = "";
  if (adds.length) setKeywords([...effectiveKeywords(), ...adds]);
}
$("keywordInput").addEventListener("keydown", (e) => {
  const input = $("keywordInput");
  if (e.key === "Enter" || e.key === "," || e.key === ";") {
    e.preventDefault(); addKeywords(input.value);
  } else if (e.key === "Backspace" && input.value === "") {
    const cur = effectiveKeywords();
    if (cur.length) { e.preventDefault(); setKeywords(cur.slice(0, -1)); }
  }
});
$("keywordInput").addEventListener("blur", () => {
  if ($("keywordInput").value.trim()) addKeywords($("keywordInput").value);
});
$("keywordReset").addEventListener("click", () => {
  try { localStorage.removeItem(LS_KEYWORDS); } catch {}
  renderKeywordTags(); render();
});

// ---- Rendering ------------------------------------------------------------------
// Companies are open by default; "Collapse all" flips the default, and
// clicking a header toggles just that company (an exception to the default).
let allOpen = true;
const flipped = new Set();
const isOpen = (slug) => allOpen !== flipped.has(slug);
let newOnly = false;
let visibleSlugs = [];

function locHtml(j) {
  const all = [j.location, ...(j.other_locations || [])].filter(Boolean);
  if (!all.length) return "";
  const more = all.length > 1 ? ` +${all.length - 1}` : "";
  return `<span class="chip location-chip" title="${esc(all.join(" · "))}">${esc(all[0])}${more}</span>`;
}

function jobHtml(j) {
  const emp = EMPLOYMENT[j.employment];
  const meta = [j.department, emp].filter(Boolean).map(esc).join(" · ");
  return `<div class="rrow${j.isNew ? " new" : ""}">
    <div class="r-role"><div class="title" title="${esc(j.title)}">${esc(j.title)}</div>${meta ? `<div class="co">${meta}</div>` : ""}</div>
    <div class="r-status">${j.isNew ? `<span class="badge">NEW</span>` : ""}</div>
    <div class="r-pay">${salaryHtml(j)}</div>
    <div class="r-loc">${locHtml(j)}</div>
    <div class="r-upd upd">${esc(j.updated || "—")}</div>
    ${j.url ? `<a class="view" href="${esc(j.url)}" target="_blank" rel="noopener">View →</a>` : "<span></span>"}
  </div>`;
}

function groupHtml(c, jobs) {
  const open = isOpen(c.slug);
  const fresh = jobs.filter(j => j.isNew).length;
  const of = jobs.length < c.jobs.length ? ` of ${c.jobs.length}` : "";
  return `<section class="cogroup${fresh ? " has-new" : ""}">
    <button class="cohead" type="button" data-slug="${esc(c.slug)}" aria-expanded="${open}">
      ${logoHtml(c.name, c.domain)}
      <span class="coname">${esc(c.name)}</span>
      <span class="coct">${jobs.length}${of} ${c.jobs.length === 1 ? "role" : "roles"}</span>
      ${c.size_label ? `<span class="chip sizechip ${esc(c.size)}" title="Company size from ${esc(c.size_source || "People Data Labs")}">${esc(c.size_label)}</span>` : ""}
      ${fresh ? `<span class="badge">${fresh} NEW</span>` : ""}
      <svg class="tracked-caret${open ? " open" : ""}" width="10" height="10" viewBox="0 0 12 12" fill="none"><path d="M2 4l4 4 4-4" stroke="currentColor" stroke-width="1.5" stroke-linecap="round"></path></svg>
    </button>
    ${open ? `<div class="corows">${jobs.map(jobHtml).join("")}
      <a class="coboard" href="${esc(c.board_url)}" target="_blank" rel="noopener">All ${esc(c.name)} openings on Ashby →</a></div>` : ""}
  </section>`;
}

const latest = (c) => c.jobs.reduce((m, j) => (j.published > m ? j.published : m), "");
const topPay = (jobs) => Math.max(0, ...jobs.map(j => (j._pay ? j._pay[1] : 0)));
const SORTS = {
  salary: (a, b) => topPay(b.shown) - topPay(a.shown) || a.c.name.localeCompare(b.c.name),
  roles: (a, b) => b.shown.length - a.shown.length || a.c.name.localeCompare(b.c.name),
  recent: (a, b) => latest(b.c).localeCompare(latest(a.c)),
  name: (a, b) => a.c.name.localeCompare(b.c.name),
};

const filterValues = () => ({ role: $("fRole").value, level: $("fLevel").value,
  posted: $("fPosted").value, size: $("fSize").value, salary: $("fSalary").value });

function render() {
  const q = $("search").value.trim().toLowerCase();
  const { role, level, posted, size, salary } = filterValues();
  const maxAge = posted ? Number(posted) : Infinity;
  // "listed": any salary (any currency); a number: USD yearly max reaches it.
  const minPay = salary && salary !== "listed" ? Number(salary) : 0;
  const kwRe = keywordRegex(effectiveKeywords());
  const groups = [];
  let shownJobs = 0;
  for (const c of DATA.companies) {
    if (size && (c.size || "unknown") !== size) continue;
    const coHit = q && c.name.toLowerCase().includes(q);
    const shown = c.jobs.filter(j =>
      (!newOnly || j.isNew) &&
      (!role || j._role === role) &&
      (!level || j._level === level) &&
      j._age <= maxAge &&
      (!salary || (salary === "listed" ? !!j.salary : !!j._pay && j._pay[1] >= minPay)) &&
      (!kwRe || kwRe.test(j.title)) &&
      (!q || coHit || [j.title, j.department, j.location, ...(j.other_locations || [])]
        .join(" ").toLowerCase().includes(q)));
    if (shown.length) { groups.push({ c, shown }); shownJobs += shown.length; }
  }
  groups.sort(SORTS[$("sort").value] || SORTS.roles);
  visibleSlugs = groups.map(g => g.c.slug);
  $("groups").innerHTML = groups.map(g => groupHtml(g.c, g.shown)).join("");
  $("bannerCt").textContent = `${shownJobs} of ${DATA.total_jobs} roles · `
    + `${groups.length} ${groups.length === 1 ? "company" : "companies"}`;

  // One button toggles every visible company: "Collapse all" while any is open.
  const anyOpen = visibleSlugs.some(isOpen);
  const fold = $("foldAll");
  fold.textContent = anyOpen ? "Collapse all" : "Expand all";
  fold.setAttribute("aria-pressed", String(!anyOpen));
  fold.hidden = !groups.length;

  const filtered = !!(role || level || posted || size || salary || newOnly || keywordOverride() !== null);
  $("clearFilters").hidden = !(role || level || posted || size || salary || newOnly);
  const empty = $("empty");
  empty.style.display = groups.length ? "none" : "block";
  empty.textContent = DATA.missing ? "Run python3 remote.py to scan Ashby boards."
    : filtered ? "No roles match these filters." : "No roles match your search.";
}

$("groups").addEventListener("click", (e) => {
  const head = e.target.closest(".cohead");
  if (!head) return;
  const slug = head.dataset.slug;
  flipped.has(slug) ? flipped.delete(slug) : flipped.add(slug);
  render();
});
$("foldAll").addEventListener("click", () => {
  allOpen = !visibleSlugs.some(isOpen);
  flipped.clear();
  saveView(); render();
});
$("search").addEventListener("input", render);
function saveView() {
  lsSet(LS_VIEW, { sort: $("sort").value, newOnly, allOpen, ...filterValues() });
}
for (const id of ["sort", "fRole", "fLevel", "fPosted", "fSize", "fSalary"]) {
  $(id).addEventListener("change", () => { saveView(); render(); });
}
function setNewOnly(v) {
  newOnly = v;
  $("newOnly").classList.toggle("on", v);
  $("newOnly").setAttribute("aria-pressed", String(v));
}
$("newOnly").addEventListener("click", () => { setNewOnly(!newOnly); saveView(); render(); });
$("clearFilters").addEventListener("click", () => {
  for (const id of ["fRole", "fLevel", "fPosted", "fSize", "fSalary"]) $(id).value = "";
  setNewOnly(false);
  saveView(); render();
});

// Restore the last view; ignore values that are no longer valid options.
{
  const v = lsGet(LS_VIEW, {}) || {};
  if (SORTS[v.sort]) $("sort").value = v.sort;
  for (const [id, key] of [["fRole", "role"], ["fLevel", "level"], ["fPosted", "posted"], ["fSize", "size"], ["fSalary", "salary"]]) {
    const sel = $(id);
    if ([...sel.options].some(o => o.value === v[key])) sel.value = v[key];
  }
  setNewOnly(!!v.newOnly);
  allOpen = v.allOpen !== false;
}
renderKeywordTags();

// Company-size filter: show how many companies fall in each bucket. Until at
// least one size is known, the filter can't do anything, so disable it and say
// why instead of offering a dropdown where everything is "unknown".
(function () {
  const ss = DATA.size_stats || {};
  const known = (ss.startup || 0) + (ss.mid || 0) + (ss.large || 0);
  const sel = $("fSize");
  if (!known) {
    sel.value = "";
    sel.disabled = true;
    sel.options[0].textContent = "Company size: not set up";
    const note = $("sizeNote");
    note.innerHTML = `Company sizes haven't been imported yet. <a href="https://github.com/rmonzon/jobs-scraper#company-size-optional" target="_blank" rel="noopener">Setup steps →</a>`;
    note.hidden = false;
    return;
  }
  const counts = { startup: ss.startup, mid: ss.mid, large: ss.large,
    unknown: (ss.unknown || 0) + (ss.unchecked || 0) };
  for (const opt of sel.options) {
    if (opt.value && counts[opt.value] != null) opt.textContent += ` · ${counts[opt.value]}`;
  }
  sel.title = "Sizes from People Data Labs' free company dataset"
    + (ss.imported ? ` (imported ${ss.imported})` : "")
    + (ss.unchecked ? `; ${ss.unchecked} newer companies not checked yet` : "")
    + ". Fast-growing startups may show an older, smaller size.";
})();

// ---- Board health: how every Ashby board fared, with retry ----------------------
const fmtN = (n) => Number(n || 0).toLocaleString();
function renderBoards() {
  if (!BS) return;
  const failed = Object.entries(BS.failed || {});
  const missing = BS.not_found || [];
  const parts = [
    `<b>${fmtN(BS.loaded)}</b> loaded`,
    `<b>${fmtN(BS.with_roles)}</b> with matching roles`,
    `<b>${fmtN(missing.length)}</b> not found`,
    `<b class="${failed.length ? "warn" : ""}">${fmtN(failed.length)}</b> failed`,
  ];
  if (BS.unchecked) parts.push(`<b>${fmtN(BS.unchecked)}</b> not checked yet`);
  $("boardsSum").innerHTML = parts.join(" · ");

  const rf = $("retryFailed"), rm = $("recheckMissing");
  rf.hidden = !failed.length; rf.textContent = `Retry ${failed.length} failed`;
  rm.hidden = !missing.length; rm.textContent = `Recheck ${missing.length} not found`;

  const board = (s) => `<a href="https://jobs.ashbyhq.com/${encodeURIComponent(s)}" target="_blank" rel="noopener">${esc(s)}</a>`;
  let html = "";
  if (failed.length) {
    html += `<h3>Failed to load <span>network errors, rate limits or server errors; usually fine on retry</span></h3>
      <div class="boards-fail">${failed.map(([s, f]) =>
        `<div>${board(s)}</div><div class="mono">${esc(f.checked)}</div><div class="err">${esc(f.error)}</div>`).join("")}</div>`;
  }
  if (missing.length) {
    html += `<h3>Not found <span>the board returns 404: renamed, closed, or not a real board. Rechecked automatically after a week.</span></h3>
      <p class="boards-list">${missing.map(board).join(", ")}</p>`;
  }
  if ((BS.unnamed || []).length) {
    html += `<h3>Name lookup failed <span>shown under a name guessed from the slug; retried every run</span></h3>
      <p class="boards-list">${BS.unnamed.map(board).join(", ")}</p>`;
  }
  if (BS.unchecked) {
    html += `<h3>Not checked yet <span>${fmtN(BS.unchecked)} newly discovered boards are scanned on the next full refresh</span></h3>`;
  }
  $("boardsDetail").innerHTML = html || `<p class="boards-list">Every board loaded on its last check.</p>`;
  $("boards").hidden = false;
}
$("boardsToggle").addEventListener("click", () => {
  const d = $("boardsDetail"), open = d.hidden;
  d.hidden = !open;
  $("boardsToggle").setAttribute("aria-expanded", String(open));
  $("boardsToggle").textContent = open ? "Hide details" : "Details";
});

// POST a scan to serve.py and reload when it finishes. On a static host
// (GitHub Pages, file://) there's no backend: `onNoServer` decides what to do.
async function runScan(query, setLabel, onNoServer) {
  if (!location.protocol.startsWith("http")) { onNoServer(); return false; }
  try {
    const r = await fetch("/api/refresh-remote" + query, { method: "POST" });
    if (r.status === 404 || r.status === 405) { onNoServer(); return false; }
    if (r.status === 409) { setLabel("Already running"); return false; }
    if (!r.ok) throw new Error(r.status);
  } catch {
    setLabel("Failed — see the server log");
    return false;
  }
  location.reload();
  return true;
}

function retryButton(btn, retry, cli) {
  btn.addEventListener("click", async () => {
    if (btn.disabled) return;
    const label = btn.textContent;
    btn.disabled = true; btn.textContent = "Retrying…"; $("boardsMsg").textContent = "";
    const done = await runScan(`?retry=${retry}`, (t) => { $("boardsMsg").textContent = t; },
      () => { $("boardsMsg").textContent = `Needs the local server. Run: python3 remote.py ${cli}`; });
    if (!done) { btn.disabled = false; btn.textContent = label; }
  });
}
retryButton($("retryFailed"), "failed", "--retry-failed");
retryButton($("recheckMissing"), "missing", "--recheck-missing");

// Refresh: via serve.py it re-scans every board (under a minute); on a
// static host it just reloads the latest published page.
$("refresh").addEventListener("click", async () => {
  const b = $("refresh");
  if (b.classList.contains("busy")) return;
  b.classList.add("busy"); $("refreshLabel").textContent = "Scanning boards…";
  const done = await runScan("", (t) => { $("refreshLabel").textContent = t; }, () => location.reload());
  if (!done) b.classList.remove("busy");
});

renderBoards();

render();
