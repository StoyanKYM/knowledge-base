// Full-text search dialog (Ctrl+K / ⌘K / "/").
// Loads content/search.json on first open and searches titles, section headings and note text in the browser.
// A result opens the note directly at the section where the search words were found (e.g. #/networking/15-network-security#15.3).

const modal = document.getElementById("search-modal");
const panel = modal.querySelector(".search-panel");
const input = document.getElementById("search-input");
const list = document.getElementById("search-results");

let docs = null;
let results = [];
let selected = 0;
let lastFocus = null;

const escapeHtml = (s) => String(s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
const escapeRe = (s) => s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");

async function loadDocs() {
  if (docs) return docs;
  const res = await fetch("content/search.json", { cache: "no-cache" });
  docs = (await res.json()).map((d) => {
    const sections = d.sections.map((s) => ({ ...s, _h: s.h.toLowerCase(), _t: s.t.toLowerCase() }));
    return {
      ...d,
      sections,
      _title: String(d.title).toLowerCase(),
      _text: sections.map((s) => `${s._h} ${s._t}`).join(" "),
    };
  });
  return docs;
}

// Highlights the search words. The text is split around the matches first and every piece is
// escaped separately, so a search for "lt" or "amp" can't break HTML entities like &lt; / &amp;.
function highlight(text, terms) {
  const re = new RegExp(`(${terms.map(escapeRe).join("|")})`, "gi");
  return String(text)
    .split(re)
    .map((part, i) => (i % 2 ? `<mark>${escapeHtml(part)}</mark>` : escapeHtml(part)))
    .join("");
}

function snippet(text, terms) {
  const lower = text.toLowerCase();
  let pos = -1;
  for (const t of terms) {
    const i = lower.indexOf(t);
    if (i !== -1 && (pos === -1 || i < pos)) pos = i;
  }
  if (pos === -1) return text.length > 160 ? text.slice(0, 160) + "…" : text;
  const start = Math.max(0, pos - 50);
  return (start > 0 ? "…" : "") + text.slice(start, start + 160) + (start + 160 < text.length ? "…" : "");
}

// The section that matches the search best: words in the heading count most, then words in the text.
function bestSection(doc, terms) {
  let best = null;
  let bestScore = 0;
  for (const s of doc.sections) {
    let score = 0;
    for (const t of terms) {
      if (s._h.includes(t)) score += 5;
      if (s._t.includes(t)) score += 1;
    }
    if (score > bestScore) { best = s; bestScore = score; }
  }
  return best;
}

function search(query) {
  const terms = query.toLowerCase().split(/\s+/).filter(Boolean);
  if (!terms.length) return [];
  const out = [];
  for (const doc of docs) {
    let score = 0;
    let ok = true;
    for (const t of terms) {
      const inTitle = doc._title.includes(t);
      const inText = doc._text.includes(t);
      if (!inTitle && !inText) { ok = false; break; }
      if (inTitle) score += doc._title.startsWith(t) ? 15 : 10;
      if (inText) score += Math.min(doc._text.split(t).length - 1, 10);
    }
    if (!ok) continue;
    const section = bestSection(doc, terms);
    const href = `#/${doc.id}` + (section?.a ? `#${section.a}` : "");
    out.push({ doc, score, terms, section, href });
  }
  return out.sort((a, b) => b.score - a.score).slice(0, 30);
}

function render() {
  const q = input.value.trim();
  results = [];
  selected = 0;
  if (!q) {
    list.innerHTML = `<li class="sr-empty">Type to search across all notes — titles, terms and text.</li>`;
    updateActive();
    return;
  }
  results = search(q);
  if (!results.length) {
    list.innerHTML = `<li class="sr-empty">No results for “${escapeHtml(q)}”</li>`;
    updateActive();
    return;
  }
  list.innerHTML = results
    .map(({ doc, terms, section, href }, i) => {
      const text = section ? section.t : doc.sections.map((s) => s.t).join(" ");
      return `
      <li id="sr-${i}" role="option" aria-selected="${i === selected}" class="${i === selected ? "selected" : ""}" data-i="${i}">
        <a href="${escapeHtml(href)}" tabindex="-1">
          <div class="sr-path">${escapeHtml(doc.path)}</div>
          <div class="sr-title">${highlight(doc.title, terms)}</div>
          ${section?.h ? `<div class="sr-section">§ ${highlight(section.h, terms)}</div>` : ""}
          <div class="sr-snippet">${highlight(snippet(text, terms), terms)}</div>
        </a>
      </li>`;
    })
    .join("");
  updateActive();
}

// Screen readers: tell which result is highlighted while focus stays in the input.
function updateActive() {
  input.setAttribute("aria-expanded", String(results.length > 0));
  if (results.length) input.setAttribute("aria-activedescendant", `sr-${selected}`);
  else input.removeAttribute("aria-activedescendant");
}

function select(i) {
  const items = list.querySelectorAll("li[data-i]");
  if (!items.length) return;
  selected = (i + items.length) % items.length;
  items.forEach((li, j) => {
    li.classList.toggle("selected", j === selected);
    li.setAttribute("aria-selected", String(j === selected));
  });
  items[selected].scrollIntoView({ block: "nearest" });
  updateActive();
}

export async function openSearch() {
  if (!modal.hidden) return;
  lastFocus = document.activeElement;
  modal.hidden = false;
  document.body.style.overflow = "hidden";
  input.focus();
  input.select();
  try {
    await loadDocs();
    render();
  } catch {
    list.innerHTML = `<li class="sr-empty">Search index not found. Run <code>python scripts/build_index.py</code>.</li>`;
  }
}

export function closeSearch() {
  if (modal.hidden) return;
  modal.hidden = true;
  document.body.style.overflow = "";
  lastFocus?.focus?.({ preventScroll: true });
}

function go(r) {
  if (!r) return;
  closeSearch();
  location.hash = r.href;
}

export function initSearch() {
  input.addEventListener("input", () => docs && render());
  input.addEventListener("keydown", (e) => {
    if (e.key === "ArrowDown") { e.preventDefault(); select(selected + 1); }
    else if (e.key === "ArrowUp") { e.preventDefault(); select(selected - 1); }
    else if (e.key === "Enter") { e.preventDefault(); go(results[selected]); }
  });
  list.addEventListener("click", (e) => {
    const li = e.target.closest("li[data-i]");
    if (!li) return;
    e.preventDefault();
    go(results[+li.dataset.i]);
  });
  modal.addEventListener("click", (e) => { if (e.target.closest("[data-close-search]")) closeSearch(); });
  document.querySelectorAll("[data-open-search]").forEach((b) => b.addEventListener("click", openSearch));

  // Focus trap: while the dialog is open, Tab stays inside it (results are picked with ↑ ↓ Enter).
  panel.addEventListener("keydown", (e) => {
    if (e.key !== "Tab") return;
    e.preventDefault();
    input.focus();
  });

  document.addEventListener("keydown", (e) => {
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") {
      e.preventDefault();
      modal.hidden ? openSearch() : closeSearch();
    } else if (e.key === "/" && modal.hidden && !/^(INPUT|TEXTAREA|SELECT)$/.test(document.activeElement?.tagName)) {
      e.preventDefault();
      openSearch();
    } else if (e.key === "Escape") {
      closeSearch();
    }
  });
}
