// Nuvempry — comportamiento solo para pantallas < 768px. En escritorio no hace nada.
(function () {
  var mq = window.matchMedia("(max-width: 767.98px)");
  var raiz = document.documentElement;
  var CLASE = "menu-movil-abierto";
  var fondo = null;
  var abiertoPorTour = false;

  function botonMenu() { return document.getElementById("btn-sidebar"); }

  function sincronizarAria() {
    var b = botonMenu();
    if (b && mq.matches) b.setAttribute("aria-expanded", String(raiz.classList.contains(CLASE)));
  }

  function asegurarFondo() {
    if (fondo || !document.body) return;
    fondo = document.createElement("div");
    fondo.className = "nv-movil-backdrop";
    fondo.setAttribute("aria-hidden", "true");
    document.body.appendChild(fondo);
  }

  function abrir() { asegurarFondo(); raiz.classList.add(CLASE); sincronizarAria(); }
  function cerrar() { raiz.classList.remove(CLASE); abiertoPorTour = false; sincronizarAria(); }

  // Fase de captura: se ejecuta ANTES que el listener de app.js del botón Menú
  document.addEventListener("click", function (e) {
    if (!mq.matches) return;
    if (e.target.closest("#btn-sidebar")) {
      e.stopImmediatePropagation();
      e.preventDefault();
      raiz.classList.contains(CLASE) ? cerrar() : abrir();
      return;
    }
    if (e.target.closest(".nv-movil-backdrop")) { cerrar(); return; }
    if (e.target.closest(".sidebar .nav-nv a")) cerrar();
  }, true);

  document.addEventListener("keydown", function (e) {
    if (e.key === "Escape" && raiz.classList.contains(CLASE)) cerrar();
  });

  // Al pasar a escritorio (girar tablet, agrandar ventana) se limpia todo
  mq.addEventListener("change", function (ev) { if (!ev.matches) cerrar(); });

  // Tour guiado: si resalta algo dentro del menú, abrirlo; si deja de hacerlo, cerrarlo
  document.addEventListener("DOMContentLoaded", function () {
    sincronizarAria();
    new MutationObserver(function () {
      if (!mq.matches) return;
      var enMenu = document.querySelector(".sidebar .nv-tour-highlight");
      if (enMenu && !raiz.classList.contains(CLASE)) { abrir(); abiertoPorTour = true; }
      else if (!enMenu && abiertoPorTour) { cerrar(); }
    }).observe(document.body, { subtree: true, attributes: true, attributeFilter: ["class"] });
  });
})();