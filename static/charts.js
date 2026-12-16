// Budget reports: small SVG charts (where the money went as a Sankey, income and spending by month, net worth),
// no chart library.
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
  function frame(box, lo, hi) {
    var w = Math.max(320, box.clientWidth), h = w < 560 ? 220 : 260;
    var pad = {l: 52, r: 10, t: 10, b: 28};
    var s = svg('svg', {viewBox: '0 0 ' + w + ' ' + h, width: w, height: h});
    box.innerHTML = '';
    box.appendChild(s);
    var top = nice(hi), bottom = lo < 0 ? -nice(-lo) : 0;
    var y = function (v) { return pad.t + (top - v) / (top - bottom) * (h - pad.t - pad.b); };
    var g = svg('g', {'class': 'grid'}, s), ax = svg('g', {'class': 'axis'}, s);
    var lead = top / Math.pow(10, Math.floor(Math.log10(Math.max(1, top))));
    var steps = Math.round(lead) === 5 ? 5 : 4;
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

  // Sankey: income categories -> one income node -> spending groups (+ saved) -> categories (wide screens only).
  // Band widths are to scale; labels sit outside the first and last columns and are nudged apart so they never overlap.
  function sankey(box) {
    var d = data.sankey, W = Math.max(300, box.clientWidth), wide = W >= 640;
    var inTotal = d.income.reduce(function (a, r) { return a + r.value; }, 0);
    var outTotal = d.spending.reduce(function (a, r) { return a + r.value; }, 0);
    var V = Math.max(inTotal, outTotal, 1);
    var cols = [[], [], [], []], links = [];
    function node(c, o) { o.col = c; o.out = []; o.inn = []; cols[c].push(o); return o; }
    function link(a, b, v, color, href) { if (v <= 0) return; var l = {a: a, b: b, v: v, color: color, href: href}; a.out.push(l); b.inn.push(l); links.push(l); }
    var mid = node(1, {label: inTotal >= outTotal ? 'Income' : 'Spending', value: V, f: inTotal >= outTotal ? d.fin : d.fout, color: 'var(--text)'});
    d.income.forEach(function (r) { link(node(0, {label: r.label, value: r.value, f: r.f, href: r.href, color: IN}), mid, r.value, IN, r.href); });
    if (outTotal > inTotal) link(node(0, {label: 'From savings', value: outTotal - inTotal, f: d.fdiff, color: SAVE}), mid, outTotal - inTotal, SAVE);
    var groups = {}, order = [];
    d.spending.forEach(function (r) {
      if (!groups[r.group]) { groups[r.group] = {label: r.group, value: 0, items: []}; order.push(groups[r.group]); }
      groups[r.group].value += r.value; groups[r.group].items.push(r);
    });
    order.sort(function (a, b) { return b.value - a.value; });
    order.forEach(function (g) {
      var gn = node(2, {label: g.label, value: g.value, f: money(g.value), color: OUT});
      link(mid, gn, g.value, OUT);
      if (!wide) return;
      var items = g.items.slice().sort(function (a, b) { return b.value - a.value; });
      var small = items.filter(function (r) { return r.value < V * 0.015; });
      if (small.length > 1) items = items.filter(function (r) { return small.indexOf(r) < 0; });
      else small = [];
      items.forEach(function (r) { link(gn, node(3, {label: r.label, value: r.value, f: r.f, href: r.href, color: OUT}), r.value, OUT, r.href); });
      if (small.length) {
        var sv = small.reduce(function (a, r) { return a + r.value; }, 0);
        link(gn, node(3, {label: 'Other ' + g.label.toLowerCase(), value: sv, f: money(sv), color: OUT,
          tipx: small.map(function (r) { return r.label; }).join(', ')}), sv, OUT);
      }
    });
    if (inTotal > outTotal) link(mid, node(2, {label: 'Saved', value: inTotal - outTotal, f: d.fdiff, color: SAVE}), inTotal - outTotal, SAVE);
    cols = cols.filter(function (c) { return c.length; });
    var last = cols.length - 1;

    // sizes: room for every label (two lines each) in the busiest column
    var most = Math.max.apply(null, cols.map(function (c) { return c.length; }));
    var LH = 36, gap = 8, nw = 10, pt = 40, pb = 6;
    var H = Math.max(wide ? 340 : 280, most * LH + pt + pb);
    var ctx = document.createElement('canvas').getContext('2d');
    var maxLbl = Math.min(170, W * (wide ? 0.17 : 0.3));
    function fit(t, font) {
      ctx.font = font;
      if (ctx.measureText(t).width <= maxLbl) return t;
      while (t.length > 1 && ctx.measureText(t + '…').width > maxLbl) t = t.slice(0, -1);
      return t.trim() + '…';
    }
    function lw(n) {
      n.l1 = fit(n.label, '500 12.5px Inter, sans-serif'); n.l2 = n.f;
      ctx.font = '500 12.5px Inter, sans-serif'; var a = ctx.measureText(n.l1).width;
      ctx.font = '12px Inter, sans-serif'; return Math.max(a, ctx.measureText(n.l2).width);
    }
    var widths = cols.map(function (c) { return Math.max.apply(null, c.map(lw)); });
    var L = Math.ceil(widths[0]) + 10, R = Math.ceil(widths[last]) + 10;
    var k = (H - pt - pb - gap * (most - 1)) / V;
    cols.forEach(function (c, ci) {
      var x = L + ci * (W - L - R - nw) / last;
      // spread a column's nodes out (up to a label's height apart) so each label sits beside its node
      var sum = c.reduce(function (a, n) { return a + n.value * k; }, 0);
      var g = c.length > 1 ? Math.max(gap, Math.min(LH, (H - pt - pb - sum) / (c.length - 1))) : 0;
      var y = pt + (H - pt - pb - sum - g * (c.length - 1)) / 2;
      c.forEach(function (n) { n.x = x; n.y = y; n.h = Math.max(1, n.value * k); y += n.value * k + g; n.oy = n.y; n.iy = n.y; });
    });
    var s = svg('svg', {viewBox: '0 0 ' + W + ' ' + H, width: W, height: H});
    box.innerHTML = ''; box.appendChild(s);
    var gl = svg('g', {'class': 'links'}, s), gn = svg('g', {'class': 'nodes'}, s), gt = svg('g', {'class': 'labels'}, s);
    var t = tip(box);
    function pct(v) { var p = v / V * 100; return p >= 10 ? Math.round(p) + '%' : p >= 1 ? p.toFixed(1).replace('.0', '') + '%' : '&lt;1%'; }
    function at(e, html) {
      var r = box.getBoundingClientRect();
      show(t, e.clientX - r.left, e.clientY - r.top, html);
    }
    function hover(el, html, href, hl) {
      el.addEventListener('mousemove', function (e) { at(e, html); hl(true); });
      el.addEventListener('mouseleave', function () { t.hidden = true; hl(false); });
      el.addEventListener('click', function (e) {
        if (href && (e.pointerType === 'mouse' || !t.hidden && t.dataset.k === html)) { location.href = href; return; }
        at(e, html); t.dataset.k = html; hl(true);
      });
      if (href) el.setAttribute('class', (el.getAttribute('class') || '') + ' go');
    }
    links.forEach(function (l) {
      var w = l.v * k, x0 = l.a.x + nw, x1 = l.b.x, y0 = l.a.oy, y1 = l.b.iy, xm = (x0 + x1) / 2;
      l.a.oy += w; l.b.iy += w;
      l.el = svg('path', {d: 'M' + x0 + ',' + y0 + 'C' + xm + ',' + y0 + ' ' + xm + ',' + y1 + ' ' + x1 + ',' + y1 +
        'V' + (y1 + w) + 'C' + xm + ',' + (y1 + w) + ' ' + xm + ',' + (y0 + w) + ' ' + x0 + ',' + (y0 + w) + 'Z',
        fill: l.color, 'class': 'lk'}, gl);
      hover(l.el, '<b>' + esc(l.a.label) + ' → ' + esc(l.b.label) + '</b><span>' + esc(l.b.col === 1 ? l.a.f : l.b.f) +
        ' · ' + pct(l.v) + '</span>', l.href, function (on) { l.el.classList.toggle('on', on); });
    });
    cols.forEach(function (c, ci) {
      c.forEach(function (n) {
        var r = svg('rect', {x: n.x, y: n.y, width: nw, height: n.h, rx: 2, fill: n.color}, gn);
        var mine = n.inn.concat(n.out);
        hover(r, '<b>' + esc(n.label) + '</b><span>' + esc(n.f) + ' · ' + pct(n.value) + '</span>' +
          (n.tipx ? '<span class="tipx">' + esc(n.tipx) + '</span>' : ''), n.href,
          function (on) { mine.forEach(function (l) { l.el.classList.toggle('on', on); }); });
      });
      if (ci === 1) {   // the one middle node: its label goes above it
        var cx = c[0].x + nw / 2, a1 = svg('text', {x: cx, y: 13, 'text-anchor': 'middle', 'class': 'nm'}, gt);
        a1.textContent = c[0].l1;
        svg('text', {x: cx, y: 28, 'text-anchor': 'middle', 'class': 'amt'}, gt).textContent = c[0].l2;
        return;
      }
      // labels: left of the first column, right of every other one; pushed apart to LH, kept inside the chart
      var want = c.map(function (n) { return n.y + n.h / 2 - LH / 2 + 4; });
      for (var i = 1; i < want.length; i++) want[i] = Math.max(want[i], want[i - 1] + LH);
      var over = want[want.length - 1] + LH - H;
      if (over > 0) for (i = want.length - 1; i >= 0; i--) { want[i] -= over; if (i && want[i - 1] + LH <= want[i]) break; over = want[i - 1] + LH - want[i]; }
      c.forEach(function (n, i) {
        var y = Math.max(0, want[i]) + 13, left = ci === 0;
        var x = left ? n.x - 8 : n.x + nw + 8;
        var tx = svg('text', {x: x, y: y, 'text-anchor': left ? 'end' : 'start', 'class': 'nm' + (ci && ci < last ? ' halo' : '')}, gt);
        tx.textContent = n.l1;
        var tv = svg('text', {x: x, y: y + 15, 'text-anchor': left ? 'end' : 'start', 'class': 'amt' + (ci && ci < last ? ' halo' : '')}, gt);
        tv.textContent = n.l2;
        if (n.href) {
          [tx, tv].forEach(function (el) { el.setAttribute('class', el.getAttribute('class') + ' go'); el.addEventListener('click', function () { location.href = n.href; }); });
        }
      });
    });
  }
  function money(c) {   // a whole-currency amount for totals the server didn't format (group sums)
    try { return new Intl.NumberFormat(undefined, {style: 'currency', currency: data.currency || 'USD', currencyDisplay: 'narrowSymbol'}).format(c / 100); }
    catch (e) { return (data.symbol || '$') + (c / 100).toFixed(2); }
  }

  function draw() {
    document.querySelectorAll('[data-chart]').forEach(function (box) {
      if (box.dataset.chart === 'flow') flow(box); else if (box.dataset.chart === 'sankey') sankey(box); else networth(box);
    });
  }
  draw();
  var timer;
  window.addEventListener('resize', function () { clearTimeout(timer); timer = setTimeout(draw, 150); });
})();
