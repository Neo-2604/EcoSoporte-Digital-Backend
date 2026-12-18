(() => {
  const form = document.querySelector('#ecoForm');
  const input = form.querySelector('input');
  const log = document.querySelector('#dialog');
  const buttons = document.querySelectorAll('.eco button');

  function add(parent, tag, text, className = '') {
    const el = document.createElement(tag);
    el.className = className;
    el.textContent = text;
    parent.append(el);
    return el;
  }

  function message(text, mine = false) {
    const box = add(log, 'div', '', mine ? 'message ask' : 'message');
    add(box, 'b', mine ? 'Tú' : 'EcoIA');
    return add(box, 'p', text);
  }

  function showTicket(ticket) {
    const link = add(log, 'a', '', 'result');
    link.href = ticket.href;
    add(link, 'span', ticket.code, 'ticket-code');
    add(link, 'span', 'Prioridad ' + ticket.priority, 'priority ' + ticket.priority.toLowerCase());
    const status = ticket.status.toLowerCase().replaceAll(' ', '-');
    add(link, 'span', ticket.status, 'status status-' + status);
  }

  document.querySelectorAll('.eco [data-query]').forEach(button => {
    button.onclick = () => {
      input.setCustomValidity("");
      input.value = button.dataset.query;
      form.requestSubmit();
    };
  });
  document.querySelector('.eco [data-find]').onclick = () => {
    input.value = 'Ticket #';
    input.focus();
    input.setSelectionRange(input.value.length, input.value.length);
  };

  form.onsubmit = async event => {
    event.preventDefault();
    const question = input.value.trim().replace(/^ticket\s*#\s*(?=TCK-|#)/i, "");
    if (!question || input.disabled) return;
    if (/^ticket\s*#$/i.test(question)) {
      input.setCustomValidity('Escribe el número del ticket después de #.');
      input.reportValidity();
      return;
    }
    input.value = '';
    input.disabled = true;
    buttons.forEach(b => b.disabled = true);
    message(question, true);
    const answer = message('Consultando…');
    log.scrollTop = log.scrollHeight;
    try {
      const res = await fetch(form.action, {
        method: 'POST', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({message: question}), signal: AbortSignal.timeout(30000)
      });
      if (res.redirected) { location.reload(); return; }
      const data = await res.json();
      answer.textContent = data.answer || 'No se pudo completar la consulta.';
      for (const ticket of data.tickets || []) showTicket(ticket);
    } catch {
      answer.textContent = 'No se pudo completar la consulta. Inténtalo de nuevo.';
    } finally {
      buttons.forEach(b => b.disabled = false);
      input.disabled = false;
      input.focus({preventScroll: true});
      log.scrollTop = Math.min(log.scrollHeight, answer.parentElement.getBoundingClientRect().top
        - log.getBoundingClientRect().top + log.scrollTop);
      log.scrollIntoView({block: 'nearest'});
    }
  };
  input.oninput = () => input.setCustomValidity('');
})();
