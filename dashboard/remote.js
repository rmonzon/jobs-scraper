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

// ---- Rendering ------------------------------------------------------------------
const EMPLOYMENT = { PartTime: "Part-time", Intern: "Internship", Contract: "Contract", Temporary: "Temporary" };
const collapsed = new Set();   // company slugs the viewer folded this session
let newOnly = false;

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
    <div class="r-loc">${locHtml(j)}</div>
    <div class="r-upd upd">${esc(j.updated || "—")}</div>
    ${j.url ? `<a class="view" href="${esc(j.url)}" target="_blank" rel="noopener">View →</a>` : "<span></span>"}
  </div>`;
}

function groupHtml(c, jobs) {
  const open = !collapsed.has(c.slug);
  const fresh = jobs.filter(j => j.isNew).length;
  return `<section class="cogroup${fresh ? " has-new" : ""}">
    <button class="cohead" type="button" data-slug="${esc(c.slug)}" aria-expanded="${open}">
      ${logoHtml(c.name, c.domain)}
      <span class="coname">${esc(c.name)}</span>
      <span class="coct">${jobs.length} ${jobs.length === 1 ? "role" : "roles"}</span>
      ${fresh ? `<span class="badge">${fresh} NEW</span>` : ""}
      <svg class="tracked-caret${open ? " open" : ""}" width="10" height="10" viewBox="0 0 12 12" fill="none"><path d="M2 4l4 4 4-4" stroke="currentColor" stroke-width="1.5" stroke-linecap="round"></path></svg>
    </button>
    ${open ? `<div class="corows">${jobs.map(jobHtml).join("")}
      <a class="coboard" href="${esc(c.board_url)}" target="_blank" rel="noopener">All ${esc(c.name)} openings on Ashby →</a></div>` : ""}
  </section>`;
}

const latest = (c) => c.jobs.reduce((m, j) => (j.published > m ? j.published : m), "");
const SORTS = {
  roles: (a, b) => b.shown.length - a.shown.length || a.c.name.localeCompare(b.c.name),
  recent: (a, b) => latest(b.c).localeCompare(latest(a.c)),
  name: (a, b) => a.c.name.localeCompare(b.c.name),
};

function render() {
  const q = $("search").value.trim().toLowerCase();
  const groups = [];
  let shownJobs = 0;
  for (const c of DATA.companies) {
    const coHit = q && c.name.toLowerCase().includes(q);
    const shown = c.jobs.filter(j =>
      (!newOnly || j.isNew) &&
      (!q || coHit || [j.title, j.department, j.location, ...(j.other_locations || [])]
        .join(" ").toLowerCase().includes(q)));
    if (shown.length) { groups.push({ c, shown }); shownJobs += shown.length; }
  }
  groups.sort(SORTS[$("sort").value] || SORTS.roles);
  $("groups").innerHTML = groups.map(g => groupHtml(g.c, g.shown)).join("");
  $("bannerCt").textContent = `${shownJobs} of ${DATA.total_jobs} roles · ${groups.length} companies`;
  const empty = $("empty");
  empty.style.display = groups.length ? "none" : "block";
  empty.textContent = DATA.missing ? "Run python3 remote.py to scan Ashby boards."
    : newOnly ? "No new roles today." : "No roles match your search.";
}

$("groups").addEventListener("click", (e) => {
  const head = e.target.closest(".cohead");
  if (!head) return;
  const slug = head.dataset.slug;
  collapsed.has(slug) ? collapsed.delete(slug) : collapsed.add(slug);
  render();
});
$("search").addEventListener("input", render);
function saveView() { lsSet(LS_VIEW, { sort: $("sort").value, newOnly }); }
$("sort").addEventListener("change", () => { saveView(); render(); });
function setNewOnly(v) {
  newOnly = v;
  $("newOnly").classList.toggle("on", v);
  $("newOnly").setAttribute("aria-pressed", String(v));
}
$("newOnly").addEventListener("click", () => { setNewOnly(!newOnly); saveView(); render(); });

{
  const v = lsGet(LS_VIEW, {}) || {};
  if (SORTS[v.sort]) $("sort").value = v.sort;
  setNewOnly(!!v.newOnly);
}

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
