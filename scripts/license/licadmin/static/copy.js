(function () {
  var btn = document.getElementById('copy-btn');
  if (!btn) { return; }
  btn.addEventListener('click', function () {
    var box = document.getElementById(btn.getAttribute('data-target'));
    var msg = document.getElementById('copy-msg');
    function done(ok) { msg.textContent = ok ? 'Copiado.' : 'No se pudo copiar: selecciona el texto y copia a mano.'; }
    box.focus();
    box.select();
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(box.value).then(function () { done(true); }, function () { done(false); });
    } else {
      try { done(document.execCommand('copy')); } catch (e) { done(false); }
    }
  });
})();
