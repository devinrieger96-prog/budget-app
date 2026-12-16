// Budget charts: income and spending by month, net worth, and investment performance. Small SVGs, no chart library.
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

  function draw() {
    document.querySelectorAll('[data-chart]').forEach(function (box) {
      var k = box.dataset.chart;
      if (k === 'flow') flow(box); else if (k === 'perf') perf(box); else networth(box);
    });
  }
  draw();
  var timer;
  window.addEventListener('resize', function () { clearTimeout(timer); timer = setTimeout(draw, 150); });
})();
