/* Paste into the browser console of a built page (or run it with a browser tool).
   Returns layout defects: clipped text, wires through nodes, unrouted wires, hidden labels. */
(() => {
  const out = [], box = e => e.getBoundingClientRect();
  const hit = (a, b, p = 0) => a.left < b.right - p && a.right > b.left + p && a.top < b.bottom - p && a.bottom > b.top + p;
  const inside = (pt, poly) => { let c = false; for (let i = 0, j = poly.length - 1; i < poly.length; j = i++) { const [a, b] = [poly[i], poly[j]]; if ((a[1] > pt[1]) !== (b[1] > pt[1]) && pt[0] < (b[0] - a[0]) * (pt[1] - a[1]) / (b[1] - a[1]) + a[0]) c = !c; } return c; };
  const polyOf = sil => { const r = box(sil); return sil.querySelector(".o").getAttribute("d").replace(/[MZ]/g, "").split("L").map(p => { const [x, y] = p.trim().split(" ").map(Number); return [x + r.left, y + r.top]; }); };
  document.querySelectorAll(".canvas .nd, #topo .actor, .seqhead .actor").forEach(n => {
    const c = n.querySelector(".c"), s = n.querySelector(".sil"); if (!c || !s || !box(n).width) return;
    const poly = polyOf(s), w = document.createTreeWalker(c, NodeFilter.SHOW_TEXT); let t;
    while ((t = w.nextNode())) { const g = document.createRange(); g.selectNodeContents(t); for (const r of g.getClientRects()) { if ([[r.left, r.top + 3], [r.right, r.top + 3], [r.left, r.bottom - 3], [r.right, r.bottom - 3]].some(p => !inside(p, poly))) { out.push("clipped text: " + t.data.slice(0, 40)); break; } } }
  });
  document.querySelectorAll(".canvas").forEach(cv => {
    if (!box(cv).width) return; const nodes = [...cv.querySelectorAll(".nd:not(.group), .actor")], id = cv.id, seen = new Set();
    const rects = nodes.map(n => [n.dataset.id, box(n)]);
    cv.querySelectorAll(".edge .l").forEach(p => { const m = p.getScreenCTM(), L = p.getTotalLength(), e = p.parentNode.dataset.eid; for (let i = 14; i < L - 14; i += 5) { const q = p.getPointAtLength(i).matrixTransform(m); for (const [n, r] of rects) if (q.x > r.left + 4 && q.x < r.right - 4 && q.y > r.top + 4 && q.y < r.bottom - 4 && !seen.has(e + n)) { seen.add(e + n); out.push(`${id}: wire ${e} crosses ${n}`); } } });
    const labs = [...cv.querySelectorAll(".elabel")].map(l => [l.textContent, box(l)]);
    labs.forEach(([t, r], i) => { rects.forEach(([n, q]) => { if (hit(r, q, id === "topoCanvas" ? 14 : 1)) out.push(`${id}: label "${t}" covers ${n}`); }); labs.slice(i + 1).forEach(([u, q]) => { if (hit(r, q, 1)) out.push(`${id}: labels "${t}" and "${u}" overlap`); }); cv.querySelectorAll(".bandhead, .zh b").forEach(h => { if (hit(r, box(h), 1)) out.push(`${id}: label "${t}" covers heading`); }); if (r.left < box(cv).left || r.right > box(cv).right) out.push(`${id}: label "${t}" leaves the canvas`); });
    rects.forEach(([n, r], i) => rects.slice(i + 1).forEach(([k, q]) => { if (hit(r, q, 1)) out.push(`${id}: ${n} and ${k} overlap`); }));
  });
  const bd = +document.querySelector("#blockCanvas").dataset.expect, fd = STUDY_PACK.flowDiagram.edges.length, b2 = document.querySelectorAll("#blockCanvas .edge").length, f2 = document.querySelectorAll("#flowCanvas .edge").length;
  if (b2 !== bd) out.push(`block diagram drew ${b2} of ${bd} connections`); if (f2 !== fd) out.push(`flow drew ${f2} of ${fd} edges`);
  document.querySelectorAll("#doc *, .topbar *").forEach(e => { if (e.childNodes.length && [...e.childNodes].some(n => n.nodeType === 3 && n.data.trim()) && box(e).width && parseFloat(getComputedStyle(e).fontSize) < 12) out.push("text under 12px: " + e.textContent.slice(0, 30)); });
  if (document.documentElement.scrollWidth > innerWidth) out.push("page scrolls sideways");
  return { defects: out.length, list: [...new Set(out)] };
})()
