const search = document.querySelector('dialog.search');
const query = search.querySelector('input');
const hits = search.querySelector('.hits');
let engine;

const open = async () => {
  search.showModal();
  query.focus();
  if (engine) return;
  try {
    // Written by `pagefind` after the build, so the bundler must not try to resolve it.
    const path = '/pagefind/pagefind.js';
    engine = await import(/* @vite-ignore */ path);
    if (query.value) run();
  } catch {
    hits.textContent = 'Search is available on the built site, not in the dev server.';
  }
};

const run = async () => {
  const found = await engine?.debouncedSearch(query.value, {}, 150);
  if (!found) return;
  const pages = await Promise.all(found.results.slice(0, 8).map((r) => r.data()));
  hits.replaceChildren(...pages.map((page) => {
    const link = document.createElement('a');
    link.href = page.sub_results?.[0]?.url ?? page.url;
    const title = document.createElement('b');
    title.textContent = page.meta.title;
    const text = document.createElement('span');
    text.innerHTML = page.excerpt; // pagefind's own markup: escaped text plus <mark>
    link.append(title, text);
    return link;
  }));
  if (!pages.length && query.value) hits.textContent = 'I’m sorry. I can’t find that.';
};
document.querySelector('.search-open').addEventListener('click', open);
query.addEventListener('input', run);
hits.addEventListener('click', (e) => { if (e.target.closest('a')) search.close(); });
addEventListener('keydown', (e) => {
  if ((e.key === '/' && !/INPUT|TEXTAREA|SELECT/.test(document.activeElement.tagName)) || (e.key === 'k' && (e.ctrlKey || e.metaKey))) { e.preventDefault(); if (!search.open) open(); }
});

const light = document.querySelector('dialog.light');
for (const button of document.querySelectorAll('.zoom')) button.addEventListener('click', () => {
  const from = button.querySelector('img'), to = light.querySelector('img');
  to.src = from.src; to.alt = from.alt; to.className = from.className;
  light.showModal();
});

for (const block of document.querySelectorAll('.prose pre')) {
  const wrap = document.createElement('div'); wrap.className = 'code';
  const copy = document.createElement('button'); copy.type = 'button'; copy.textContent = 'Copy';
  copy.addEventListener('click', async () => {
    try { await navigator.clipboard.writeText(block.innerText.trimEnd()); copy.textContent = 'Copied'; } catch { copy.textContent = 'Select and copy'; }
    setTimeout(() => { copy.textContent = 'Copy'; }, 1600);
  });
  block.replaceWith(wrap); wrap.append(block, copy);
}

const boxes = [...document.querySelectorAll('[data-step]')];
if (boxes.length) {
  const key = `steps:${location.pathname}`;
  const done = new Set(JSON.parse(localStorage.getItem(key) ?? '[]'));
  const meter = document.querySelector('.progress');
  const show = () => {
    for (const b of boxes) b.closest('.step').classList.toggle('is-done', b.checked);
    const n = boxes.filter((b) => b.checked).length;
    if (meter) { meter.hidden = false; meter.querySelector('span').textContent = `${n} of ${boxes.length} steps done`; meter.querySelector('i').style.width = `${(n / boxes.length) * 100}%`; }
  };
  for (const b of boxes) {
    b.checked = done.has(b.dataset.step);
    b.addEventListener('change', () => { localStorage.setItem(key, JSON.stringify(boxes.filter((x) => x.checked).map((x) => x.dataset.step))); show(); });
  }
  show();
}

const toc = [...document.querySelectorAll('.toc a')];
if (toc.length) {
  const heads = toc.map((a) => document.getElementById(decodeURIComponent(a.hash.slice(1))));
  const mark = () => {
    let at = 0;
    heads.forEach((h, i) => { if (h && h.getBoundingClientRect().top < 140) at = i; });
    toc.forEach((a, i) => (i === at ? a.setAttribute('aria-current', 'true') : a.removeAttribute('aria-current')));
  };
  addEventListener('scroll', mark, { passive: true });
  mark();
}
