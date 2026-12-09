/* Bodega (inventario): planilla editable, ventana rápida de movimientos y ayudas del formulario
   (− / + en la cantidad, atajos, motivos sugeridos, vista previa del stock que quedará y fecha de compra). */
(function () {
  "use strict";
  const SUMAN = ["ENTRADA", "AJUSTE_POSITIVO"];
  const CON_MOTIVO = ["AJUSTE_POSITIVO", "AJUSTE_NEGATIVO"];
  const datosMateriales = (function () {
    const el = document.getElementById("datos-materiales");
    try { return el ? JSON.parse(el.textContent) : {}; } catch (e) { return {}; }
  })();

  function numero(valor) {
    const n = parseFloat(String(valor || "").replace(",", "."));
    return isNaN(n) ? null : n;
  }
  function formato(n) { return n.toLocaleString("es-EC", {maximumFractionDigits: 2}); }

  // ------------------------------------------------------------------ formulario de movimiento
  function tipoElegido(form) {
    const marcado = form.querySelector("input[name=tipo]:checked");
    return marcado ? marcado.value : "";
  }

  function actualizar(form) {
    const tipo = tipoElegido(form);
    const stock = numero(form.dataset.stock);
    const minimo = numero(form.dataset.minimo) || 0;
    const unidad = form.dataset.unidad || "";
    const cantidad = numero(form.querySelector("input[name=cantidad]").value);

    // Atajos y motivos sugeridos: solo los que aplican al tipo elegido.
    form.querySelectorAll("[data-para]").forEach(function (b) {
      b.hidden = !!tipo && b.dataset.para.split(" ").indexOf(tipo) === -1;
    });
    const obligatorio = CON_MOTIVO.indexOf(tipo) !== -1;
    form.querySelectorAll("[data-motivo-obligatorio]").forEach(function (el) { el.classList.toggle("d-none", !obligatorio); });
    form.querySelectorAll("[data-motivo-opcional]").forEach(function (el) { el.classList.toggle("d-none", obligatorio); });

    const previa = form.querySelector("[data-vista-previa]");
    if (!previa) return;
    const antes = previa.querySelector("[data-antes]");
    const despues = previa.querySelector("[data-despues]");
    const aviso = previa.querySelector("[data-aviso]");
    previa.classList.remove("ok", "bajo", "error");
    if (stock === null) {
      antes.textContent = "—"; despues.textContent = "—";
      aviso.textContent = "Elija un material para ver cómo queda el stock.";
      return;
    }
    antes.textContent = formato(stock) + " " + unidad;
    if (!tipo || cantidad === null || cantidad <= 0) {
      despues.textContent = "—"; aviso.textContent = "";
      return;
    }
    const resultado = SUMAN.indexOf(tipo) !== -1 ? stock + cantidad : stock - cantidad;
    despues.textContent = formato(resultado) + " " + unidad;
    if (resultado < 0) {
      previa.classList.add("error");
      aviso.textContent = "No alcanza: solo hay " + formato(stock) + ".";
    } else if (resultado <= minimo) {
      previa.classList.add("bajo");
      aviso.textContent = "Quedará en o bajo el mínimo (" + formato(minimo) + "): se avisará a los administradores.";
    } else {
      previa.classList.add("ok");
      aviso.textContent = "";
    }
  }

  function elegirMaterial(form, select) {
    const datos = datosMateriales[select.value];
    form.dataset.stock = datos ? datos.stock : "";
    form.dataset.minimo = datos ? datos.minimo : "";
    form.dataset.unidad = datos ? datos.unidad : "";
    const elegido = form.querySelector("[data-material-elegido]");
    if (elegido) {
      elegido.hidden = !datos;
      if (datos) elegido.textContent = datos.categoria + " · hay " + formato(datos.stock) + " " + datos.unidad + " · mínimo " + formato(datos.minimo);
    }
    actualizar(form);
  }

  // ------------------------------------------------------------------ fecha de compra (Hoy, Ayer… y la fecha en palabras)
  function dosCifras(n) { return (n < 10 ? "0" : "") + n; }
  function iso(d) { return d.getFullYear() + "-" + dosCifras(d.getMonth() + 1) + "-" + dosCifras(d.getDate()); }
  function hoy() { const d = new Date(); d.setHours(0, 0, 0, 0); return d; }

  function describirFecha(caja) {
    const campo = caja.querySelector("input[type=date]");
    const texto = caja.querySelector("[data-fecha-texto]");
    if (!campo || !texto) return;
    let dias = null;
    texto.classList.remove("text-danger", "text-warning-emphasis");
    if (!campo.value) {
      texto.textContent = "Elija el día en que se compró (el de la factura).";
    } else {
      const p = campo.value.split("-").map(Number);
      const fecha = new Date(p[0], p[1] - 1, p[2]);
      dias = Math.round((hoy() - fecha) / 86400000);
      const larga = fecha.toLocaleDateString("es-EC", {weekday: "long", day: "numeric", month: "long", year: "numeric"});
      if (dias < 0) {
        texto.textContent = "El " + larga + " todavía no llega: la fecha de compra no puede ser futura.";
        texto.classList.add("text-danger");
      } else if (dias === 0) {
        texto.textContent = "Compra de hoy, " + larga + ". Si se compró otro día, cámbielo aquí: así se calcula bien cuánto dura.";
        texto.classList.add("text-warning-emphasis");
      } else {
        texto.textContent = "Compra del " + larga + " (" + (dias === 1 ? "ayer" : "hace " + dias + " días") + ").";
      }
    }
    caja.querySelectorAll("[data-dias-atras]").forEach(function (b) {
      const elegido = dias !== null && Number(b.dataset.diasAtras) === dias;
      b.classList.toggle("active", elegido);
      b.setAttribute("aria-pressed", elegido ? "true" : "false");
    });
  }

  document.addEventListener("click", function (e) {
    const boton = e.target.closest && e.target.closest("[data-fecha-compra] [data-dias-atras]");
    if (!boton) return;
    const caja = boton.closest("[data-fecha-compra]");
    const campo = caja.querySelector("input[type=date]");
    const fecha = hoy();
    fecha.setDate(fecha.getDate() - Number(boton.dataset.diasAtras));
    campo.value = iso(fecha);
    campo.classList.remove("is-invalid");
    describirFecha(caja);
  });
  ["input", "change"].forEach(function (evento) {
    document.addEventListener(evento, function (e) {
      const caja = e.target.closest && e.target.closest("[data-fecha-compra]");
      if (caja) describirFecha(caja);
    });
  });

  function preparar(raiz) {
    (raiz || document).querySelectorAll("[data-fecha-compra]").forEach(describirFecha);
    (raiz || document).querySelectorAll("form[data-movimiento]").forEach(function (form) {
      const select = form.querySelector("select[name=material]");
      if (select) elegirMaterial(form, select); else actualizar(form);
    });
  }

  document.addEventListener("click", function (e) {
    const form = e.target.closest("form[data-movimiento]");
    if (!form) return;
    const campo = form.querySelector("input[name=cantidad]");
    const paso = e.target.closest("[data-paso]");
    const atajo = e.target.closest("[data-cantidad]");
    const motivo = e.target.closest("[data-motivo]");
    if (paso) {
      const nuevo = Math.max(0, (numero(campo.value) || 0) + Number(paso.dataset.paso));
      campo.value = nuevo || "";
    } else if (atajo) {
      campo.value = atajo.dataset.cantidad === "todo" ? (numero(form.dataset.stock) || "") : atajo.dataset.cantidad;
    } else if (motivo) {
      const entrada = form.querySelector("input[name=motivo]");
      entrada.value = motivo.dataset.motivo;
      entrada.focus();
    } else {
      return;
    }
    actualizar(form);
  });

  document.addEventListener("input", function (e) {
    const form = e.target.closest && e.target.closest("form[data-movimiento]");
    if (form) actualizar(form);
  });
  document.addEventListener("change", function (e) {
    const form = e.target.closest && e.target.closest("form[data-movimiento]");
    if (!form) return;
    if (e.target.name === "material") elegirMaterial(form, e.target); else actualizar(form);
  });

  // Filtro de la lista de materiales del formulario completo (escribe y la lista se reduce).
  document.addEventListener("input", function (e) {
    if (!e.target.matches || !e.target.matches("[data-filtrar-select]")) return;
    const select = document.getElementById(e.target.dataset.filtrarSelect);
    const texto = e.target.value.trim().toLowerCase();
    let primera = null;
    Array.from(select.options).forEach(function (op) {
      if (!op.value) return;
      const visible = !texto || op.text.toLowerCase().indexOf(texto) !== -1;
      op.hidden = !visible;
      if (visible && !primera) primera = op;
    });
    const actual = select.selectedOptions[0];
    if (texto && primera && (!actual || !actual.value || actual.hidden)) {
      select.value = primera.value;
      select.dispatchEvent(new Event("change", {bubbles: true}));
    }
  });

  // ------------------------------------------------------------------ ventana rápida
  const modal = document.getElementById("modal-movimiento");
  if (modal) {
    const cuerpo = document.getElementById("modal-movimiento-cuerpo");
    const cargando = cuerpo.innerHTML;
    modal.addEventListener("hidden.bs.modal", function () { cuerpo.innerHTML = cargando; delete modal.dataset.abierta; });
    modal.addEventListener("shown.bs.modal", function () { modal.dataset.abierta = "1"; });
    document.body.addEventListener("htmx:afterSwap", function (e) {
      if (e.detail.target !== cuerpo) return;
      preparar(cuerpo);
      // El cursor va directo a la cantidad (o al primer error).
      const campo = cuerpo.querySelector("[aria-invalid=true]") || cuerpo.querySelector("input[name=cantidad]");
      if (!campo) return;
      const enfocar = function () { campo.focus(); if (campo.select) campo.select(); };
      // Si la ventana aún se está abriendo, Bootstrap movería el foco después: se espera a que termine.
      if (modal.dataset.abierta) enfocar(); else modal.addEventListener("shown.bs.modal", enfocar, {once: true});
    });
    document.body.addEventListener("inventarioActualizado", function () {
      const instancia = bootstrap.Modal.getInstance(modal);
      if (instancia) instancia.hide();
      const filtros = document.getElementById("filtros-bodega");
      if (filtros) htmx.trigger(filtros, "submit");
    });
  }

  // ------------------------------------------------------------------ planilla editable (como el Excel)
  // Cada fila se envía sola al cambiar una celda (htmx, hx-trigger=change). La respuesta trae un evento
  // «planillaFila» con lo guardado: aquí se pintan los valores, los cálculos y los errores sin recargar.
  const tabla = document.getElementById("tabla-materiales");

  function estadoDe(stock, minimo) {
    if (stock <= 0) return "AGOTADO";
    return stock <= minimo ? "REABASTECER" : "OK";
  }
  function pintarEstado(celda, estado) {
    if (!celda) return;
    celda.textContent = estado;
    celda.classList.remove("estado-agotado", "estado-reabastecer", "estado-ok");
    celda.classList.add("estado-" + estado.toLowerCase());
  }
  // Mientras se escribe, «Cantidad a comprar» y «Estado» cambian al momento (como las fórmulas del Excel).
  function recalcular(fila) {
    const stock = numero(fila.querySelector("[name=stock]").value);
    const minimo = numero(fila.querySelector("[name=minimo]").value) || 0;
    if (stock === null) return;
    const comprar = fila.querySelector("[data-celda=comprar]");
    if (comprar) comprar.textContent = formato(Math.max(minimo - stock, 0));
    pintarEstado(fila.querySelector("[data-celda=estado]"), estadoDe(stock, minimo));
  }
  function mostrarErrores(fila, errores) {
    fila.querySelectorAll(".is-invalid").forEach(function (el) { el.classList.remove("is-invalid"); el.removeAttribute("aria-invalid"); });
    const caja = fila.querySelector("[data-error]");
    const mensajes = [];
    Object.keys(errores || {}).forEach(function (campo) {
      const el = fila.querySelector("[name=" + campo + "]");
      if (el) { el.classList.add("is-invalid"); el.setAttribute("aria-invalid", "true"); }
      mensajes.push(errores[campo]);
    });
    if (caja) { caja.textContent = mensajes.join(" "); caja.hidden = !mensajes.length; }
  }
  function detalle(e) { return e.detail && e.detail.value !== undefined ? e.detail.value : e.detail; }

  if (tabla) {
    document.body.addEventListener("input", function (e) {
      const fila = e.target.closest && e.target.closest("tr[data-fila]");
      if (fila && (e.target.name === "stock" || e.target.name === "minimo")) recalcular(fila);
    });
    // Columna «Comprado»: mientras se escribe la fecha a mano el navegador la da por cambiada en cada número
    // (año 0002, 0020…), así que se guarda al salir de la celda. Elegida en el calendario se guarda al momento.
    function fechaLista(campo) {
      if (campo.value === campo.dataset.enviada) return;
      campo.dataset.enviada = campo.value;
      campo.dispatchEvent(new Event("fechaLista", {bubbles: true}));
    }
    function esFechaDeFila(el) { return el && el.type === "date" && el.closest && el.closest("tr[data-fila]"); }
    document.body.addEventListener("focusin", function (e) {
      if (esFechaDeFila(e.target)) { e.target.dataset.enviada = e.target.value; delete e.target.dataset.tecleando; }
    });
    document.body.addEventListener("keydown", function (e) {
      if (esFechaDeFila(e.target) && /^[0-9]$|Backspace|Delete|ArrowUp|ArrowDown/.test(e.key)) e.target.dataset.tecleando = "1";
    }, true);
    document.body.addEventListener("change", function (e) {
      if (esFechaDeFila(e.target) && !e.target.dataset.tecleando) fechaLista(e.target);
    });
    document.body.addEventListener("focusout", function (e) {
      if (esFechaDeFila(e.target)) fechaLista(e.target);
    });

    // Lo que había antes de editar, para deshacer con Esc.
    document.body.addEventListener("focusin", function (e) {
      if (e.target.closest && e.target.closest(".planilla-editable") && e.target.name) e.target.dataset.antes = e.target.value;
    });

    document.body.addEventListener("planillaFila", function (e) {
      const d = detalle(e);
      const fila = document.querySelector("tr[data-fila='" + d.pk + "']");
      if (!fila) return;
      (d.corregir || []).forEach(function (campo) {
        const el = fila.querySelector("[name=" + campo + "]");
        if (el && document.activeElement !== el) el.value = d.valores[campo];
      });
      if (d.ok) {
        const c = d.calculado;
        fila.querySelector("[data-celda=comprar]").textContent = c.comprar;
        pintarEstado(fila.querySelector("[data-celda=estado]"), c.estado);
        fila.querySelector("[data-celda=registrado]").textContent = c.registrado;
        fila.querySelector("[data-celda=responsable]").textContent = c.responsable;
        const saque = fila.querySelector("[data-saque]");
        if (saque) saque.disabled = numero(d.valores.stock) <= 0;
        fila.classList.remove("fila-guardada");
        void fila.offsetWidth;  // reinicia la animación
        fila.classList.add("fila-guardada");
      } else {
        recalcular(fila);
      }
      mostrarErrores(fila, d.errores);
    });

    document.body.addEventListener("planillaNueva", function (e) {
      const d = detalle(e);
      const fila = document.querySelector("tr[data-nueva]");
      if (!fila) return;
      mostrarErrores(fila, d.errores);
      if (d.ok) sessionStorage.setItem("cf-planilla-nueva", "1");
    });
    // Después de agregar un producto la tabla se recarga: el cursor vuelve a la fila nueva para seguir escribiendo.
    document.body.addEventListener("htmx:afterSwap", function (e) {
      if (e.detail.target !== tabla) return;
      let volver = false;
      try { volver = sessionStorage.getItem("cf-planilla-nueva") === "1"; sessionStorage.removeItem("cf-planilla-nueva"); } catch (err) {}
      const campo = volver && tabla.querySelector("tr[data-nueva] [name=categoria]");
      if (campo) campo.focus();
    });
    document.body.addEventListener("htmx:responseError", function (e) {
      const fila = e.detail.elt && e.detail.elt.closest && e.detail.elt.closest("tr[data-fila], tr[data-nueva]");
      if (fila) mostrarErrores(fila, {"__all__": "No se pudo guardar (revise la conexión) y vuelva a intentarlo."});
    });

    // Teclado como en Excel: Enter baja a la misma columna de la fila siguiente, Esc deshace la celda.
    document.body.addEventListener("keydown", function (e) {
      const el = e.target;
      if (!el.closest || !el.closest(".planilla-editable") || !el.name) return;
      const fila = el.closest("tr");
      if (e.key === "Escape" && el.dataset.antes !== undefined) {
        el.value = el.dataset.antes;
        if (fila.dataset.fila) recalcular(fila);
        el.select && el.select();
        return;
      }
      if (e.key !== "Enter" || el.tagName === "SELECT") return;
      e.preventDefault();
      if (fila.hasAttribute("data-nueva")) {
        fila.querySelector("[data-agregar]").click();
        return;
      }
      const columna = Array.prototype.indexOf.call(fila.children, el.closest("td"));
      let siguiente = e.shiftKey ? fila.previousElementSibling : fila.nextElementSibling;
      if (!siguiente && !e.shiftKey) siguiente = tabla.querySelector("tr[data-nueva]");
      const destino = siguiente && siguiente.children[columna] && siguiente.children[columna].querySelector("input, select");
      if (destino) { destino.focus(); if (destino.select) destino.select(); } else { el.blur(); }
    });
  }

  // «/» lleva al buscador de la bodega.
  document.addEventListener("keydown", function (e) {
    if (e.key !== "/" || e.ctrlKey || e.metaKey || e.altKey) return;
    const activo = document.activeElement;
    if (activo && (activo.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(activo.tagName))) return;
    const buscador = document.getElementById("busqueda");
    if (buscador) { e.preventDefault(); buscador.focus(); buscador.select(); }
  });

  preparar(document);
})();
