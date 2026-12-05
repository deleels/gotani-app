/* Login panel (amended): Damascus-steel strata, nothing else. Layered lines with a varied grain (slow folds,
 tight ladder bands, twisted zones, uneven layer spacing and weights). The colour sweeps along the strata
 gold → white → green-400 → gold over 12 s (gold is a login-only colour); static gold under reduced motion. */
(function () {
  const stage = document.getElementById("login-stage");
  if (!stage) return;
  const NS = "http://www.w3.org/2000/svg", W = 1000, H = 1000, STEP = 6;

  /* Smooth value noise in [-1, 1], for the grain. */
  const hash = (i, j) => { const s = Math.sin(i * 127.1 + j * 311.7) * 43758.5453; return s - Math.floor(s); };
  const fade = (t) => t * t * (3 - 2 * t);
  function noise(x, y) {
    const i = Math.floor(x), j = Math.floor(y), u = fade(x - i), v = fade(y - j);
    const a = hash(i, j), b = hash(i + 1, j), c = hash(i, j + 1), d = hash(i + 1, j + 1);
    return (a + (b - a) * u + (c - a) * v + (a - b - c + d) * u * v) * 2 - 1;
  }

  /* One layer of the steel: slow folds, a second shorter fold, twisted zones with more swing, and every so often a
     tight ladder ripple. */
  function stratum(y0) {
    let d = "";
    for (let x = -40; x <= W + 40; x += STEP) {
      const twist = 0.55 + 1.1 * Math.max(0, noise(x / 520 + 3.1, y0 / 430 + 5.7)) ** 1.5;
      const ladder = Math.max(0, Math.sin(y0 / 150 + noise(x / 400, 2.2))) ** 8;
      const y = y0 + twist * (38 * noise(x / 330, y0 / 270) + 15 * noise(x / 105 + 7, y0 / 85))
        + 6 * ladder * Math.sin(x / 7.5 + y0 / 23) + 3 * Math.sin(x / 41 + y0 / 17);
      d += (d ? "L" : "M") + x + " " + y.toFixed(1);
    }
    return d;
  }

  const svg = document.createElementNS(NS, "svg");
  svg.setAttribute("viewBox", `0 0 ${W} ${H}`);
  svg.setAttribute("preserveAspectRatio", "xMidYMid slice");
  svg.setAttribute("class", "app-strata");
  svg.setAttribute("aria-hidden", "true");
  svg.innerHTML = `<defs><linearGradient id="strata-sweep" gradientUnits="userSpaceOnUse" x1="0" y1="0" x2="2000" y2="400" spreadMethod="repeat">
    <stop offset="0" stop-color="#d9b25a"/><stop offset=".17" stop-color="#ffffff"/><stop offset=".33" stop-color="#5fbd92"/>
    <stop offset=".5" stop-color="#d9b25a"/><stop offset=".67" stop-color="#ffffff"/><stop offset=".83" stop-color="#5fbd92"/>
    <stop offset="1" stop-color="#d9b25a"/>
    <animateTransform attributeName="gradientTransform" type="translate" from="0 0" to="-1000 -200" dur="12s" repeatCount="indefinite"/>
  </linearGradient></defs>`;
  const g = document.createElementNS(NS, "g");
  g.setAttribute("fill", "none"); g.setAttribute("stroke", "url(#strata-sweep)");
  // Uneven layers, as in folded steel: packets of fine lines, a heavy line now and then, wider gaps between packets.
  for (let y = -140, i = 0; y < H + 140; i++) {
    const grain = noise(i * 0.37, 1.3), heavy = noise(i * 0.61, 4.2) > 0.55;
    const p = document.createElementNS(NS, "path");
    p.setAttribute("d", stratum(y));
    p.setAttribute("stroke-width", heavy ? "1.9" : (0.7 + 0.5 * (grain + 1) / 2).toFixed(2));
    if (!heavy) p.setAttribute("stroke-opacity", (0.5 + 0.45 * (noise(i * 0.23, 8.8) + 1) / 2).toFixed(2));
    g.append(p);
    y += 5 + 9 * (grain + 1) / 2 + (noise(i * 0.11, 6.6) > 0.6 ? 12 : 0);
  }
  svg.append(g);
  stage.prepend(svg);
  if (matchMedia("(prefers-reduced-motion: reduce)").matches && svg.pauseAnimations) svg.pauseAnimations();
})();
