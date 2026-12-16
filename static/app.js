// Budget: small helpers for the pages. No framework.
(function () {
  'use strict';
  var CSRF = document.body.dataset.csrf;
  var $ = function (s, el) { return (el || document).querySelector(s); };
  var $$ = function (s, el) { return [].slice.call((el || document).querySelectorAll(s)); };

  function post(url, body) {
    return fetch(url, {method: 'POST', credentials: 'same-origin', headers: {'Content-Type': 'application/json', 'X-CSRF-Token': CSRF},
      body: JSON.stringify(body || {})}).then(function (r) {
      return r.json().catch(function () { return {error: 'Something went wrong. Reload the page and try again.'}; })
        .then(function (j) { if (!r.ok || j.error) throw new Error(j.error || 'Something went wrong.'); return j; });
    });
  }
  function toast(text) {
    var t = document.createElement('div');
    t.className = 'err';
    t.setAttribute('role', 'alert');
    t.style.cssText = 'position:fixed;left:50%;bottom:calc(90px + env(safe-area-inset-bottom));transform:translateX(-50%);z-index:200;max-width:90vw;box-shadow:0 10px 30px rgba(0,0,0,.5)';
    t.textContent = text;
    document.body.appendChild(t);
    setTimeout(function () { t.remove(); }, 4200);
  }
  function today() {
    var d = new Date();
    return d.getFullYear() + '-' + String(d.getMonth() + 1).padStart(2, '0') + '-' + String(d.getDate()).padStart(2, '0');
  }

  // Bar widths come in data-w (the page's security policy doesn't allow style="" in the HTML).
  $$('[data-w]').forEach(function (el) { el.style.width = el.dataset.w + '%'; });

  // ---------- dialogs, menus, confirmations ----------
  function openDialog(d) { if (d && !d.open) { d.showModal(); var f = d.querySelector('[autofocus]'); if (f) f.focus(); } }
  document.addEventListener('click', function (e) {
    var o = e.target.closest('[data-open]');
    if (o) { e.preventDefault(); var m = o.closest('details.menu'); if (m) m.open = false; openDialog($(o.dataset.open)); return; }
    var c = e.target.closest('[data-close]');
    if (c) {
      var d = c.closest('dialog');
      if (c.tagName === 'A' && d && d.hasAttribute('data-autoopen')) return;   // a link that also clears ?edit=
      e.preventDefault();
      if (d) d.close();
      return;
    }
    // A click on the dark area around a dialog closes it.
    if (e.target.tagName === 'DIALOG' && e.target.open) {
      var r = e.target.getBoundingClientRect();
      if (e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom) e.target.close();
    }
    // Close open menus when clicking elsewhere.
    $$('details.menu[open]').forEach(function (m) { if (!m.contains(e.target)) m.open = false; });
    var b = e.target.closest('[data-confirm-click]');
    if (b && !window.confirm(b.dataset.confirmClick)) { e.preventDefault(); }
  });
  $$('dialog[data-autoopen]').forEach(openDialog);
  $$('dialog').forEach(function (d) {
    d.addEventListener('close', function () {
      var a = d.querySelector('a[data-close]');
      if (d.hasAttribute('data-autoopen') && a && /[?&](edit|payee)=/.test(location.search)) history.replaceState(null, '', a.getAttribute('href'));
    });
  });
  document.addEventListener('submit', function (e) {
    var f = e.target;
    if (f.hasAttribute('data-nosubmit')) { e.preventDefault(); return; }
    if (f.dataset.confirm && !window.confirm(f.dataset.confirm)) { e.preventDefault(); return; }
    if (f.dataset.busy) {
      var btn = e.submitter || f.querySelector('button:not([type=button])');
      if (btn) setTimeout(function () { btn.disabled = true; btn.dataset.label = btn.textContent; btn.textContent = f.dataset.busy; }, 0);
    }
  });
  window.addEventListener('pageshow', function (e) {
    if (e.persisted) $$('button[data-label]').forEach(function (b) { b.disabled = false; b.textContent = b.dataset.label; });
  });

  // Switching budgets.
  $$('[data-switchsel]').forEach(function (s) {
    s.addEventListener('change', function () { var f = s.closest('form'); f.action = s.value; f.submit(); });
  });

  // Live filter of a list (Payees).
  $$('[data-filter]').forEach(function (inp) {
    inp.addEventListener('input', function () {
      var q = inp.value.trim().toLowerCase();
      $$(inp.dataset.filter).forEach(function (row) { row.hidden = q && row.dataset.text.indexOf(q) < 0; });
    });
  });

  // Forms that refresh as soon as something changes (the CSV column picker).
  $$('form[data-autosubmit]').forEach(function (f) {
    f.addEventListener('change', function () { f.submit(); });
    $$('[data-hideauto]', f).forEach(function (b) { b.hidden = true; });
  });

  // ---------- app colour ----------
  document.addEventListener('click', function (e) {
    var b = e.target.closest('[data-swatches] .swatch');
    if (!b) return;
    $$('[data-swatches] .swatch').forEach(function (s) { s.classList.toggle('on', s === b); s.setAttribute('aria-checked', s === b ? 'true' : 'false'); });
    document.documentElement.dataset.theme = b.value;
    post('/api/settings/color', {color: b.value}).then(function (j) {
      var f = document.getElementById('favicon'); if (f && j.icon) f.href = j.icon;
      $$('img.themelogo').forEach(function (i) { i.src = j.icon; });
      iosIconTip(b.parentElement);
    }).catch(function (err) { toast(err.message); });
  });

  // ---------- add or edit a transaction ----------
  var sheet = $('#txsheet');
  var payeeCats = {};
  try { payeeCats = JSON.parse(($('#payeecats') || {}).textContent || '{}'); } catch (err) { /* none */ }
  if (sheet) {
    var form = $('#txform');
    var f = form.elements;
    var splitBox = $('[data-splits]', form), splitRows = $('[data-splitrows]', form), tpl = $('#splittpl');
    var onBudget = function (sel) { var o = sel.options[sel.selectedIndex]; return o && o.dataset.onbudget === '1'; };
    var kind = function () { return (form.querySelector('input[name=kind]:checked') || {}).value || 'out'; };
    var sync = function () {
      var k = kind(), transfer = k === 'transfer';
      $('[data-payee]', form).hidden = transfer;
      $('[data-to]', form).hidden = !transfer;
      $('[data-fromlabel]', form).textContent = transfer ? 'From account' : 'Account';
      var needCat = transfer ? (f.to_account.value && onBudget(f.account_id) !== onBudget(f.to_account)) : onBudget(f.account_id);
      var split = !splitBox.hidden;
      $('[data-cat]', form).hidden = !needCat || split;
      $('[data-splitbtn]', form).hidden = transfer || !onBudget(f.account_id);
      $$('[data-partnerbtn]', form).forEach(function (b) { b.hidden = transfer || !onBudget(f.account_id); });
      if (transfer && split) { splitBox.hidden = true; splitRows.innerHTML = ''; }
      splitLeft();
    };
    var addSplit = function (cat, amt) {
      var row = tpl.content.firstElementChild.cloneNode(true);
      if (cat) row.querySelector('select').value = cat;
      if (amt) row.querySelector('input[name=split_amount]').value = amt;
      splitRows.appendChild(row);
      return row;
    };
    var cents = function (v) {
      v = String(v || '').replace(/[^0-9.,\-]/g, '');
      if (v.indexOf(',') > -1 && v.indexOf('.') < 0 && /,\d{1,2}$/.test(v)) v = v.replace(',', '.');
      v = v.replace(/,/g, '');
      var n = parseFloat(v);
      return isNaN(n) ? 0 : Math.round(Math.abs(n) * 100);
    };
    var money = function (c) { return (document.body.dataset.symbol || '$') + (c / 100).toFixed(2).replace(/\B(?=(\d{3})+(?!\d))/g, ','); };
    var splitLeft = function () {
      var out = $('[data-splitleft]', form);
      if (splitBox.hidden) return;
      var total = cents(f.amount.value), used = 0;
      $$('input[name=split_amount]', splitRows).forEach(function (i) { used += cents(i.value); });
      var left = total - used;
      out.textContent = left === 0 ? 'All split' : left > 0 ? money(left) + ' left to split' : money(-left) + ' too much';
      out.style.color = left === 0 ? 'var(--green-text)' : 'var(--amber-text)';
    };
    // Split with partner: their share goes to their category (their tab), the rest stays in yours.
    var partnerInfo = {};
    try { partnerInfo = JSON.parse(($('#partnerinfo') || {}).textContent || '{}'); } catch (err) { /* none */ }
    var partnerRows = function () {
      var p = partnerInfo[form.dataset.partner], rows = $$('.splitrow', splitRows);
      if (!p || rows.length !== 2) return;
      var total = cents(f.amount.value), theirs = Math.floor(total * p.share / 100);
      rows[0].querySelector('input[name=split_amount]').value = ((total - theirs) / 100).toFixed(2);
      rows[1].querySelector('input[name=split_amount]').value = (theirs / 100).toFixed(2);
    };
    var setPartner = function (id) {
      form.dataset.partner = id || '';
      var p = partnerInfo[id];
      $('[data-partnernote]', form).textContent = p ? 'With ' + p.name + ' · ' + p.share + '% on their tab' : '';
    };
    var splitWithPartner = function (id) {
      var p = partnerInfo[id];
      if (!p) return;
      var mine = f.category_id.value;
      if (!mine || +mine === p.category_id) {
        var firstRow = $('.splitrow select', splitRows);
        mine = firstRow && +firstRow.value !== p.category_id ? firstRow.value : (payeeCats[f.payee.value.trim().toLowerCase()] || '');
      }
      splitRows.innerHTML = ''; splitBox.hidden = false;
      addSplit(mine, ''); addSplit(p.category_id, '');
      setPartner(id);
      partnerRows();
      sync();
      if (!f.amount.value) f.amount.focus();
    };
    $$('[data-partnerbtn]', form).forEach(function (b) {
      b.addEventListener('click', function () { splitWithPartner(b.dataset.partnerbtn); });
    });
    var openTx = function (data) {
      form.reset();
      splitRows.innerHTML = ''; splitBox.hidden = true; setPartner('');
      var edit = !!(data && data.id);
      $('#txtitle').textContent = edit ? 'Edit transaction' : 'Add a transaction';
      f.id.value = edit ? data.id : '';
      var k = (data && data.kind) || 'out';
      form.querySelector('input[name=kind][value=' + k + ']').checked = true;
      f.date.value = (data && data.date) || today();
      if (data && data.account_id) f.account_id.value = data.account_id;
      else if (sheet.dataset.lastAccount) f.account_id.value = sheet.dataset.lastAccount;
      f.to_account.value = (data && data.to_account) || '';
      f.payee.value = (data && data.payee) || '';
      f.category_id.value = (data && data.category_id) || '';
      f.amount.value = (data && data.amount) || '';
      f.notes.value = (data && data.notes) || '';
      f.cleared.checked = !!(data && data.cleared);
      $('[data-delete]', form).hidden = !edit;
      $('[data-scanrow]', form).hidden = edit;
      scanReset();
      $('[data-reconciled]', form).hidden = !(data && data.reconciled);
      var imp = $('[data-imported]', form);
      imp.hidden = !(data && data.imported);
      imp.textContent = data && data.imported ? 'From the bank: ' + data.imported : '';
      if (data && data.splits && data.splits.length) {
        splitBox.hidden = false;
        data.splits.forEach(function (s) { addSplit(s.category_id, s.amount); });
        if (data.splits.length === 2) {
          Object.keys(partnerInfo).forEach(function (id) { if (partnerInfo[id].category_id === data.splits[1].category_id) setPartner(id); });
        }
      }
      sync();
      openDialog(sheet);
      if (!edit) setTimeout(function () { f.amount.focus(); }, 60);
    };
    window.openTx = openTx;

    // Scan a receipt: the photo is made smaller on the phone (quicker to send), read on the server, and
    // what it found is filled in here to check before saving. The photo isn't kept.
    var scanRow = $('[data-scanrow]', form), scanIn = $('[data-receipt]', form), scanStatus = $('[data-scanstatus]', form);
    var scanNote = $('[data-scannote]', form), scanText = $('[data-scantext]', form);
    function scanReset() {
      scanRow.classList.remove('busy'); scanStatus.textContent = '';
      scanNote.hidden = true; scanNote.textContent = '';
      scanText.hidden = true; scanText.open = false; $('pre', scanText).textContent = '';
    }
    var shrink = function (file) {
      if (!window.createImageBitmap) return Promise.resolve(file);
      return createImageBitmap(file, {imageOrientation: 'from-image'}).then(function (bmp) {
        var scale = Math.min(1, 2400 / Math.max(bmp.width, bmp.height));
        var c = document.createElement('canvas');
        c.width = Math.round(bmp.width * scale); c.height = Math.round(bmp.height * scale);
        c.getContext('2d').drawImage(bmp, 0, 0, c.width, c.height);
        return new Promise(function (ok) { c.toBlob(ok, 'image/jpeg', 0.88); });
      }).then(function (blob) { return blob && blob.size < file.size ? blob : file; })
        .catch(function () { return file; });   // a kind of photo this browser can't draw: send it as it is
    };
    scanIn.addEventListener('change', function () {
      var file = scanIn.files[0];
      scanIn.value = '';
      if (!file) return;
      if (!navigator.onLine) { toast('Reading a receipt needs a connection. Try again when you\'re back online.'); return; }
      scanReset();
      scanRow.classList.add('busy');
      scanStatus.textContent = 'Reading your receipt… this takes a few seconds.';
      shrink(file).then(function (photo) {
        var body = new FormData();
        body.append('photo', photo, 'receipt.jpg');
        body.append('account_id', f.account_id.value);
        return fetch('/api/receipt', {method: 'POST', credentials: 'same-origin', headers: {'X-CSRF-Token': CSRF}, body: body});
      }).then(function (r) {
        return r.json().catch(function () { return {error: r.status === 413 ? 'That photo is too big.' : 'Something went wrong. Try again.'}; })
          .then(function (j) { if (!r.ok || j.error) throw new Error(j.error || 'Something went wrong.'); return j; });
      }).then(function (j) {
        scanRow.classList.remove('busy'); scanStatus.textContent = '';
        form.querySelector('input[name=kind][value=out]').checked = true;
        if (j.amount) f.amount.value = j.amount;
        if (j.date) f.date.value = j.date;
        if (j.payee) f.payee.value = j.payee;
        var cat = j.category_id || payeeCats[(j.payee || '').toLowerCase()];
        if (cat) f.category_id.value = cat;
        sync();
        var missing = [];
        if (!j.amount) missing.push('the total');
        if (!j.date) missing.push('the date');
        if (!j.payee) missing.push('the store');
        scanNote.textContent = missing.length
          ? 'Filled in what Budget could read. Couldn\'t find ' + missing.join(' or ').replace(/ or (?=.* or )/, ', ') + ', so check that before saving.'
          : 'Filled in from your receipt. Check the amount and date, then save.';
        scanNote.classList.add('info'); scanNote.hidden = false;
        if (j.lines && j.lines.length) { $('pre', scanText).textContent = j.lines.join('\n'); scanText.hidden = false; }
        if (!j.amount) f.amount.focus();
      }).catch(function (err) {
        scanRow.classList.remove('busy'); scanStatus.textContent = '';
        scanNote.textContent = err.message; scanNote.classList.remove('info'); scanNote.hidden = false;
      });
    });
    form.addEventListener('change', function (e) {
      if (e.target.name === 'account_id') sheet.dataset.lastAccount = f.account_id.value;
      sync();
    });
    form.addEventListener('input', function (e) {
      if (e.target.name === 'split_amount') setPartner('');
      else if (e.target.name === 'amount' && form.dataset.partner) partnerRows();
      if (/amount/.test(e.target.name)) splitLeft();
    });
    f.payee.addEventListener('change', function () {
      var c = payeeCats[f.payee.value.trim().toLowerCase()];
      if (c && !f.category_id.value) f.category_id.value = c;
    });
    $('[data-splitbtn]', form).addEventListener('click', function () {
      if (splitBox.hidden) {
        splitBox.hidden = false;
        var first = addSplit(f.category_id.value, f.amount.value);
        addSplit();
        first.querySelector('select').focus();
      } else { splitBox.hidden = true; splitRows.innerHTML = ''; }
      setPartner('');
      sync();
    });
    $('[data-addsplit]', form).addEventListener('click', function () {
      var total = cents(f.amount.value), used = 0;
      $$('input[name=split_amount]', splitRows).forEach(function (i) { used += cents(i.value); });
      addSplit('', total > used ? ((total - used) / 100).toFixed(2) : '').querySelector('select').focus();
      splitLeft();
    });
    splitRows.addEventListener('click', function (e) {
      var x = e.target.closest('[data-rmsplit]');
      if (x) { x.closest('.splitrow').remove(); setPartner(''); if (!splitRows.children.length) splitBox.hidden = true; sync(); }
    });
    document.addEventListener('click', function (e) {
      if (e.target.closest('[data-add]')) { e.preventDefault(); openTx(null); return; }
      var row = e.target.closest('.tx[data-tx]');
      if (row && !e.target.closest('input,button,a,label')) {
        try { openTx(JSON.parse(row.dataset.tx)); } catch (err) { /* bad data */ }
      }
    });
    // ?add=1 opens a new transaction (the app shortcut), except on Accounts, where it means a new account.
    if (/[?&]add=1/.test(location.search) && !document.getElementById("acctsheet")) openTx(null);
  }

  // Cleared ticks.
  document.addEventListener('click', function (e) {
    var b = e.target.closest('[data-clear]');
    if (!b) return;
    e.preventDefault();
    b.classList.toggle('on');
    post('/api/transactions/' + b.dataset.clear + '/cleared').then(function (j) {
      b.classList.toggle('on', !!j.cleared); b.setAttribute('aria-pressed', j.cleared ? 'true' : 'false');
    }).catch(function (err) { b.classList.toggle('on'); toast(err.message); });
  });

  // Ticking several transactions shows the bar for doing something to all of them.
  var bulk = $('[data-bulk]');
  if (bulk) {
    var refresh = function () {
      var n = $$('input[name=ids]:checked').length;
      bulk.hidden = !n;
      $('[data-bulkcount]', bulk).textContent = n + ' selected';
      $$('input[name=ids]').forEach(function (i) { i.closest('.tx').classList.toggle('sel', i.checked); });
    };
    document.addEventListener('change', function (e) {
      if (e.target.matches('[data-selall]')) $$('input[name=ids]').forEach(function (i) { i.checked = e.target.checked; });
      if (e.target.matches('[data-selall], input[name=ids]')) refresh();
    });
  }

  // ---------- the budget ----------
  var grid = $('[data-budget]');
  if (grid) {
    var month = grid.dataset.month;
    var data = JSON.parse($('#budgetdata').textContent);
    var setClass = function (el, v) { el.classList.toggle('pos', v > 0); el.classList.toggle('neg', v < 0); };
    var apply = function (p) {
      data = p;
      Object.keys(p.cats).forEach(function (id) {
        var c = p.cats[id], inp = grid.querySelector('[data-amt="' + id + '"]');
        if (!inp) return;
        if (document.activeElement !== inp) inp.value = c.b;
        var a = document.getElementById('a' + id), s = document.getElementById('s' + id), cs = document.getElementById('cs' + id), g = document.getElementById('cg' + id);
        if (a && a.textContent !== c.af) { a.textContent = c.af; a.classList.remove('flashnum'); void a.offsetWidth; a.classList.add('flashnum'); }
        if (a) setClass(a, c.available);
        if (s) s.textContent = c.sf;
        if (cs) cs.textContent = inp.closest('[data-income]') ? c.sf + ' received' : c.spent_pos + ' spent';
        if (g) {
          g.hidden = !c.goal;
          if (c.goal) { g.querySelector('i').style.width = (c.goal.frac * 100) + '%'; g.classList.toggle('done', c.goal.frac >= 1); g.title = 'Goal: ' + c.goal.target; }
        }
      });
      Object.keys(p.groups).forEach(function (id) {
        var gr = p.groups[id];
        [['gb', 'bf'], ['gs', 'sf'], ['ga', 'af']].forEach(function (x) { var el = document.getElementById(x[0] + id); if (el) el.textContent = gr[x[1]]; });
      });
      var card = $('[data-tbcard]'), tb = p.to_budget;
      if (p.mode === 'tracking') {
        card.classList.toggle('over', p.saved < 0);
        $('[data-tblabel]').textContent = p.saved < 0 ? 'Spent more than came in' : 'Saved this month';
        $('[data-tbnum]').textContent = p.saved_f;
        var s2 = $('[data-tbnum2]'); if (s2) s2.textContent = (p.saved < 0 ? '-' : '') + p.saved_f;
      } else {
        card.classList.toggle('over', tb < 0); card.classList.toggle('zero', tb === 0);
        $('[data-tblabel]').textContent = tb < 0 ? 'Overbudgeted' : tb === 0 ? 'All money budgeted' : 'To budget';
        $('[data-tbnum]').textContent = p.to_budget_f;
        var t2 = $('[data-tbnum2]'); if (t2) t2.textContent = (tb < 0 ? '-' : '') + p.to_budget_f;
      }
      $$('[data-k]').forEach(function (el) { var v = p[el.dataset.k]; if (v != null) el.textContent = (el.closest('#tbsheet') && el.dataset.k === 'budgeted_f' ? '-' : '') + v; });
      if (current) fillCat(current);
    };
    var save = function (inp, value) {
      var id = inp.dataset.amt || inp.dataset.cat;
      inp.classList.add('saving');
      return post('/api/budget/set', {month: month, category: +id, amount: value}).then(apply)
        .catch(function (err) { toast(err.message); }).then(function () { inp.classList.remove('saving'); });
    };
    grid.addEventListener('focusin', function (e) { if (e.target.matches('input.amt')) { e.target.dataset.was = e.target.value; setTimeout(function () { e.target.select(); }, 0); } });
    grid.addEventListener('change', function (e) {
      var inp = e.target;
      if (inp.matches('input.amt') && inp.value !== inp.dataset.was) { inp.dataset.was = inp.value; save(inp, inp.value); }
    });
    grid.addEventListener('keydown', function (e) {
      if (!e.target.matches('input.amt')) return;
      if (e.key === 'Enter' || (e.key === 'ArrowDown') || e.key === 'ArrowUp') {
        e.preventDefault();
        var all = $$('input.amt', grid), i = all.indexOf(e.target);
        var next = all[e.key === 'ArrowUp' ? i - 1 : i + 1];
        if (e.target.value !== e.target.dataset.was) { e.target.dataset.was = e.target.value; save(e.target, e.target.value); }
        if (next) next.focus(); else e.target.blur();
      } else if (e.key === 'Escape') { e.target.value = e.target.dataset.was || ''; e.target.blur(); }
    });

    // The category sheet.
    var cs = $('#catsheet'), current = null;
    var fillCat = function (id) {
      var c = data.cats[id];
      if (!c) return;
      $$('[data-cs]', cs).forEach(function (el) { el.textContent = c[el.dataset.cs]; });
      var a = $('[data-cs=af]', cs); setClass(a, c.available); a.className = c.available < 0 ? 'neg' : c.available > 0 ? 'pos' : '';
      var inp = $('[data-csamt]', cs); if (document.activeElement !== inp) inp.value = c.b;
    };
    grid.addEventListener('click', function (e) {
      var b = e.target.closest('[data-catsheet]');
      if (!b) return;
      var row = b.closest('.bcat'), id = b.dataset.catsheet;
      current = id;
      $('#cattitle').textContent = row.dataset.name;
      $('[data-cstx]', cs).href = '/transactions?category=' + id + '&month=' + month;
      $('[data-csedit]', cs).href = '/categories#c' + id;
      var isIncome = !!row.dataset.income, other = grid.dataset.mode === 'tracking' ? '' : 'tb';
      $$('[data-csl]', cs).forEach(function (el) { el.textContent = el.dataset.csl.split('|')[isIncome ? 1 : 0]; });
      $('[data-csmove]', cs).hidden = isIncome;
      fillCat(id);
      var c = data.cats[id];
      var from = $('[data-mvfrom]', cs), to = $('[data-mvto]', cs);
      if (c.available < 0 && !isIncome) { from.value = other; to.value = id; $('[data-mvamt]', cs).value = (-c.available / 100).toFixed(2); $('[data-csmove]', cs).open = true; }
      else { from.value = id; to.value = other; $('[data-mvamt]', cs).value = ''; $('[data-csmove]', cs).open = false; }
      var q = $('[data-csquick]', cs), rec = $('[data-csrecent]', cs);
      q.innerHTML = ''; rec.innerHTML = '<li class="muted">Loading…</li>';
      fetch('/api/category/' + id + '/' + month, {credentials: 'same-origin'}).then(function (r) { return r.json(); }).then(function (j) {
        j.quick.forEach(function (x) {
          var chip = document.createElement('button');
          chip.type = 'button'; chip.className = 'chip'; chip.dataset.v = x.amount;
          chip.innerHTML = '<span></span><b></b>';
          chip.firstChild.textContent = x.label + ': '; chip.lastChild.textContent = x.f;
          q.appendChild(chip);
        });
        rec.innerHTML = '';
        if (!j.recent.length) rec.innerHTML = '<li class="muted">Nothing yet this month.</li>';
        j.recent.forEach(function (r) {
          var li = document.createElement('li');
          [r.date, r.payee, r.amount].forEach(function (t, i) { var s = document.createElement('span'); s.textContent = t; if (i !== 1) s.className = 'num' + (i === 0 ? ' muted' : ''); li.appendChild(s); });
          rec.appendChild(li);
        });
      }).catch(function () { rec.innerHTML = ''; });
      openDialog(cs);
    });
    cs.addEventListener('click', function (e) {
      var chip = e.target.closest('[data-csquick] .chip');
      if (chip) { var inp = $('[data-csamt]', cs); inp.value = chip.dataset.v; save({dataset: {amt: current}, classList: inp.classList}, chip.dataset.v); }
      if (e.target.closest('[data-mvgo]')) {
        var amt = $('[data-mvamt]', cs).value;
        post('/api/budget/move', {month: month, from: $('[data-mvfrom]', cs).value, to: $('[data-mvto]', cs).value, amount: amt})
          .then(function (p) { apply(p); $('[data-mvamt]', cs).value = ''; }).catch(function (err) { toast(err.message); });
      }
    });
    $('[data-csamt]', cs).addEventListener('change', function (e) { save({dataset: {amt: current}, classList: e.target.classList}, e.target.value); });
    $('[data-csamt]', cs).addEventListener('keydown', function (e) { if (e.key === 'Enter') { e.preventDefault(); e.target.blur(); } });
    cs.addEventListener('close', function () { current = null; });
  }

  // ---------- accounts: put them in your own order (arrows everywhere, dragging on a computer) ----------
  // The sidebar's account list follows the Accounts page's order straight away.
  var sideOrder = function () {
    var side = $$('[data-sideacct]');
    if (!side.length) return;
    var parent = side[0].parentNode, after = side[side.length - 1].nextSibling;
    $$('.acctline[data-acct]').forEach(function (l) {
      var a = $('[data-sideacct="' + l.dataset.acct + '"]');
      if (a) parent.insertBefore(a, after);
    });
  };
  $$('[data-acctgroup]').forEach(function (sec) {
    var btn = $('[data-reorder]', sec);
    if (!btn) return;
    var lines = function () { return $$('.acctline', sec); };
    var save = function () {
      post('/api/accounts/order', {ids: lines().map(function (l) { return +l.dataset.acct; })})
        .catch(function (err) { toast(err.message); });
      sideOrder();
    };
    var refresh = function () {
      var all = lines();
      all.forEach(function (l, i) {
        $('[data-move="-1"]', l).disabled = i === 0;
        $('[data-move="1"]', l).disabled = i === all.length - 1;
      });
    };
    btn.addEventListener('click', function () {
      var on = sec.classList.toggle('reordering');
      btn.lastChild.textContent = on ? 'Done' : 'Reorder';
      btn.classList.toggle('ghost', !on);
      lines().forEach(function (l) { l.draggable = on; });
      refresh();
    });
    sec.addEventListener('click', function (e) {
      if (!sec.classList.contains('reordering')) return;
      if (e.target.closest('.acctrow')) { e.preventDefault(); return; }
      var mv = e.target.closest('[data-move]');
      if (!mv) return;
      var line = mv.closest('.acctline'), dir = +mv.dataset.move;
      var other = dir < 0 ? line.previousElementSibling : line.nextElementSibling;
      if (!other || !other.classList.contains('acctline')) return;
      if (dir < 0) line.parentNode.insertBefore(line, other); else line.parentNode.insertBefore(other, line);
      refresh(); save(); mv.focus();
    });
    var dragging = null;
    sec.addEventListener('dragstart', function (e) {
      dragging = e.target.closest('.acctline');
      if (!dragging) return;
      dragging.classList.add('dragging');
      e.dataTransfer.effectAllowed = 'move';
      try { e.dataTransfer.setData('text/plain', dragging.dataset.acct); } catch (err) { /* old browsers */ }
    });
    sec.addEventListener('dragover', function (e) {
      if (!dragging) return;
      var over = e.target.closest('.acctline');
      e.preventDefault();
      if (!over || over === dragging) return;
      var r = over.getBoundingClientRect();
      over.parentNode.insertBefore(dragging, e.clientY > r.top + r.height / 2 ? over.nextElementSibling : over);
    });
    sec.addEventListener('dragend', function () {
      if (!dragging) return;
      dragging.classList.remove('dragging'); dragging = null;
      refresh(); save();
    });
  });

  // ---------- accounts: a credit card or loan balance is usually money owed ----------
  var kindSel = $('[data-kind]');
  if (kindSel) {
    var acctForm = kindSel.closest('form');
    kindSel.addEventListener('change', function () {
      var k = kindSel.value;
      $('[data-owing]', acctForm).hidden = !(k === 'credit' || k === 'loan');
      var off = k === 'investment' || k === 'loan';
      acctForm.querySelector('input[name=on_budget][value="' + (off ? '0' : '1') + '"]').checked = true;
    });
  }

  // ---------- rules ----------
  var ruleForm = $('[data-ruleform]');
  if (ruleForm) {
    var condSync = function (row) {
      var field = $('[data-cfield]', row).value, op = $('[data-cop]', row), val = $('[data-cval]', row), acct = $('[data-cacct]', row);
      var group = field === 'amount' ? 'amount' : field === 'account' ? 'account' : 'text';
      $$('option', op).forEach(function (o) { o.hidden = o.dataset.for !== group; o.disabled = o.dataset.for !== group; });
      if (op.selectedOptions[0] && op.selectedOptions[0].disabled) op.value = $$('option', op).filter(function (o) { return !o.disabled; })[0].value;
      acct.hidden = group !== 'account';
      val.hidden = group === 'account';
      if (group === 'account') { val.value = acct.value; }
      val.placeholder = group === 'amount' ? '0.00' : 'Text';
      val.inputMode = group === 'amount' ? 'decimal' : 'text';
    };
    var actSync = function (row) {
      var field = $('[data-afield]', row).value;
      var want = field === 'category' ? 'category' : field === 'cleared' ? 'cleared' : 'text';
      $$('[data-for]', $('[data-aval]', row)).forEach(function (el) { var on = el.dataset.for === want; el.disabled = !on; el.hidden = !on || el.type === 'hidden'; });
    };
    $$('[data-conds] .condrow', ruleForm).forEach(condSync);
    $$('[data-acts] .condrow', ruleForm).forEach(actSync);
    ruleForm.addEventListener('change', function (e) {
      var row = e.target.closest('.condrow');
      if (!row) return;
      if (e.target.matches('[data-cfield]')) condSync(row);
      if (e.target.matches('[data-cacct]')) $('[data-cval]', row).value = e.target.value;
      if (e.target.matches('[data-afield]')) actSync(row);
    });
    ruleForm.addEventListener('click', function (e) {
      var add = e.target.closest('[data-addcond], [data-addact]');
      if (add) {
        var box = $(add.matches('[data-addcond]') ? '[data-conds]' : '[data-acts]', ruleForm);
        var row = box.firstElementChild.cloneNode(true);
        $$('input:not([type=hidden])', row).forEach(function (i) { i.value = ''; });
        box.appendChild(row);
        if (add.matches('[data-addcond]')) condSync(row); else actSync(row);
      }
      var rm = e.target.closest('[data-rmrow]');
      if (rm) { var r = rm.closest('.condrow'); if (r.parentElement.children.length > 1) r.remove(); }
    });
  }

  // ---------- bills ----------
  // Adding a partner: start a new category for their half, or link the one already used for it.
  var addPartner = $('[data-addpartner]');
  if (addPartner) {
    var howSync = function () {
      var link = (addPartner.querySelector('input[name=how]:checked') || {}).value === 'link';
      if ($('[data-howlink]', addPartner)) $('[data-howlink]', addPartner).hidden = !link;
      $('[data-hownew]', addPartner).hidden = link;
    };
    addPartner.addEventListener('change', howSync);
    howSync();
  }

  // Mortgage history: a run of regular payments, or one lump sum.
  var histForm = $('[data-histform]');
  if (histForm) {
    var histSync = function () {
      var lump = (histForm.querySelector('input[name=kind]:checked') || {}).value === 'lump';
      $$('[data-histregular]', histForm).forEach(function (el) { el.hidden = lump; });
      $$('[data-histlump]', histForm).forEach(function (el) { el.hidden = !lump; });
      if (lump) histForm.elements.end.value = '';
    };
    histForm.addEventListener('change', histSync);
    histSync();
  }

  var billForm = $('[data-billform]');
  if (billForm) {
    var billSync = function () {
      var k = billForm.querySelector('input[name=kind]:checked').value;
      $('[data-to]', billForm).hidden = k !== 'transfer';
      $('[data-payee]', billForm).hidden = k === 'transfer';
      var sh = $('[data-share]', billForm); if (sh) sh.hidden = k === 'transfer';
    };
    billForm.addEventListener('change', billSync);
    billSync();
  }

  // ---------- categories and payees ----------
  document.addEventListener('click', function (e) {
    var b = e.target.closest('[data-editcat]');
    if (b) {
      var c = JSON.parse(b.dataset.editcat), d = $('#editcat'), el = d.querySelector('form').elements;
      el.id.value = c.id; el.name.value = c.name; el.group.value = c.group; el.hidden.checked = !!c.hidden;
      el.carry_negative.checked = !!c.carry; el.goal_type.value = c.goal_type; el.goal_amount.value = c.goal_amount;
      el.goal_month.value = c.goal_month; el.note.value = c.note; el.move_to.value = '';
      $$('option', el.move_to).forEach(function (o) { o.disabled = o.value === String(c.id); });
      $('[data-expenseonly]', d).hidden = !!c.income;
      goalSync(); openDialog(d);
    }
    var r = e.target.closest('[data-rename]');
    if (r) {
      var rd = $('#renamesheet'), rf = rd.querySelector('form').elements;
      rf.id.value = r.dataset.rename; rf.name.value = r.dataset.current;
      r.closest('details').open = false; openDialog(rd);
    }
    var p = e.target.closest('[data-editpayee]');
    if (p) {
      var pj = JSON.parse(p.dataset.editpayee), pd = $('#payeesheet'), pf = pd.querySelector('form').elements;
      pf.id.value = pj.id; pf.name.value = pj.name; pf.category_id.value = pj.category || '';
      openDialog(pd);
    }
  });
  var goalSel = $('[data-goaltype]');
  function goalSync() {
    if (!goalSel) return;
    var d = goalSel.closest('form');
    $('[data-goalfields]', d).hidden = !goalSel.value;
    $('[data-goalmonth]', d).hidden = goalSel.value !== 'by_date' && goalSel.value !== 'save';
  }
  if (goalSel) goalSel.addEventListener('change', goalSync);
  if (location.hash && /^#c\d+$/.test(location.hash)) {
    var target = $(location.hash + ' [data-editcat]');
    if (target) setTimeout(function () { target.click(); }, 200);
  }

  // ---------- installable app ----------
  var deferred = null;
  window.addEventListener('beforeinstallprompt', function (e) {
    deferred = e;
    $$('[data-install]').forEach(function (b) { b.hidden = false; });
  });
  document.addEventListener('click', function (e) {
    var b = e.target.closest('[data-install]');
    if (!b || !deferred) return;
    deferred.prompt();
    deferred.userChoice.finally(function () { deferred = null; $$('[data-install]').forEach(function (x) { x.hidden = true; }); });
  });
  window.addEventListener('appinstalled', function () { $$('[data-install]').forEach(function (b) { b.hidden = true; }); });
  if ('serviceWorker' in navigator && window.isSecureContext) {
    registerSW('/sw.js').catch(function () {});
  }

  // Service worker with forced updates: check for a new version whenever the app is opened or brought back
  // to the front, and once a new version takes over, reload the page so it runs the new files (not while
  // someone is typing in a box: then it waits until the app is next brought back).
  function registerSW(url, opts) {
    var had = !!navigator.serviceWorker.controller, pending = false;
    function busy() { var a = document.activeElement; return a && /INPUT|TEXTAREA|SELECT/.test(a.tagName) || !!document.querySelector('dialog[open]'); }
    function tryReload() {
      if (pending && document.visibilityState === 'visible' && !busy()) { pending = false; location.reload(); }
    }
    navigator.serviceWorker.addEventListener('controllerchange', function () { if (had) { pending = true; tryReload(); } had = true; });
    document.addEventListener('visibilitychange', tryReload);
    return navigator.serviceWorker.register(url, Object.assign({updateViaCache: 'none'}, opts || {})).then(function (reg) {
      document.addEventListener('visibilitychange', function () {
        if (document.visibilityState === 'visible') reg.update().catch(function () {});
      });
      return reg;
    });
  }

  // On an iPhone or iPad, an app added to the Home Screen keeps the icon it was added with: iOS never
  // updates it. After a colour change there, say how to get the icon in the new colour.
  function iosIconTip(after) {
    if (navigator.standalone !== true || !after || document.querySelector('.iostip')) return;
    var p = document.createElement('p');
    p.className = 'muted iostip';
    p.style.marginTop = '10px';
    p.textContent = 'On iPhone the Home Screen icon keeps its old colour. To get the new one, press and hold the app ' +
      'on your Home Screen, choose Remove App, then open this site in Safari and pick Share, then Add to Home Screen.';
    after.insertAdjacentElement('afterend', p);
  }

  // ---------- savings goals ----------
  (function () {
    var f = $('[data-goalform]');
    if (!f) return;
    var name = f.elements.name, target = f.elements.target, by = f.elements.by_month, monthly = $('[data-monthly]', f);
    var labels = $$('input[name=kind]', f).map(function (r) { return r.dataset.label; });
    function amt(v) { var n = parseFloat(String(v || '').replace(/[^0-9.\-]/g, '')); return isNaN(n) ? 0 : n; }
    function kind() {
      var r = $('input[name=kind]:checked', f);
      $$('.kindchip', f).forEach(function (c) { c.classList.toggle('on', c.contains(r)); });
      $$('[data-forkind]', f).forEach(function (el) { el.hidden = !r || el.dataset.forkind !== r.value; });
      // A name still the default follows the kind ("Savings target" stays blank: name it yourself).
      if (r && (!name.value || labels.indexOf(name.value) >= 0)) name.value = r.value === 'savings' ? '' : r.dataset.label;
    }
    function hint() {
      // With a date and no monthly amount, show what a month it takes as the monthly placeholder.
      var t = amt(target.value) - amt(monthly.dataset.saved), m = by.value, now = monthly.dataset.month;
      if (!m || t <= 0 || m < now) { monthly.placeholder = '0.00'; return; }
      var n = (parseInt(m.slice(0, 4), 10) - parseInt(now.slice(0, 4), 10)) * 12 + parseInt(m.slice(5, 7), 10) - parseInt(now.slice(5, 7), 10) + 1;
      monthly.placeholder = (Math.ceil(t / n * 100) / 100).toFixed(2) + ' needed';
    }
    $$('input[name=kind]', f).forEach(function (r) { r.addEventListener('change', kind); });
    $$('[data-target]', f).forEach(function (b) { b.addEventListener('click', function () { target.value = b.dataset.target; hint(); }); });
    [target, by].forEach(function (el) { el.addEventListener('input', hint); });
    $$('.kindchip', f).forEach(function (c) { c.classList.toggle('on', !!$('input:checked', c)); });
    hint();
  })();

  // What this device kept belongs to one person: if someone else signs in here, forget it.
  (function () {
    var who = document.body.dataset.who;
    if (!who) return;
    try {
      var was = localStorage.getItem('budget-owner');
      localStorage.setItem('budget-owner', who);
      if (was && was !== who && window.caches) caches.keys().then(function (k) { k.forEach(function (n) { if (n.indexOf('budget-') === 0) caches.delete(n); }); });
    } catch (e) { /* no storage */ }
  })();
})();
