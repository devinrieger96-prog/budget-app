// Investments: the trade form (symbol search, the day's price, the total) and the price form.
(function () {
  'use strict';
  var $ = function (s, el) { return (el || document).querySelector(s); };
  var $$ = function (s, el) { return [].slice.call((el || document).querySelectorAll(s)); };
  var sheet = $('#tradesheet');
  if (!sheet) return;
  var form = $('[data-tradeform]', sheet);
  var sym = $('[data-symin]', form), list = $('[data-symlist]', form), nameEl = $('[data-symname]', form);
  var dateEl = $('[data-tdate]', form), sharesEl = $('[data-tshares]', form), priceEl = $('[data-tprice]', form);
  var feesEl = $('[data-tfees]', form), totalEl = $('[data-ttotal]', form), curEl = $('[data-tcur]', form);
  var useCash = $('[data-usecash]', form), cashLabel = $('[data-cashlabel]', form), cashHint = $('[data-cashhint]', form);
  var delBtn = $('[data-tdelete]', form), title = $('[data-tradetitle]', form);
  var HINT = nameEl.textContent, BUDGET_CUR = form.dataset.currency;
  var symCur = null, editing = false, priceTyped = false, cashTouched = false;

  function today() {
    var d = new Date();
    return d.getFullYear() + '-' + String(d.getMonth() + 1).padStart(2, '0') + '-' + String(d.getDate()).padStart(2, '0');
  }
  function num(v) { var n = parseFloat(String(v || '').replace(/[,$\s]/g, '')); return isFinite(n) ? n : 0; }
  function side() { return $('input[name=side]:checked', form).value; }
  function account() { return form.elements.account_id; }
  function cash() {
    var a = account();
    var el = a.tagName === 'SELECT' ? a.options[a.selectedIndex] : a;
    return parseInt(el.dataset.cash || '0', 10) / 100;
  }
  function total() {
    var t = num(sharesEl.value) * num(priceEl.value);
    return side() === 'sell' ? t - num(feesEl.value) : t + num(feesEl.value);
  }
  function setCurrency(c) {
    symCur = c && c !== BUDGET_CUR ? c : null;
    curEl.textContent = c ? '(' + c + ')' : '';
  }
  function update() {
    var t = total();
    totalEl.textContent = (symCur ? symCur + ' ' : '') + t.toLocaleString(undefined, {minimumFractionDigits: 2, maximumFractionDigits: 2});
    var sell = side() === 'sell';
    cashLabel.textContent = sell ? "Put the money in the account's cash" : "Take it from the account's cash";
    cashHint.textContent = sell ? 'Leave this off if the money went somewhere else.'
      : "Leave this off for shares you already had when you added the account, so they aren't counted twice.";
    if (!editing && !cashTouched) useCash.checked = sell || (t > 0 && !symCur && cash() >= t);
  }
  useCash.addEventListener('change', function () { cashTouched = true; });
  [sharesEl, priceEl, feesEl].forEach(function (el) { el.addEventListener('input', update); });
  priceEl.addEventListener('input', function () { priceTyped = true; });
  $$('input[name=side]', form).forEach(function (r) { r.addEventListener('change', update); });
  if (account().tagName === 'SELECT') account().addEventListener('change', update);

  // The closing price that day, from the market, unless one was typed.
  var qSeq = 0, lastQ = '';
  function lookup(force) {
    var s = sym.value.trim().toUpperCase();
    if (!s) { nameEl.textContent = HINT; setCurrency(null); update(); return; }
    var key = s + '|' + (dateEl.value || today());
    if (key === lastQ && !force) return;
    lastQ = key;
    var seq = ++qSeq;
    nameEl.textContent = 'Looking up ' + s + '…';
    fetch('/api/invest/quote?symbol=' + encodeURIComponent(s) + '&date=' + encodeURIComponent(dateEl.value || today()), {credentials: 'same-origin'})
      .then(function (r) { return r.json(); }).then(function (j) {
        if (seq !== qSeq) return;
        if (!j.found) {
          nameEl.textContent = j.error || (s + " wasn't found on Yahoo Finance. You can still add it and type its price in.");
          setCurrency(null); update(); return;
        }
        setCurrency(j.currency);
        nameEl.textContent = [j.name, j.exchange, j.currency].filter(Boolean).join(' · ');
        if (j.price && (!priceTyped || !priceEl.value)) { priceEl.value = j.price; priceTyped = false; }
        update();
      }).catch(function () { if (seq === qSeq) nameEl.textContent = HINT; });
  }
  dateEl.addEventListener('change', function () { if (!editing) priceTyped = false; lookup(); });

  // Search as you type.
  var sTimer, sSeq = 0, active = -1;
  function hideList() { list.hidden = true; list.innerHTML = ''; active = -1; }
  function pick(s) { sym.value = s; hideList(); priceTyped = false; lookup(); sharesEl.focus(); }
  sym.addEventListener('input', function () {
    clearTimeout(sTimer);
    var q = sym.value.trim();
    if (!q) { hideList(); return; }
    sTimer = setTimeout(function () {
      var seq = ++sSeq;
      fetch('/api/invest/search?q=' + encodeURIComponent(q), {credentials: 'same-origin'}).then(function (r) { return r.json(); }).then(function (j) {
        if (seq !== sSeq || document.activeElement !== sym) return;
        list.innerHTML = '';
        (j.results || []).forEach(function (x) {
          var b = document.createElement('button');
          b.type = 'button';
          var s1 = document.createElement('b'); s1.textContent = x.symbol;
          var s2 = document.createElement('span'); s2.textContent = x.name;
          var s3 = document.createElement('em'); s3.textContent = x.exchange;
          b.appendChild(s1); b.appendChild(s2); b.appendChild(s3);
          b.addEventListener('mousedown', function (e) { e.preventDefault(); pick(x.symbol); });
          list.appendChild(b);
        });
        list.hidden = !list.children.length;
        active = -1;
      }).catch(function () {});
    }, 250);
  });
  sym.addEventListener('keydown', function (e) {
    var items = $$('button', list);
    if (list.hidden || !items.length) { if (e.key === 'Enter') { e.preventDefault(); lookup(); sharesEl.focus(); } return; }
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
      e.preventDefault();
      active = (active + (e.key === 'ArrowDown' ? 1 : -1) + items.length) % items.length;
      items.forEach(function (b, i) { b.classList.toggle('on', i === active); });
    } else if (e.key === 'Enter') {
      e.preventDefault();
      pick(items[Math.max(0, active)].querySelector('b').textContent);
    } else if (e.key === 'Escape') { e.preventDefault(); hideList(); }
  });
  sym.addEventListener('blur', function () { setTimeout(function () { hideList(); lookup(); }, 150); });

  function open(t) {
    form.reset();
    editing = !!t; priceTyped = !!t; cashTouched = false; lastQ = ''; setCurrency(null);
    form.elements.id.value = t ? t.id : '';
    title.textContent = t ? 'Edit trade' : 'Add a trade';
    delBtn.hidden = !t;
    dateEl.value = t ? t.date : today();
    dateEl.max = today();
    nameEl.textContent = t ? [t.name, t.currency].filter(Boolean).join(' · ') : HINT;
    if (t) {
      sym.value = t.symbol;
      lastQ = t.symbol + '|' + t.date;
      sharesEl.value = +(+t.shares).toFixed(6);
      priceEl.value = +(+t.price).toFixed(4);
      feesEl.value = t.fees ? +(+t.fees).toFixed(2) : '';
      form.elements.notes.value = t.notes || '';
      $('input[name=side][value=' + t.side + ']', form).checked = true;
      if (account().tagName === 'SELECT') account().value = t.account_id;
      useCash.checked = !!t.use_cash;
      setCurrency(t.currency);
    }
    update();
    sheet.showModal();
    if (!t) sym.focus();
  }
  $$('[data-addtrade]').forEach(function (b) { b.addEventListener('click', function () { open(null); }); });
  $$('[data-trade]').forEach(function (b) { b.addEventListener('click', function () { open(JSON.parse(b.dataset.trade)); }); });

  // Typing a price in for a holding.
  var ps = $('#pricesheet');
  $$('[data-setprice]').forEach(function (b) {
    b.addEventListener('click', function () {
      $('[data-psym]', ps).value = b.dataset.setprice;
      $('[data-psymname]', ps).textContent = b.dataset.setprice;
      $('[data-pprice]', ps).value = +(+b.dataset.price).toFixed(4);
      $('[data-pdate]', ps).value = today();
      $('[data-pmarket]', ps).hidden = !b.dataset.manual;
      ps.showModal();
    });
  });
})();
