/* Reading a CAS PDF in the browser (pdf.js + cas.js), shared by the portfolio check-up and the capital gains page.
 * Nothing is uploaded. Holdings are kept in localStorage (STORE) so both pages see them; "Clear" removes them.
 * holding: {id, source: "cas"|"manual", isin, code, exact, name, units, value, valueDate, cost, txns, complete} */
(() => {
  "use strict";
  const FK = window.FK;
  if (!FK) return;
  const { BASE, h, fmtDay, isoToDay } = FK;
  const STORE = "fk-portfolio-v1";
  const load = () => { try { return JSON.parse(localStorage.getItem(STORE) || "[]"); } catch { return []; } };
  const save = (holdings) => { try { localStorage.setItem(STORE, JSON.stringify(holdings)); } catch { /* private mode */ } };

  // ------------------------------------------------------------------ reading the PDF
  let pdfjs = null;
  async function pdfLib() {
    if (!pdfjs) {
      pdfjs = await import(`${BASE}static/vendor/pdfjs/pdf.min.mjs`);
      pdfjs.GlobalWorkerOptions.workerSrc = `${BASE}static/vendor/pdfjs/pdf.worker.min.mjs`;
    }
    return pdfjs;
  }

  /** The PDF's text as printed lines: items on the same baseline, left to right. */
  async function pdfLines(data, password) {
    const lib = await pdfLib();
    const task = lib.getDocument({ data, password, isEvalSupported: false });
    const doc = await task.promise;
    const lines = [];
    try {
      for (let p = 1; p <= doc.numPages; p++) {
        const page = await doc.getPage(p);
        const { items } = await page.getTextContent();
        const rows = [];
        for (const it of items) {
          if (!it.str || !it.str.trim()) continue;
          const x = it.transform[4], y = it.transform[5];
          let row = rows.find((r) => Math.abs(r.y - y) < 2.5);
          if (!row) rows.push((row = { y, parts: [] }));
          row.parts.push([x, it.str]);
        }
        rows.sort((a, b) => b.y - a.y);
        for (const r of rows) lines.push(r.parts.sort((a, b) => a[0] - b[0]).map((q) => q[1]).join(" "));
        page.cleanup();
      }
    } finally {
      await task.destroy();
    }
    return lines;
  }

  let isinPromise = null;
  const isinMap = () => (isinPromise ??= fetch(`${BASE}data/isin.json`).then((r) => r.json()));

  function initImport(el, after) {
    const file = h("input", { type: "file", accept: "application/pdf,.pdf", class: "form-control", "aria-label": "CAS PDF file" });
    const pwd = h("input", { type: "password", class: "form-control", placeholder: "PDF password", autocomplete: "off", "aria-label": "PDF password" });
    const go = h("button", { type: "button", class: "btn btn-grad" }, "Read statement");
    const msg = h("p", { class: "muted small mb-0 mt-2", "aria-live": "polite" });
    el.replaceChildren(h("div", { class: "import-row" }, file, pwd, go), msg);
    const run = async () => {
      const f = file.files[0];
      if (!f) { msg.textContent = "Choose your CAS PDF first."; return; }
      go.disabled = true; msg.textContent = "Reading your statement…";
      try {
        const lines = await pdfLines(new Uint8Array(await f.arrayBuffer()), pwd.value);
        const { holdings: found, asOf } = window.FKCas.parseCas(lines);
        if (!found.length) throw new Error("No fund holdings found in this PDF. Use the Consolidated Account Statement from CAMS or KFintech.");
        const map = await isinMap();
        const holdings = load().filter((x) => x.source !== "cas");       // a new statement replaces the last one
        for (const c of found) {
          const [code, exact] = map[c.isin] || [null, 0];
          holdings.push({ id: c.isin, source: "cas", isin: c.isin, code, exact: !!exact, name: c.name, units: c.units,
            value: c.value, valueDate: c.navDate, cost: c.cost, txns: c.txns, complete: c.complete });
        }
        save(holdings);
        pwd.value = "";
        msg.textContent = `Found ${found.length} fund${found.length === 1 ? "" : "s"}${asOf ? `, valued on ${fmtDay(isoToDay(asOf))}` : ""}.`;
        await after(holdings);
      } catch (e) {
        msg.textContent = e && e.name === "PasswordException"
          ? (e.code === 2 ? "That password didn't open the PDF. Check it and try again." : "This PDF is locked: enter the password you chose when you requested it.")
          : (e && e.message) || "Couldn't read this PDF.";
      } finally {
        go.disabled = false;
      }
    };
    go.addEventListener("click", run);
    pwd.addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); run(); } });
  }

  window.FKImport = { load, save, initImport };
})();
