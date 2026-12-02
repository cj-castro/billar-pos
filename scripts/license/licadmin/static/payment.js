(function () {
  var sel = document.getElementById('plan-select');
  var qty = document.getElementById('cantidad');
  var info = document.getElementById('months-info');
  var amount = document.getElementById('amount');
  if (!sel || !qty || !info || !amount) { return; }
  function money(cents) {
    var whole = Math.floor(cents / 100), frac = cents % 100;
    return String(whole).replace(/\B(?=(\d{3})+(?!\d))/g, ',') + (frac ? '.' + ('0' + frac).slice(-2) : '');
  }
  var manual = document.getElementById('manual-months');
  var covers = document.getElementById('plan-months');
  function update() {
    var opt = sel.options[sel.selectedIndex];
    var hasPlan = !!(opt && opt.getAttribute('data-months'));
    if (manual) { manual.hidden = hasPlan; }  // con plan, los meses los calcula el plan
    if (covers) { covers.hidden = !hasPlan; }
    var n = parseInt(qty.value, 10);
    if (!opt || !opt.getAttribute('data-months') || !(n >= 1)) {
      info.textContent = '—';
      amount.placeholder = '1,500';
      return;
    }
    var months = parseInt(opt.getAttribute('data-months'), 10) * n;
    info.textContent = months + (months === 1 ? ' mes' : ' meses');
    amount.placeholder = money(parseInt(opt.getAttribute('data-price'), 10) * n);
  }
  sel.addEventListener('change', update);
  qty.addEventListener('input', update);
  update();
})();
