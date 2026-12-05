/* Tiny SVG line/bar/pie charts for query results. No dependencies; colours come from CSS tokens. */
(function () {
  "use strict";

  const SVG_NS = "http://www.w3.org/2000/svg";
  const W = 640, H = 260, M = { top: 16, right: 16, bottom: 44, left: 60 };
  const compact = new Intl.NumberFormat("en-IN", { notation: "compact", maximumFractionDigits: 1 });

  function el(name, attrs, parent) {
    const node = document.createElementNS(SVG_NS, name);
    for (const [k, v] of Object.entries(attrs || {})) node.setAttribute(k, String(v));
    if (parent) parent.appendChild(node);
    return node;
  }

  function label(value) {
    const text = String(value ?? "");
    // ISO dates read better as "9 Nov"
    const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(text);
    if (m) {
      const d = new Date(Number(m[1]), Number(m[2]) - 1, Number(m[3]));
      return d.toLocaleDateString("en-IN", { day: "numeric", month: "short" });
    }
    return text.length > 12 ? text.slice(0, 11) + "…" : text;
  }

  function niceMax(v) {
    if (v <= 0) return 1;
    const p = Math.pow(10, Math.floor(Math.log10(v)));
    for (const step of [1, 2, 2.5, 5, 10]) if (step * p >= v) return step * p;
    return 10 * p;
  }

  /**
   * Render a chart into `container`.
   * spec: {type: "line"|"bar", x: column, y: [columns]}; columns: names; rows: arrays.
   * Returns false if the data can't be charted.
   */
  // Share of a whole: up to 7 slices plus "Other". Needs one positive numeric column.
  function renderPie(container, spec, columns, rows) {
    const xi = columns.indexOf(spec.x), yi = columns.indexOf((spec.y || [])[0]);
    if (xi < 0 || yi < 0 || rows.length < 2) return false;
    let parts = rows.map((r) => [label(r[xi]), Number(r[yi])]).filter(([, v]) => Number.isFinite(v) && v > 0);
    if (parts.length < 2) return false;
    parts.sort((a, b) => b[1] - a[1]);
    if (parts.length > 8) {
      const rest = parts.slice(7).reduce((sum, [, v]) => sum + v, 0);
      parts = parts.slice(0, 7).concat([["Other", rest]]);
    }
    const total = parts.reduce((sum, [, v]) => sum + v, 0);
    const cx = 130, cy = 130, r = 110;
    const svg = el("svg", { viewBox: `0 0 ${W} ${H}`, role: "img",
      "aria-label": `pie chart of ${spec.y[0]} by ${spec.x}` });
    let angle = -Math.PI / 2;
    parts.forEach(([name, v], i) => {
      const share = v / total, end = angle + share * 2 * Math.PI;
      const large = share > 0.5 ? 1 : 0;
      const p = (a) => `${cx + r * Math.cos(a)},${cy + r * Math.sin(a)}`;
      const d = share >= 0.9999
        ? `M ${cx - r},${cy} a ${r},${r} 0 1,0 ${2 * r},0 a ${r},${r} 0 1,0 ${-2 * r},0`
        : `M ${cx},${cy} L ${p(angle)} A ${r},${r} 0 ${large},1 ${p(end)} Z`;
      const slice = el("path", { d, class: `slice slice-${i}` }, svg);
      el("title", {}, slice).textContent = `${name}: ${v.toLocaleString("en-IN")} (${(share * 100).toFixed(1)}%)`;
      const ly = 28 + i * 27;
      el("rect", { x: 290, y: ly - 11, width: 12, height: 12, rx: 3, class: `slice-${i}` }, svg);
      el("text", { x: 310, y: ly, class: "axis-label pie-label" }, svg)
        .textContent = `${name} · ${(share * 100).toFixed(1)}%`;
      angle = end;
    });
    container.appendChild(svg);
    return true;
  }

  function render(container, spec, columns, rows) {
    if (spec.type === "pie") return renderPie(container, spec, columns, rows);
    const xi = columns.indexOf(spec.x);
    let yis = (spec.y || []).map((c) => columns.indexOf(c)).filter((i) => i >= 0).slice(0, 2);
    if (xi < 0 || !yis.length || rows.length < 2) return false;
    const data = rows.slice(0, 60);
    // Two series on one axis only work at similar scales (orders ~1,000 vs revenue ~10 lakh
    // would make one invisible), so keep only series within 20x of the largest.
    const seriesMax = yis.map((i) => Math.max(0, ...data.map((r) => Math.abs(Number(r[i]) || 0))));
    const top = Math.max(...seriesMax);
    yis = yis.filter((_, s) => seriesMax[s] * 20 >= top);
    const values = data.flatMap((r) => yis.map((i) => Number(r[i]))).filter(Number.isFinite);
    if (!values.length) return false;

    const minV = Math.min(0, ...values);
    const maxV = niceMax(Math.max(...values));
    const plotW = W - M.left - M.right, plotH = H - M.top - M.bottom;
    const y = (v) => M.top + plotH - ((v - minV) / (maxV - minV)) * plotH;
    const band = plotW / data.length;
    const xc = (i) => M.left + band * i + band / 2;

    const svg = el("svg", { viewBox: `0 0 ${W} ${H}`, role: "img",
      "aria-label": `${spec.type} chart of ${spec.y.join(", ")} by ${spec.x}` });

    for (let t = 0; t <= 4; t++) {
      const v = minV + ((maxV - minV) * t) / 4;
      el("line", { x1: M.left, x2: W - M.right, y1: y(v), y2: y(v), class: "grid" }, svg);
      el("text", { x: M.left - 8, y: y(v) + 4, "text-anchor": "end", class: "axis-label" }, svg)
        .textContent = compact.format(v);
    }

    const every = Math.max(1, Math.ceil(data.length / 8));
    data.forEach((r, i) => {
      if (i % every !== 0 && i !== data.length - 1) return;
      el("text", { x: xc(i), y: H - M.bottom + 18, "text-anchor": "middle", class: "axis-label" }, svg)
        .textContent = label(r[xi]);
    });

    yis.forEach((yi, s) => {
      const cls = `series-${s}`;
      if (spec.type === "line") {
        const pts = data.map((r, i) => [xc(i), Number(r[yi])]).filter(([, v]) => Number.isFinite(v));
        el("polyline", { points: pts.map(([px, v]) => `${px},${y(v)}`).join(" "), class: `line ${cls}` }, svg);
        pts.forEach(([px, v], i) => {
          const dot = el("circle", { cx: px, cy: y(v), r: 3.5, class: cls }, svg);
          el("title", {}, dot).textContent = `${label(data[i][xi])}: ${v.toLocaleString("en-IN")}`;
        });
      } else {
        const groupW = Math.min(band * 0.75, 64);
        const barW = groupW / yis.length;
        data.forEach((r, i) => {
          const v = Number(r[yi]);
          if (!Number.isFinite(v)) return;
          const top = y(Math.max(v, 0)), bottom = y(Math.min(v, 0));
          const bar = el("rect", { x: xc(i) - groupW / 2 + s * barW, y: top, width: Math.max(barW - 2, 1),
            height: Math.max(bottom - top, 1), rx: 3, class: cls }, svg);
          el("title", {}, bar).textContent = `${label(r[xi])}: ${v.toLocaleString("en-IN")}`;
        });
      }
    });

    container.appendChild(svg);
    if (yis.length > 1) {
      const legend = document.createElement("div");
      legend.className = "legend";
      yis.forEach((yi, s) => {
        const item = document.createElement("span");
        const swatch = document.createElement("span");
        swatch.className = `legend-swatch series-${s}`;
        item.append(swatch, columns[yi].replace(/_/g, " "));
        legend.appendChild(item);
      });
      container.appendChild(legend);
    }
    return true;
  }

  window.PizzaChart = { render };
})();
