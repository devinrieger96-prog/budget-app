// Budget charts: where the money went (a Sankey), income and spending by month, net worth, and investment
// performance. Small SVGs, no chart library.
// Thin bars with rounded tops on the baseline, a 2px line, recessive grid, and a tooltip on hover or tap.
(function () {
  'use strict';
  var el = document.getElementById('chartdata');
  if (!el) return;
  var data = JSON.parse(el.textContent);
  var NS = 'http://www.w3.org/2000/svg';
  var css = getComputedStyle(document.documentElement);
  var IN = css.getPropertyValue('--series-in').trim() || '#338ced';
  var OUT = css.getPropertyValue('--series-out').trim() || '#e76624';
  var LINE = css.getPropertyValue('--accent').trim() || '#ff8a4c';
  var COST = css.getPropertyValue('--muted').trim() || '#a3aab6';
  var FAINT = css.getPropertyValue('--faint').trim() || '#6b7280';
  var SAVE = css.getPropertyValue('--series-save').trim() || '#3fbf73';
  var TILE = css.getPropertyValue('--tile').trim() || '#171a20';

  function svg(tag, attrs, parent) {
    var n = document.createElementNS(NS, tag);
    Object.keys(attrs || {}).forEach(function (k) { n.setAttribute(k, attrs[k]); });
    if (parent) parent.appendChild(n);
    return n;
  }
  function short(c) {   // axis labels: $1.2k, $15k, -$300
    var v = Math.abs(c / 100), s = data.symbol || '$', t;
    if (v >= 1e6) t = (v / 1e6).toFixed(v >= 1e7 ? 0 : 1) + 'M';
    else if (v >= 1e3) t = (v / 1e3).toFixed(v >= 1e4 ? 0 : 1) + 'k';
    else t = Math.round(v);
    return (c < 0 ? '-' : '') + s + String(t).replace('.0', '');
  }
  function nice(max) {
    if (max <= 0) return 100;
    var p = Math.pow(10, Math.floor(Math.log10(max))), m = max / p;
    return (m <= 1 ? 1 : m <= 2 ? 2 : m <= 5 ? 5 : 10) * p;
  }
  function frame(box, lo, hi, tight) {
    var w = Math.max(320, box.clientWidth), h = w < 560 ? 220 : 260;
    var pad = {l: 52, r: 10, t: 10, b: 28};
    var s = svg('svg', {viewBox: '0 0 ' + w + ' ' + h, width: w, height: h});
    box.innerHTML = '';
    box.appendChild(s);
    var top = nice(hi), bottom = lo < 0 ? -nice(-lo) : 0, steps;
    if (tight) {   // a line that doesn't need zero: fit the axis around the data, in round steps
      var raw = (hi - lo) / 4 || Math.abs(hi) / 4 || 100, p = Math.pow(10, Math.floor(Math.log10(raw))), m = raw / p;
      var step = (m <= 1 ? 1 : m <= 2 ? 2 : m <= 2.5 ? 2.5 : m <= 5 ? 5 : 10) * p;
      bottom = Math.floor(lo / step) * step; top = Math.ceil(hi / step) * step;
      if (top === bottom) top += step;
      steps = Math.round((top - bottom) / step);
    }
    var y = function (v) { return pad.t + (top - v) / (top - bottom) * (h - pad.t - pad.b); };
    var g = svg('g', {'class': 'grid'}, s), ax = svg('g', {'class': 'axis'}, s);
    var lead = top / Math.pow(10, Math.floor(Math.log10(Math.max(1, top))));
    if (!steps) steps = Math.round(lead) === 5 ? 5 : 4;
    for (var i = 0; i <= steps; i++) {
      var v = bottom + (top - bottom) * i / steps;
      svg('line', {x1: pad.l, x2: w - pad.r, y1: y(v), y2: y(v)}, g);
      var t = svg('text', {x: pad.l - 8, y: y(v) + 4, 'text-anchor': 'end'}, ax);
      t.textContent = short(v);
    }
    return {s: s, w: w, h: h, pad: pad, y: y, ax: ax};
  }
  function tip(box) {
    var t = document.createElement('div');
    t.className = 'tip'; t.hidden = true;
    box.appendChild(t);
    return t;
  }
  function show(t, x, y, html) { t.innerHTML = html; t.style.left = x + 'px'; t.style.top = y + 'px'; t.hidden = false; }
  function esc(s) { return String(s).replace(/[&<>"]/g, function (c) { return {'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;'}[c]; }); }

  function flow(box) {
    var rows = data.flow;
    var hi = Math.max.apply(null, rows.map(function (r) { return Math.max(r.income, r.spent); }).concat([1]));
    var f = frame(box, 0, hi), n = rows.length;
    var band = (f.w - f.pad.l - f.pad.r) / n, bw = Math.max(3, Math.min(18, band / 3.2)), gap = 2;
    var t = tip(box);
    rows.forEach(function (r, i) {
      var cx = f.pad.l + band * i + band / 2;
      [[r.income, IN, -1], [r.spent, OUT, 1]].forEach(function (b) {
        var y0 = f.y(0), y1 = f.y(Math.max(0, b[0])), x = b[2] < 0 ? cx - bw - gap / 2 : cx + gap / 2;
        var hgt = Math.max(0, y0 - y1);
        if (hgt > 0) {
          var rr = Math.min(4, bw / 2, hgt);
          svg('path', {d: 'M' + x + ',' + y0 + 'V' + (y1 + rr) + 'Q' + x + ',' + y1 + ' ' + (x + rr) + ',' + y1 + 'H' + (x + bw - rr) +
            'Q' + (x + bw) + ',' + y1 + ' ' + (x + bw) + ',' + (y1 + rr) + 'V' + y0 + 'Z', fill: b[1]}, f.s);
        }
      });
      var lbl = svg('text', {x: cx, y: f.h - 8, 'text-anchor': 'middle', 'class': 'lbl'}, f.ax);
      lbl.textContent = (n > 8 && f.w < 560 && i % 2) ? '' : r.label;
      var hit = svg('rect', {x: cx - band / 2, y: f.pad.t, width: band, height: f.h - f.pad.t - f.pad.b, fill: 'transparent'}, f.s);
      var on = function () {
        show(t, cx / f.w * box.clientWidth, f.y(Math.max(r.income, r.spent)) / f.h * box.clientHeight,
          '<b>' + esc(r.label) + '</b><span><i class="s-in"></i>Income ' + esc(r.fi) + '</span>' +
          '<span><i class="s-out"></i>Spending ' + esc(r.fs) + '</span><span>Difference ' + esc(r.fn) + '</span>');
      };
      hit.addEventListener('mouseenter', on); hit.addEventListener('click', on);
      hit.addEventListener('mouseleave', function () { t.hidden = true; });
    });
  }

  function networth(box) {
    var rows = data.networth;
    if (!rows.length) return;
    var vals = rows.map(function (r) { return r.value; });
    var lo = Math.min.apply(null, vals.concat([0])), hi = Math.max.apply(null, vals.concat([1]));
    var f = frame(box, lo, hi), n = rows.length;
    var x = function (i) { return f.pad.l + (n === 1 ? (f.w - f.pad.l - f.pad.r) / 2 : i * (f.w - f.pad.l - f.pad.r - 8) / (n - 1) + 4); };
    var d = rows.map(function (r, i) { return (i ? 'L' : 'M') + x(i).toFixed(1) + ',' + f.y(r.value).toFixed(1); }).join('');
    var area = d + 'L' + x(n - 1) + ',' + f.y(Math.max(lo, 0)) + 'L' + x(0) + ',' + f.y(Math.max(lo, 0)) + 'Z';
    var grad = svg('linearGradient', {id: 'nwg', x1: 0, x2: 0, y1: 0, y2: 1}, svg('defs', {}, f.s));
    svg('stop', {offset: 0, 'stop-color': LINE, 'stop-opacity': .22}, grad);
    svg('stop', {offset: 1, 'stop-color': LINE, 'stop-opacity': 0}, grad);
    svg('path', {d: area, fill: 'url(#nwg)'}, f.s);
    svg('path', {d: d, fill: 'none', stroke: LINE, 'stroke-width': 2, 'stroke-linejoin': 'round', 'stroke-linecap': 'round'}, f.s);
    rows.forEach(function (r, i) {
      var lbl = svg('text', {x: x(i), y: f.h - 8, 'text-anchor': 'middle', 'class': 'lbl'}, f.ax);
      lbl.textContent = (n > 8 && f.w < 560 && i % 2) ? '' : r.label;
    });
    var dot = svg('circle', {r: 5, fill: LINE, stroke: '#171a20', 'stroke-width': 2, visibility: 'hidden'}, f.s);
    var cross = svg('line', {y1: f.pad.t, y2: f.h - f.pad.b, stroke: '#3a3f4a', 'stroke-width': 1, visibility: 'hidden'}, f.s);
    f.s.insertBefore(cross, dot);
    var t = tip(box);
    var move = function (e) {
      var rect = f.s.getBoundingClientRect(), px = (e.clientX - rect.left) / rect.width * f.w;
      var i = Math.max(0, Math.min(n - 1, Math.round((px - x(0)) / ((x(n - 1) - x(0)) || 1) * (n - 1))));
      var r = rows[i];
      dot.setAttribute('cx', x(i)); dot.setAttribute('cy', f.y(r.value)); dot.setAttribute('visibility', 'visible');
      cross.setAttribute('x1', x(i)); cross.setAttribute('x2', x(i)); cross.setAttribute('visibility', 'visible');
      show(t, x(i) / f.w * rect.width, f.y(r.value) / f.h * rect.height, '<b>' + esc(r.label) + '</b><span>' + esc(r.f) + '</span>');
    };
    f.s.addEventListener('mousemove', move);
    f.s.addEventListener('click', move);
    f.s.addEventListener('mouseleave', function () { t.hidden = true; dot.setAttribute('visibility', 'hidden'); cross.setAttribute('visibility', 'hidden'); });
  }

  // Investments: what the accounts are worth (solid, filled) against what went in (dashed). The gap is the gain.
  function perf(box) {
    var rows = data.perf;
    if (!rows || rows.length < 2) return;
    var vals = rows.map(function (r) { return r.value; }).concat(rows.map(function (r) { return r.cost; }));
    var lo = Math.min.apply(null, vals), hi = Math.max.apply(null, vals);
    var f = frame(box, lo, hi, true), n = rows.length;
    var x = function (i) { return f.pad.l + 4 + i * (f.w - f.pad.l - f.pad.r - 8) / (n - 1); };
    var path = function (k) { return rows.map(function (r, i) { return (i ? 'L' : 'M') + x(i).toFixed(1) + ',' + f.y(r[k]).toFixed(1); }).join(''); };
    var d = path('value'), base = f.h - f.pad.b;
    var grad = svg('linearGradient', {id: 'pfg', x1: 0, x2: 0, y1: 0, y2: 1}, svg('defs', {}, f.s));
    svg('stop', {offset: 0, 'stop-color': LINE, 'stop-opacity': .22}, grad);
    svg('stop', {offset: 1, 'stop-color': LINE, 'stop-opacity': 0}, grad);
    svg('path', {d: d + 'L' + x(n - 1) + ',' + base + 'L' + x(0) + ',' + base + 'Z', fill: 'url(#pfg)'}, f.s);
    svg('path', {d: path('cost'), fill: 'none', stroke: COST, 'stroke-width': 2, 'stroke-dasharray': '5 4', 'stroke-linejoin': 'round'}, f.s);
    svg('path', {d: d, fill: 'none', stroke: LINE, 'stroke-width': 2, 'stroke-linejoin': 'round', 'stroke-linecap': 'round'}, f.s);
    var every = Math.ceil(n / (f.w < 560 ? 4 : 7));
    for (var i = 0; i < n; i += every) {
      var lbl = svg('text', {x: x(i), y: f.h - 8, 'text-anchor': i === 0 ? 'start' : 'middle', 'class': 'lbl'}, f.ax);
      lbl.textContent = rows[i].label;
    }
    var cross = svg('line', {y1: f.pad.t, y2: base, stroke: '#3a3f4a', 'stroke-width': 1, visibility: 'hidden'}, f.s);
    var dot2 = svg('circle', {r: 4, fill: COST, stroke: '#171a20', 'stroke-width': 2, visibility: 'hidden'}, f.s);
    var dot = svg('circle', {r: 5, fill: LINE, stroke: '#171a20', 'stroke-width': 2, visibility: 'hidden'}, f.s);
    var t = tip(box);
    var move = function (e) {
      var rect = f.s.getBoundingClientRect(), px = (e.clientX - rect.left) / rect.width * f.w;
      var i = Math.max(0, Math.min(n - 1, Math.round((px - x(0)) / (x(n - 1) - x(0)) * (n - 1)))), r = rows[i];
      dot.setAttribute('cx', x(i)); dot.setAttribute('cy', f.y(r.value)); dot.setAttribute('visibility', 'visible');
      dot2.setAttribute('cx', x(i)); dot2.setAttribute('cy', f.y(r.cost)); dot2.setAttribute('visibility', 'visible');
      cross.setAttribute('x1', x(i)); cross.setAttribute('x2', x(i)); cross.setAttribute('visibility', 'visible');
      show(t, x(i) / f.w * rect.width, f.y(Math.max(r.value, r.cost)) / f.h * rect.height,
        '<b>' + esc(r.label) + '</b><span><i class="s-val"></i>Worth ' + esc(r.f) + '</span>' +
        '<span><i class="s-cost"></i>Put in ' + esc(r.fc) + '</span><span>Gain ' + esc(r.fg) + '</span>');
    };
    f.s.addEventListener('mousemove', move);
    f.s.addEventListener('click', move);
    f.s.addEventListener('mouseleave', function () { t.hidden = true; [dot, dot2, cross].forEach(function (z) { z.setAttribute('visibility', 'hidden'); }); });
  }
  // Several lines over the same steps (forecast days, months of a payoff plan), with an optional warning level.
  function lines(box, labels, series, level) {
    var all = [];
    series.forEach(function (s) { all = all.concat(s.values); });
    if (!all.length) return;
    if (level != null) all.push(level);
    var lo = Math.min.apply(null, all.concat([0])), hi = Math.max.apply(null, all.concat([1]));
    var f = frame(box, lo, hi), n = labels.length;
    var x = function (i) { return f.pad.l + (n === 1 ? (f.w - f.pad.l - f.pad.r) / 2 : i * (f.w - f.pad.l - f.pad.r - 8) / (n - 1) + 4); };
    if (level != null && level !== 0) {
      svg('line', {x1: f.pad.l, x2: f.w - f.pad.r, y1: f.y(level), y2: f.y(level), stroke: OUT, 'stroke-width': 1.5, 'stroke-dasharray': '5 4'}, f.s);
    }
    if (lo < 0) svg('line', {x1: f.pad.l, x2: f.w - f.pad.r, y1: f.y(0), y2: f.y(0), stroke: '#4a505c', 'stroke-width': 1}, f.s);
    series.forEach(function (s, k) {
      var d = s.values.map(function (v, i) { return (i ? 'L' : 'M') + x(i).toFixed(1) + ',' + f.y(v).toFixed(1); }).join('');
      if (k === 0 && s.fill) {
        var base = f.y(Math.max(lo, 0));
        var grad = svg('linearGradient', {id: 'lg' + k, x1: 0, x2: 0, y1: 0, y2: 1}, svg('defs', {}, f.s));
        svg('stop', {offset: 0, 'stop-color': s.color, 'stop-opacity': .2}, grad);
        svg('stop', {offset: 1, 'stop-color': s.color, 'stop-opacity': 0}, grad);
        svg('path', {d: d + 'L' + x(s.values.length - 1) + ',' + base + 'L' + x(0) + ',' + base + 'Z', fill: 'url(#lg' + k + ')'}, f.s);
      }
      var a = {d: d, fill: 'none', stroke: s.color, 'stroke-width': 2, 'stroke-linejoin': 'round', 'stroke-linecap': 'round'};
      if (s.dash) a['stroke-dasharray'] = s.dash;
      svg('path', a, f.s);
    });
    var every = Math.max(1, Math.ceil(n / (f.w < 560 ? 5 : 8)));
    labels.forEach(function (l, i) {
      if (i % every) return;
      var t = svg('text', {x: x(i), y: f.h - 8, 'text-anchor': i === 0 ? 'start' : 'middle', 'class': 'lbl'}, f.ax);
      t.textContent = l;
    });
    var cross = svg('line', {y1: f.pad.t, y2: f.h - f.pad.b, stroke: '#3a3f4a', 'stroke-width': 1, visibility: 'hidden'}, f.s);
    var dots = series.map(function (s) { return svg('circle', {r: 4.5, fill: s.color, stroke: '#171a20', 'stroke-width': 2, visibility: 'hidden'}, f.s); });
    var t = tip(box);
    var move = function (e) {
      var rect = f.s.getBoundingClientRect(), px = (e.clientX - rect.left) / rect.width * f.w;
      var i = Math.max(0, Math.min(n - 1, Math.round((px - x(0)) / ((x(n - 1) - x(0)) || 1) * (n - 1))));
      cross.setAttribute('x1', x(i)); cross.setAttribute('x2', x(i)); cross.setAttribute('visibility', 'visible');
      var html = '<b>' + esc(labels[i]) + '</b>', top = f.h;
      series.forEach(function (s, k) {
        var v = s.values[Math.min(i, s.values.length - 1)];
        if (i >= s.values.length) v = s.end != null ? s.end : v;
        dots[k].setAttribute('cx', x(i)); dots[k].setAttribute('cy', f.y(v)); dots[k].setAttribute('visibility', 'visible');
        top = Math.min(top, f.y(v));
        html += '<span>' + (s.name ? esc(s.name) + ' ' : '') + esc(fmtc(v)) + '</span>';
      });
      show(t, x(i) / f.w * rect.width, top / f.h * rect.height, html);
    };
    f.s.addEventListener('mousemove', move);
    f.s.addEventListener('click', move);
    f.s.addEventListener('mouseleave', function () {
      t.hidden = true; cross.setAttribute('visibility', 'hidden');
      dots.forEach(function (d) { d.setAttribute('visibility', 'hidden'); });
    });
  }
  function fmtc(c) {
    var s = (Math.abs(c) / 100).toFixed(2).replace(/\B(?=(\d{3})+(?!\d))/g, ',');
    return (c < 0 ? '-' : '') + (data.symbol || '$') + s;
  }
  function pad(arr, n) { var out = arr.slice(); while (out.length < n) out.push(0); return out; }

  // Sankey: income categories -> one income node -> spending groups (+ saved) -> categories (wide screens only).
  // Band widths are to scale. Each spending group gets its own warm hue, and its categories share it; flows blend
  // from their source's colour to their target's. Labels sit beside their nodes and are nudged apart so none overlap.
  // group base hues (degrees): oranges, golds, pinks and violets, clear of income blue and saved green
  var HUES = [22, 42, 340, 265, 8, 54, 300, 180];
  function hsl(h, sat, l) { return 'hsl(' + ((h % 360) + 360) % 360 + ',' + sat + '%,' + l + '%)'; }
  function sankey(box) {
    var d = data.sankey, W = Math.max(300, box.clientWidth), wide = W >= 640;
    var MID = '#c9ced8';
    var inTotal = d.income.reduce(function (a, r) { return a + r.value; }, 0);
    var outTotal = d.spending.reduce(function (a, r) { return a + r.value; }, 0);
    var V = Math.max(inTotal, outTotal, 1);
    var cols = [[], [], [], []], links = [];
    function node(c, o) { o.col = c; o.out = []; o.inn = []; cols[c].push(o); return o; }
    function link(a, b, v, href) { if (v <= 0) return; var l = {a: a, b: b, v: v, href: href}; a.out.push(l); b.inn.push(l); links.push(l); }
    var mid = node(1, {label: inTotal >= outTotal ? 'Income' : 'Spending', value: V, color: MID});
    d.income.forEach(function (r) { link(node(0, {label: r.label, value: r.value, f: r.f, href: r.href, color: IN}), mid, r.value, r.href); });
    if (outTotal > inTotal) link(node(0, {label: 'From savings', value: outTotal - inTotal, f: d.fdiff, color: SAVE}), mid, outTotal - inTotal);
    var groups = {}, order = [];
    d.spending.forEach(function (r) {
      if (!groups[r.group]) { groups[r.group] = {label: r.group, value: 0, items: []}; order.push(groups[r.group]); }
      groups[r.group].value += r.value; groups[r.group].items.push(r);
    });
    order.sort(function (a, b) { return b.value - a.value; });
    order.forEach(function (g, gi) {
      var base = HUES[gi % HUES.length], hue = hsl(base, 78, 60);
      var gn = node(2, {label: g.label, value: g.value, color: hue});
      link(mid, gn, g.value);
      if (!wide) return;
      var items = g.items.slice().sort(function (a, b) { return b.value - a.value; });
      var small = items.filter(function (r) { return r.value < V * 0.015; });
      if (small.length > 1) items = items.filter(function (r) { return small.indexOf(r) < 0; });
      else small = [];
      // every category its own colour: shades fanned out around the group's hue, lighter and darker in turn
      var n = items.length + (small.length ? 1 : 0), step = Math.min(16, 64 / Math.max(1, n - 1));
      var shade = function (i) { return hsl(base + (i - (n - 1) / 2) * step, 72 + (i % 2) * 10, 54 + (i % 3) * 7); };
      items.forEach(function (r, i) { link(gn, node(3, {label: r.label, value: r.value, f: r.f, href: r.href, color: shade(i)}), r.value, r.href); });
      if (small.length) {
        var sv = small.reduce(function (a, r) { return a + r.value; }, 0);
        link(gn, node(3, {label: 'Other ' + g.label.toLowerCase(), value: sv, color: hsl(base, 20, 55),
          tipx: small.map(function (r) { return r.label; }).join(', ')}), sv);
      }
    });
    if (inTotal > outTotal) link(mid, node(2, {label: 'Saved', value: inTotal - outTotal, f: d.fdiff, color: SAVE}), inTotal - outTotal);
    cols = cols.filter(function (c) { return c.length; });
    var last = cols.length - 1;
    cols.forEach(function (c) { c.forEach(function (n) { if (!n.f) n.f = money(n.value, 2); }); });

    // sizes: room for every label (two lines each) in the busiest column
    var most = Math.max.apply(null, cols.map(function (c) { return c.length; }));
    var LH = 36, gap = 10, nw = 6, pt = 44, pb = 6;
    var H = Math.max(wide ? 360 : 300, most * LH + pt + pb);
    var ctx = document.createElement('canvas').getContext('2d');
    var maxLbl = Math.min(170, W * (wide ? 0.17 : 0.3));
    var F1 = '500 12.5px Inter, sans-serif', F2 = '12px Inter, sans-serif';
    function fit(t) {
      ctx.font = F1;
      if (ctx.measureText(t).width <= maxLbl) return t;
      while (t.length > 1 && ctx.measureText(t + '…').width > maxLbl) t = t.slice(0, -1);
      return t.trim() + '…';
    }
    function pct(v) { var p = v / V * 100; return p >= 10 ? Math.round(p) + '%' : p >= 1 ? p.toFixed(1).replace('.0', '') + '%' : '<1%'; }
    function lw(n) {
      n.l1 = fit(n.label); n.l2 = money(n.value, 0); n.l3 = pct(n.value);
      ctx.font = F1; var a = ctx.measureText(n.l1).width;
      ctx.font = F2; return Math.max(a, ctx.measureText(n.l2 + '  ' + n.l3).width + 4);
    }
    var widths = cols.map(function (c) { return Math.max.apply(null, c.map(lw)); });
    var L = Math.ceil(widths[0]) + 12, R = Math.ceil(widths[last]) + 12;
    var k = (H - pt - pb - gap * (most - 1)) / V;
    cols.forEach(function (c, ci) {
      var x = L + ci * (W - L - R - nw) / last;
      // spread a column's nodes out (up to a label's height apart) so each label sits beside its node
      var sum = c.reduce(function (a, n) { return a + n.value * k; }, 0);
      var g = c.length > 1 ? Math.max(gap, Math.min(LH, (H - pt - pb - sum) / (c.length - 1))) : 0;
      var y = pt + (H - pt - pb - sum - g * (c.length - 1)) / 2;
      c.forEach(function (n) { n.x = x; n.y = y; n.h = Math.max(1.5, n.value * k); y += n.value * k + g; n.oy = n.y; n.iy = n.y; });
    });
    var s = svg('svg', {viewBox: '0 0 ' + W + ' ' + H, width: W, height: H});
    box.innerHTML = ''; box.appendChild(s);
    var defs = svg('defs', {}, s);
    var gl = svg('g', {'class': 'links'}, s), gn = svg('g', {'class': 'nodes'}, s), gt = svg('g', {'class': 'labels'}, s);
    var t = tip(box);
    function at(e, html) {
      var r = box.getBoundingClientRect();
      show(t, e.clientX - r.left, e.clientY - r.top, html);
    }
    // hovering anything brings its flows forward and lets the rest fall back
    function focus(list) {
      box.classList.toggle('focus', !!list);
      links.forEach(function (l) { l.el.classList.toggle('on', !!list && list.indexOf(l) >= 0); });
    }
    function hover(el, html, href, mine) {
      el.addEventListener('mousemove', function (e) { at(e, html); focus(mine); });
      el.addEventListener('mouseleave', function () { t.hidden = true; focus(null); });
      el.addEventListener('click', function (e) {
        if (href && (e.pointerType === 'mouse' || !t.hidden && t.dataset.k === html)) { location.href = href; return; }
        at(e, html); t.dataset.k = html; focus(mine);
      });
      if (href) el.classList.add('go');
    }
    var tipAmt = function (f, v) { return '<span>' + esc(f) + ' <em>' + pct(v).replace('<', '&lt;') + '</em></span>'; };
    links.forEach(function (l, i) {
      var w = l.v * k, x0 = l.a.x + nw, x1 = l.b.x, y0 = l.a.oy, y1 = l.b.iy, xm = (x0 + x1) / 2;
      l.a.oy += w; l.b.iy += w;
      var gid = 'skg' + i, gr = svg('linearGradient', {id: gid, gradientUnits: 'userSpaceOnUse', x1: x0, x2: x1, y1: 0, y2: 0}, defs);
      svg('stop', {offset: 0, 'stop-color': l.a.color}, gr);
      svg('stop', {offset: 1, 'stop-color': l.b.color}, gr);
      l.el = svg('path', {d: 'M' + x0 + ',' + y0 + 'C' + xm + ',' + y0 + ' ' + xm + ',' + y1 + ' ' + x1 + ',' + y1 +
        'V' + (y1 + w) + 'C' + xm + ',' + (y1 + w) + ' ' + xm + ',' + (y0 + w) + ' ' + x0 + ',' + (y0 + w) + 'Z',
        fill: 'url(#' + gid + ')', 'class': 'lk'}, gl);
      var to = l.b.col === 1 ? l.a : l.b;
      hover(l.el, '<b>' + esc(l.a.label) + ' → ' + esc(l.b.label) + '</b>' + tipAmt(to.f, l.v), l.href, [l]);
    });
    cols.forEach(function (c, ci) {
      c.forEach(function (n) {
        var r = svg('rect', {x: n.x, y: n.y, width: nw, height: n.h, rx: Math.min(3, n.h / 2), fill: n.color}, gn);
        hover(r, '<b>' + esc(n.label) + '</b>' + tipAmt(n.f, n.value) +
          (n.tipx ? '<span class="tipx">' + esc(n.tipx) + '</span>' : ''), n.href, n.inn.concat(n.out));
      });
      if (ci === 1) {   // the one middle node: its label goes above it
        var cx = c[0].x + nw / 2, a1 = svg('text', {x: cx, y: 14, 'text-anchor': 'middle', 'class': 'nm'}, gt);
        a1.textContent = c[0].l1;
        svg('text', {x: cx, y: 30, 'text-anchor': 'middle', 'class': 'amt big'}, gt).textContent = c[0].l2;
        return;
      }
      // labels: left of the first column, right of every other one; pushed apart to LH, kept inside the chart
      var want = c.map(function (n) { return n.y + n.h / 2 - LH / 2 + 4; });
      for (var i = 1; i < want.length; i++) want[i] = Math.max(want[i], want[i - 1] + LH);
      var over = want[want.length - 1] + LH - H;
      if (over > 0) for (i = want.length - 1; i >= 0; i--) { want[i] -= over; if (i && want[i - 1] + LH <= want[i]) break; over = want[i - 1] + LH - want[i]; }
      c.forEach(function (n, i) {
        var y = Math.max(0, want[i]) + 13, left = ci === 0, halo = ci > 0 && ci < last ? ' halo' : '';
        var x = left ? n.x - 10 : n.x + nw + 10, anchor = left ? 'end' : 'start';
        var tx = svg('text', {x: x, y: y, 'text-anchor': anchor, 'class': 'nm'}, gt);
        tx.textContent = n.l1;
        var tv = svg('text', {x: x, y: y + 15, 'text-anchor': anchor, 'class': 'amt'}, gt);
        tv.textContent = n.l2;
        svg('tspan', {'class': 'pc', dx: 6}, tv).textContent = n.l3;
        var lbl = [tx, tv];
        if (halo) {   // labels over the flows get a soft plate so they read cleanly
          var b1 = tx.getBBox(), b2 = tv.getBBox(), px = 7, py = 3;
          ctx.font = F1; var w1 = ctx.measureText(n.l1).width;
          ctx.font = F2; var w2 = ctx.measureText(n.l2 + n.l3).width + 10;   // the webfont may not be in yet: measure both ways
          var x0 = x - px, y0 = b1.y - py;
          gt.insertBefore(svg('rect', {x: x0, y: y0, width: Math.max(b1.width, b2.width, w1, w2) + 2 * px,
            height: b2.y + b2.height + py - y0, rx: 7, 'class': 'plate'}), tx);
        }
        lbl.forEach(function (el) {
          hover(el, '<b>' + esc(n.label) + '</b>' + tipAmt(n.f, n.value), n.href, n.inn.concat(n.out));
        });
      });
    });
    if (!box.classList.contains('ready')) requestAnimationFrame(function () { box.classList.add('ready'); });
  }
  function money(c, dp) {   // amounts the server didn't format: whole currency for labels, cents for tips
    try {
      return new Intl.NumberFormat(undefined, {style: 'currency', currency: data.currency || 'USD', currencyDisplay: 'narrowSymbol',
        minimumFractionDigits: dp, maximumFractionDigits: dp}).format(c / 100);
    } catch (e) { return (data.symbol || '$') + (c / 100).toFixed(dp); }
  }

  function draw() {
    document.querySelectorAll('[data-chart]').forEach(function (box) {
      var c = box.dataset.chart;
      if (c === 'flow') flow(box);
      else if (c === 'perf') perf(box);
      else if (c === 'sankey') sankey(box);
      else if (c === 'forecast') {
        lines(box, data.forecast.map(function (p) { return p.label; }),
          [{values: data.forecast.map(function (p) { return p.value; }), color: LINE, fill: true}], data.level);
      } else if (c === 'debt') {
        var S = data.series, n = 0;
        Object.keys(S).forEach(function (k) { n = Math.max(n, S[k].length); });
        var labs = (S.minimums && S.minimums.length === n ? S.minimums : S.snowball && S.snowball.length === n ? S.snowball : S.avalanche || []).map(function (p) { return monthLabel(p.label); });
        var ser = [];
        [['minimums', FAINT, 'Minimums', '4 4'], ['snowball', IN, 'Smallest first'], ['avalanche', OUT, 'Highest interest first']].forEach(function (s) {
          if (S[s[0]]) ser.push({values: pad(S[s[0]].map(function (p) { return p.value; }), n), color: s[1], name: s[2], dash: s[3]});
        });
        lines(box, labs, ser);
      } else if (c === 'loan') {
        var L = data.series, m = 0;
        Object.keys(L).forEach(function (k) { m = Math.max(m, L[k].length); });
        var ls = [];
        if (L.without) ls.push({values: pad([data.start].concat(L.without), m + 1), color: FAINT, name: 'Without extra', dash: '4 4'});
        ls.push({values: pad([data.start].concat(L.now), m + 1), color: LINE, name: 'Your payments', fill: !L.whatif});
        if (L.whatif) ls.push({values: pad([data.start].concat(L.whatif), m + 1), color: IN, name: 'What-if'});
        lines(box, ['Now'].concat(data.labels.slice(0, m)), ls);
      } else networth(box);
    });
  }
  function monthLabel(m) {
    var names = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
    return names[+m.slice(5, 7) - 1] + " '" + m.slice(2, 4);
  }
  draw();
  var timer;
  window.addEventListener('resize', function () { clearTimeout(timer); timer = setTimeout(draw, 150); });
})();
