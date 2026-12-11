const panel = document.querySelector("[data-suggestion-url]");
const form = panel.closest("form");
const suggestButton = panel.querySelector("[data-suggest]");
const applyButton = panel.querySelector("[data-suggest-apply]");
const message = panel.querySelector("[data-suggest-message]");
const result = panel.querySelector("[data-suggest-result]");
const reason = panel.querySelector("[data-suggest-reason]");
const outputs = Array.from(result.querySelectorAll("[data-field]"));
const sourceFields = ["title", "description", "company_id"];
let pending = null;
let suggestion = null;

function showMessage(text) {
  message.hidden = !text;
  message.textContent = text;
}

function clearSuggestion() {
  pending?.abort();
  pending = null;
  suggestion = null;
  result.hidden = true;
  suggestButton.disabled = false;
  showMessage("");
}

sourceFields.forEach((name) => form.elements[name].addEventListener("input", clearSuggestion));

suggestButton.addEventListener("click", async () => {
  clearSuggestion();
  const data = new URLSearchParams(sourceFields.map((name) => [name, form.elements[name].value.trim()]));
  if (!data.get("title") && !data.get("description")) {
    showMessage("Escribe el asunto o la descripción para buscar casos similares.");
    form.elements.title.focus();
    return;
  }

  const request = new AbortController();
  pending = request;
  suggestButton.disabled = true;
  showMessage("Buscando casos similares…");

  try {
    const response = await fetch(panel.dataset.suggestionUrl, {
      method: "POST",
      body: data,
      signal: request.signal,
      redirect: "error",
    });
    const payload = await response.json();
    if (pending !== request) return;
    if (payload.ready === false) {
      showMessage(payload.reason);
      return;
    }
    if (!response.ok || payload.ready !== true) {
      throw new Error("Sugerencia no disponible");
    }

    suggestion = payload;
    outputs.forEach((node) => {
      node.textContent = payload[node.dataset.field];
    });
    const matches = payload.match_count === 1 ? "1 caso similar" : `${payload.match_count} casos similares`;
    reason.textContent = `Coincidencias en ${matches}. Términos en común: ${payload.terms.join(", ")}.`;
    result.hidden = false;
    showMessage("Sugerencia disponible. Revísala antes de aplicarla.");
  } catch {
    if (pending === request) {
      showMessage("No se pudo obtener la sugerencia. Intenta de nuevo o clasifica el ticket manualmente.");
    }
  } finally {
    if (pending === request) {
      pending = null;
      suggestButton.disabled = false;
    }
  }
});

applyButton.addEventListener("click", () => {
  if (!suggestion) return;
  outputs.forEach(({dataset}) => {
    const field = form.elements[dataset.field];
    field.value = suggestion[dataset.field];
    field.dispatchEvent(new Event("change", {bubbles: true}));
  });
  showMessage("Sugerencia aplicada. Puedes editar los campos antes de crear la solicitud.");
});
