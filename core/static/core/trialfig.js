/* Trial figures: the bar figure a thesis prints and the per-MST line chart, drawn with Chart.js.
 Load after Chart.js and charts.js; the trial page calls gtTrialFig.mount(data, els).

 Mapping, the same in both charts: colour = factor A level (Okabe-Ito blue, orange, bluish green, vermillion;
 more than 4 levels: one blue in lightness steps), style = factor B level (bars: solid, hatched, open, dotted;
 lines: solid, dashed, dotted, dash-dot, with a point shape as a second cue). A factor-B-only panel is drawn in
 neutral ink. Bars are mean ± SE with lowercase DMRT letters above the error-bar tip; no gridlines, only the
 y axis line with ticks, the unit in the axis title, no value pill. "Unduh gambar" re-renders the figure white,
 in a serif, about 10 pt at 8 cm a panel, panels side by side, as a 300 dpi PNG. */
(function () {
  if (!window.Chart || !window.gtCharts) return;
  const G = window.gtCharts, T = G.token;

  const OKABE = [T("--trial-1", "#0072B2"), T("--trial-2", "#E69F00"), T("--trial-3", "#009E73"), T("--trial-4", "#D55E00")];
  const NEUTRAL = T("--trial-ink", "#3d4542");
  const DASH = [[], [8, 4], [2, 3], [10, 3, 2, 3]];
  const SHAPE = ["circle", "triangle", "rect", "rectRot"];
  const PRINT = { dpi: 300, panelPx: 945, ratio: 0.78, font: '"Times New Roman", Times, serif', pt: 42, line: 3 };

  function hexToRgb(h) { const n = parseInt(h.replace("#", ""), 16); return [n >> 16 & 255, n >> 8 & 255, n & 255]; }
  function mix(a, b, t) { const x = hexToRgb(a), y = hexToRgb(b); return "#" + x.map((v, i) => Math.round(v + (y[i] - v) * t).toString(16).padStart(2, "0")).join(""); }
  /* Colour of factor A level i of n. */
  function hue(i, n) {
    if (i == null) return NEUTRAL;
    if (n <= 4) return OKABE[i % 4];
    return mix("#a9cbe6", "#003a5c", n === 1 ? 1 : i / (n - 1));
  }
  /* Bar fill for style index b (factor B level): solid, hatched, open, dotted. Patterns survive black-and-white print. */
  function fill(ctx, color, b, scale) {
    if (b == null || b % 4 === 0) return color;
    const s = Math.round(8 * (scale || 1)), c = document.createElement("canvas"); c.width = c.height = s;
    const g = c.getContext("2d");
    g.fillStyle = "#ffffff"; g.fillRect(0, 0, s, s);
    g.strokeStyle = color; g.fillStyle = color; g.lineWidth = Math.max(1.5, s / 5);
    if (b % 4 === 1) { g.beginPath(); g.moveTo(-1, s + 1); g.lineTo(s + 1, -1); g.moveTo(-s / 2, s / 2); g.lineTo(s / 2, -s / 2); g.moveTo(s / 2, s * 1.5); g.lineTo(s * 1.5, s / 2); g.stroke(); }
    else if (b % 4 === 3) { g.beginPath(); g.arc(s / 2, s / 2, s / 6, 0, Math.PI * 2); g.fill(); }
    else return "#ffffff"; // open bar: white with a coloured border
    return ctx.createPattern(c, "repeat");
  }
  /* Round an axis maximum up to 1, 1.2, 1.5, 2, 2.5, 3, 4, 5, 6, 8 or 10 × a power of ten. */
  const nice = (v) => {
    if (!(v > 0)) return 1;
    const m = 10 ** Math.floor(Math.log10(v)), f = v / m;
    return [1, 1.2, 1.5, 2, 2.5, 3, 4, 5, 6, 8, 10].find((x) => f <= x + 1e-9) * m;
  };

  /* Shared y maximum of a round's panels: room for the error bar and its letter. */
  function yMax(fig) {
    const tops = fig.panels.flatMap((p) => p.bars.map((b) => (b.mean || 0) + (b.se || 0)));
    return nice(Math.max(...tops, 0) * 1.14);
  }

  /* Error bars, letters and, on a grouped panel, the factor B label under each bar. */
  const decor = {
    id: "trialDecor",
    afterDatasetsDraw(chart, _a, o) {
      const g = chart.ctx, y = chart.scales.y, sz = o.font.size;
      g.save();
      chart.data.datasets.forEach((ds, di) => {
        chart.getDatasetMeta(di).data.forEach((el, i) => {
          const bar = ds.bars[i];
          if (!bar || bar.mean == null) return;
          let tip = el.y;
          if (bar.se) {
            const hi = y.getPixelForValue(bar.mean + bar.se), lo = y.getPixelForValue(Math.max(0, bar.mean - bar.se));
            const w = Math.min(o.cap, el.width / 4);
            g.strokeStyle = o.ink; g.lineWidth = o.line;
            g.beginPath(); g.moveTo(el.x, lo); g.lineTo(el.x, hi); g.moveTo(el.x - w, hi); g.lineTo(el.x + w, hi); g.stroke();
            tip = Math.min(tip, hi);
          }
          if (bar.letter) {
            g.fillStyle = o.ink; g.font = `${o.letterWeight} ${sz}px ${o.font.family}`; g.textAlign = "center"; g.textBaseline = "bottom";
            g.fillText(bar.letter, el.x, tip - sz * 0.3);
          }
          if (o.grouped) {
            g.fillStyle = o.ink; g.font = `400 ${Math.round(sz * 0.86)}px ${o.font.family}`; g.textAlign = "center"; g.textBaseline = "top";
            g.fillText(bar.label, el.x, chart.chartArea.bottom + sz * 0.35);
          }
        });
      });
      g.restore();
    },
  };

  /* Chart.js config for one panel. o: {print, ymax, axis, showY, ink} */
  function barConfig(fig, panel, nA, o) {
    const print = !!o.print, sz = print ? PRINT.pt : 13, font = { family: print ? PRINT.font : T("--font-sans", "sans-serif"), size: sz };
    const line = print ? PRINT.line : 1.5, ink = print ? "#000000" : T("--ink", "#000000");
    let labels, datasets;
    if (panel.kind === "grouped") {
      labels = panel.groups;
      const nB = Math.max(...panel.bars.map((b) => b.b)) + 1;
      datasets = Array.from({ length: nB }, (_, j) => {
        const bars = labels.map((_, i) => panel.bars.find((b) => b.a === i && b.b === j));
        return { data: bars.map((b) => (b ? b.mean : null)), bars,
                 backgroundColor: (c) => { const b = bars[c.dataIndex]; return b ? fill(c.chart.ctx, hue(b.a, nA), j, print ? 4 : 1) : null; },
                 borderColor: bars.map((b) => (b ? hue(b.a, nA) : null)) };
      });
    } else {
      labels = panel.bars.map((b) => b.label);
      const bars = panel.bars;
      datasets = [{ data: bars.map((b) => b.mean), bars,
                    backgroundColor: (c) => { const b = bars[c.dataIndex]; return fill(c.chart.ctx, b.a == null ? NEUTRAL : hue(b.a, nA), b.b, print ? 4 : 1); },
                    borderColor: bars.map((b) => (b.a == null ? NEUTRAL : hue(b.a, nA))) }];
    }
    datasets.forEach((d) => Object.assign(d, { borderWidth: line, borderRadius: 0, borderSkipped: false,
      categoryPercentage: panel.kind === "grouped" ? 0.8 : 0.62, barPercentage: panel.kind === "grouped" ? 0.92 : 1,
      maxBarThickness: print ? 190 : 64 }));
    const axisLine = { display: true, color: ink, width: line };
    return {
      type: "bar",
      data: { labels, datasets },
      options: {
        responsive: !print, maintainAspectRatio: false, animation: print ? false : undefined, devicePixelRatio: print ? 1 : undefined,
        layout: { padding: { top: sz * 0.6, right: sz * 0.6, left: print ? sz * 0.3 : 0, bottom: print ? sz * 0.3 : 0 } },
        scales: {
          y: { min: 0, max: o.ymax, border: axisLine,
               grid: { drawOnChartArea: false, drawTicks: true, tickLength: print ? 14 : 5, color: ink, lineWidth: line },
               ticks: { display: o.showY !== false, color: ink, font, padding: print ? 8 : 4, maxTicksLimit: 6, callback: (v) => G.num(v, 1) },
               title: { display: o.showY !== false, text: o.axis, color: ink, font } },
          x: { border: axisLine, grid: { display: false },
               ticks: { color: ink, font, padding: panel.kind === "grouped" ? sz * 1.6 : (print ? 8 : 4), maxRotation: 0, autoSkip: false },
               title: { display: !!panel.title, text: panel.title, color: ink, font, padding: { top: print ? 10 : 4 } } },
        },
        plugins: {
          legend: { display: false },
          tooltip: print ? { enabled: false } : { displayColors: false,
            callbacks: { title: (it) => { const b = it[0].dataset.bars[it[0].dataIndex]; return panel.kind === "grouped" ? panel.groups[b.a] + " · " + b.label : b.label; },
                         label: (c) => { const b = c.dataset.bars[c.dataIndex]; return b.mean == null ? "-" : G.num(b.mean, 2) + (b.se != null ? " ± " + G.num(b.se, 2) + " SE" : "") + " (n " + b.n + ")" + (b.letter ? " · " + b.letter : ""); } } },
          trialDecor: { font, ink, line, cap: print ? 22 : 8, grouped: panel.kind === "grouped", letterWeight: print ? 400 : 600 },
        },
      },
      plugins: [decor],
    };
  }

  function lineConfig(s, o) {
    const print = !!o.print, sz = print ? PRINT.pt : 12, font = { family: print ? PRINT.font : T("--font-sans", "sans-serif"), size: sz };
    const ink = print ? "#000000" : T("--ink", "#000000"), lw = print ? PRINT.line : 1.5, nA = s.factors.length ? s.factors[0].levels.length : s.datasets.length;
    // A line has no bar length to keep honest: the axis starts at a round number under the data so close lines
    // spread apart (zero when the data come near it).
    const all = s.datasets.flatMap((d) => d.data).filter((v) => v != null);
    const top = Math.max(...all, 0), bottom = Math.min(...all, 0 + top);
    const hi = nice(top * 1.05), step = nice((hi - bottom) / 5) / 2;
    const lo = bottom > (hi - bottom) ? Math.floor(bottom / step) * step : 0;
    const axisLine = { display: true, color: ink, width: lw };
    return {
      type: "line",
      data: { labels: s.labels.map(String), datasets: s.datasets.map((d) => {
        const c = hue(d.a, nA), b = d.b == null ? 0 : d.b;
        return { label: d.label, data: d.data, spanGaps: true, tension: 0, borderColor: c, backgroundColor: c,
                 borderWidth: print ? PRINT.line * 1.2 : 2.5, borderDash: (DASH[b % 4] || []).map((v) => v * (print ? 3 : 1)),
                 pointStyle: SHAPE[b % 4], pointRadius: print ? 12 : 4, pointHoverRadius: 6, pointBorderWidth: print ? 3 : 1.5,
                 pointBackgroundColor: c, pointBorderColor: print ? c : T("--surface-raised", "#fff"), hidden: d.hidden };
      }) },
      options: {
        responsive: !print, maintainAspectRatio: false, animation: print ? false : undefined, devicePixelRatio: print ? 1 : undefined,
        interaction: { mode: "index", intersect: false }, layout: { padding: { top: sz * 0.6, right: sz } },
        scales: {
          y: { min: lo, max: hi, border: axisLine, grid: { drawOnChartArea: false, drawTicks: true, tickLength: print ? 14 : 5, color: ink, lineWidth: lw },
               ticks: { color: ink, font, maxTicksLimit: 6, callback: (v) => G.num(v, 1) }, title: { display: true, text: s.axis, color: ink, font } },
          x: { offset: true, border: axisLine, grid: { display: false }, ticks: { color: ink, font, maxRotation: 0 },
               title: { display: true, text: o.mstLabel, color: ink, font } },
        },
        plugins: {
          legend: print ? { display: true, position: "bottom", labels: { color: ink, font, usePointStyle: true, pointStyleWidth: sz * 2.2, boxHeight: sz * 0.5, padding: sz } } : { display: false },
          tooltip: print ? { enabled: false } : { usePointStyle: true, filter: (c) => c.parsed.y != null, itemSort: (x, y) => y.parsed.y - x.parsed.y,
            callbacks: { title: (it) => s.labels[it[0].dataIndex] + " MST · " + s.hst[it[0].dataIndex] + " HST",
                         label: (c) => c.dataset.label + "  " + G.num(c.parsed.y, 2) + (s.unit ? " " + s.unit : "") } },
        },
      },
    };
  }

  /* --- 300 dpi PNG ------------------------------------------------------------------------------------- */
  const CRC = (() => { const t = new Uint32Array(256); for (let n = 0; n < 256; n++) { let c = n; for (let k = 0; k < 8; k++) c = c & 1 ? 0xedb88320 ^ (c >>> 1) : c >>> 1; t[n] = c >>> 0; } return t; })();
  function crc32(bytes) { let c = 0xffffffff; for (const b of bytes) c = CRC[(c ^ b) & 255] ^ (c >>> 8); return (c ^ 0xffffffff) >>> 0; }
  async function pngWithDpi(canvas, dpi) {
    const blob = await new Promise((r) => canvas.toBlob(r, "image/png"));
    const src = new Uint8Array(await blob.arrayBuffer()), ppm = Math.round(dpi / 0.0254);
    const chunk = new Uint8Array(21), v = new DataView(chunk.buffer);
    v.setUint32(0, 9); chunk.set([112, 72, 89, 115], 4); v.setUint32(8, ppm); v.setUint32(12, ppm); chunk[16] = 1;
    v.setUint32(17, crc32(chunk.subarray(4, 17)));
    const out = new Uint8Array(src.length + 21);
    out.set(src.subarray(0, 33)); out.set(chunk, 33); out.set(src.subarray(33), 54); // after the signature and IHDR
    return new Blob([out], { type: "image/png" });
  }
  function save(blob, name) {
    const a = document.createElement("a"); a.href = URL.createObjectURL(blob); a.download = name;
    document.body.append(a); a.click(); a.remove(); setTimeout(() => URL.revokeObjectURL(a.href), 2000);
  }
  /* Render configs off screen at print size, side by side on white, and download. */
  async function exportPanels(configs, widths, name) {
    const stage = document.createElement("div");
    stage.style.cssText = "position:fixed;left:-20000px;top:0;";
    document.body.append(stage);
    const h = Math.round(PRINT.panelPx * PRINT.ratio), canvases = [], made = [];
    try {
      for (let i = 0; i < configs.length; i++) {
        const c = document.createElement("canvas"); c.width = widths[i]; c.height = h; c.style.width = widths[i] + "px"; c.style.height = h + "px";
        stage.append(c);
        made.push(new Chart(c, configs[i]));
        canvases.push(c);
      }
      const out = document.createElement("canvas"); out.width = widths.reduce((a, b) => a + b, 0); out.height = h;
      const g = out.getContext("2d"); g.fillStyle = "#ffffff"; g.fillRect(0, 0, out.width, out.height);
      let x = 0; canvases.forEach((c, i) => { g.drawImage(c, x, 0); x += widths[i]; });
      save(await pngWithDpi(out, PRINT.dpi), name);
    } finally { made.forEach((c) => c.destroy()); stage.remove(); }
  }

  /* --- page ---------------------------------------------------------------------------------------------- */
  function mount(s, el) {
    const nA = s.factors.length ? s.factors[0].levels.length : s.datasets.length;
    let current = s.figures.length - 1, charts = [];

    function drawBars() {
      charts.forEach((c) => c.destroy()); charts = [];
      const fig = s.figures[current], ymax = yMax(fig);
      el.panels.innerHTML = "";
      el.panels.dataset.count = fig.panels.length;
      fig.panels.forEach((p, i) => {
        const f = document.createElement("figure"), box = document.createElement("div"), cv = document.createElement("canvas");
        f.className = "app-trialfig__panel"; f.style.flexGrow = String(p.bars.length + 1);
        box.className = "app-trialchart"; cv.setAttribute("role", "img");
        cv.setAttribute("aria-label", (p.title ? p.title + ": " : "") + p.bars.map((b) => b.label + " " + G.num(b.mean, 2) + (b.letter ? " " + b.letter : "")).join(", "));
        box.append(cv); f.append(box); el.panels.append(f);
        charts.push(new Chart(cv, barConfig(fig, p, nA, { ymax, axis: s.axis, showY: true })));
      });
      el.note.textContent = fig.note;
      el.note.hidden = !fig.note;
      el.picker.querySelectorAll("button").forEach((b, i) => b.setAttribute("aria-pressed", String(i === current)));
      if (el.key) el.key.hidden = fig.layout !== "grouped";
    }

    // MST picker: one chip per round with this variable, the latest selected.
    s.figures.forEach((fig, i) => {
      const b = document.createElement("button");
      b.type = "button"; b.className = "app-chipbtn"; b.textContent = fig.mst + " MST";
      b.addEventListener("click", () => { current = i; drawBars(); });
      el.picker.append(b);
    });
    el.picker.hidden = s.figures.length < 2;
    drawBars();

    el.download.addEventListener("click", () => {
      const fig = s.figures[current], ymax = yMax(fig);
      const widths = fig.panels.map((p) => Math.round(PRINT.panelPx * (p.kind === "grouped" ? 1.5 : Math.max(0.7, Math.min(1.3, (p.bars.length + 1) / 4)))));
      const configs = fig.panels.map((p, i) => barConfig(fig, p, nA, { print: true, ymax, axis: s.axis, showY: i === 0 }));
      exportPanels(configs, widths, `${s.file}-${fig.mst}MST.png`);
    });

    if (!el.lines) return;
    const lc = lineConfig(s, { mstLabel: el.mstLabel });
    const line = new Chart(el.lines, lc);
    s.datasets.forEach((d, i) => {
      const b = document.createElement("button"), sw = document.createElementNS("http://www.w3.org/2000/svg", "svg");
      const c = hue(d.a, nA), st = d.b == null ? 0 : d.b;
      sw.setAttribute("width", "26"); sw.setAttribute("height", "10"); sw.setAttribute("aria-hidden", "true");
      sw.innerHTML = `<line x1="1" y1="5" x2="25" y2="5" stroke="${c}" stroke-width="2.5" stroke-dasharray="${(DASH[st % 4] || []).join(" ")}"/>` +
        (st % 4 === 1 ? `<path d="M13 1.5 L17 8.5 L9 8.5Z" fill="${c}"/>` : st % 4 === 2 ? `<rect x="9.5" y="1.5" width="7" height="7" fill="${c}"/>` : st % 4 === 3 ? `<path d="M13 0.5 L17.5 5 L13 9.5 L8.5 5Z" fill="${c}"/>` : `<circle cx="13" cy="5" r="3.8" fill="${c}"/>`);
      b.type = "button"; b.setAttribute("aria-pressed", "true"); b.title = d.title;
      const code = document.createElement("strong"); code.textContent = d.label;
      b.append(sw, code, " " + d.title);
      b.addEventListener("click", () => {
        const show = !line.isDatasetVisible(i);
        line.setDatasetVisibility(i, show); d.hidden = !show;
        b.setAttribute("aria-pressed", String(show)); line.update();
      });
      el.legend.append(b);
    });
    el.downloadLines.addEventListener("click", () => {
      const cfg = lineConfig(s, { print: true, mstLabel: el.mstLabel });
      exportPanels([cfg], [Math.round(PRINT.panelPx * 1.5)], `${s.file}-per-MST.png`);
    });
  }

  window.gtTrialFig = { mount, hue, fill, barConfig, lineConfig, pngWithDpi };
})();
