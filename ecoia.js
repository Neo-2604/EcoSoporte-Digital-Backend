(() => {
  const form = document.querySelector('#ecoForm');
  const input = form.querySelector('input');
  const log = document.querySelector('#dialog');
  const buttons = document.querySelectorAll('.eco button');
  function add(tag, text) {
    const el = document.createElement(tag);
    el.textContent = text;
    log.append(el);
    return el;
  }
  document.querySelectorAll('.eco nav button').forEach(button => {
    button.onclick = () => { input.value = button.textContent; form.requestSubmit(); };
  });
  form.onsubmit = async event => {
    event.preventDefault();
    const message = input.value.trim();
    if (!message || input.disabled) return;
    input.value = '';
    input.disabled = true;
    buttons.forEach(b => b.disabled = true);
    add('p', message).className = 'ask';
    const answer = add('p', 'Consultando…');
    log.scrollTop = log.scrollHeight;
    try {
      const res = await fetch(form.action, {
        method: 'POST', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({message}), signal: AbortSignal.timeout(30000)
      });
      if (res.redirected) { location.reload(); return; }
      const data = await res.json();
      answer.textContent = data.answer;
      for (const t of data.tickets || []) {
        add('a', [t.code, t.status, 'Prioridad ' + t.priority].join(' · ')).href = t.href;
      }
    } catch {
      answer.textContent = 'No se pudo completar la consulta. Inténtalo de nuevo.';
    } finally {
      buttons.forEach(b => b.disabled = false);
      input.disabled = false;
      input.focus();
      answer.scrollIntoView({block: 'nearest'});
    }
  };
})();
