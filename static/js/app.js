document.addEventListener("DOMContentLoaded", () => {
  const publicToggle = document.getElementById("publicMenuToggle");
  if (publicToggle) {
    const publicNav = document.getElementById("publicNav");
    publicToggle.setAttribute("aria-controls", publicNav.id);
    publicToggle.setAttribute("aria-expanded", "false");
    publicToggle.addEventListener("click", () => {
      const open = publicNav.classList.toggle("open");
      publicToggle.setAttribute("aria-expanded", String(open));
    });
  }

  document.querySelectorAll("[data-toggle-password]").forEach((button) => {
    button.addEventListener("click", () => {
      const field = document.getElementById(button.dataset.togglePassword);
      const visible = field.type === "password";
      field.type = visible ? "text" : "password";
      button.setAttribute("aria-label", visible ? "Ocultar contraseña" : "Mostrar contraseña");
    });
  });

  document.querySelectorAll("[data-theme-toggle]").forEach((button) => {
    function updateLabel() {
      const light = !document.body.classList.contains("dark");
      const label = light ? "Activar modo oscuro" : "Activar modo claro";
      button.setAttribute("aria-label", label);
      button.title = label;
    }
    button.addEventListener("click", () => {
      const dark = document.body.classList.toggle("dark");
      try {
        localStorage.setItem("ecosoporte-theme", dark ? "dark" : "light");
      } catch {}
      updateLabel();
    });
    updateLabel();
  });

  document.querySelectorAll(".flash-wrap .flash").forEach((notice) => {
    setTimeout(() => notice.remove(), 6500);
  });
});
