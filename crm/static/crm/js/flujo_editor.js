/* CRM Econotec — Editor visual de flujos (cajas conectadas, zoom, arrastre) y simulador «Probar flujo».
   Sin librerías externas. El grafo se guarda como {nodos: {id: {tipo, x, y, config}}, conexiones: [{de, salida, a}]}. */
(function () {
  "use strict";
  const $ = (s, el) => (el || document).querySelector(s);
  const $$ = (s, el) => Array.from((el || document).querySelectorAll(s));
  const csrf = () => (document.querySelector('meta[name="csrf-token"]') || {}).content || "";
  const esc = t => String(t == null ? "" : t).replace(/[&<>"]/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
  const corto = (t, n) => { t = String(t || ""); return t.length > n ? t.slice(0, n - 1) + "…" : t; };

  const datos = JSON.parse($("#fx-datos").textContent || "{}");
  const CAT = JSON.parse($("#fx-catalogo").textContent || "{}");
  datos.nodos = datos.nodos || {};
  datos.conexiones = datos.conexiones || [];

  const lienzo = $("#fxLienzo"), mundo = $("#fxMundo"), svg = $("#fxLineas"), panel = $("#fxPanel");
  let vista = { x: 40, y: 30, z: 1 };
  let seleccion = null;      // id de nodo
  let lineaSel = null;       // índice de conexión
  let sucio = false;
  let simEstado = null;
  let est = null;            // estadísticas (visitas por caja y por salida)

  function toast(texto, titulo) {
    const box = $("#toasts"); if (!box) return;
    const t = document.createElement("div");
    t.className = "toast";
    t.innerHTML = `<b>${esc(titulo || "Flujo")}</b><span>${esc(texto)}</span>`;
    box.appendChild(t);
    setTimeout(() => { t.classList.add("fuera"); setTimeout(() => t.remove(), 400); }, 5000);
  }
  function marcarSucio() { sucio = true; $("#fxEstado").textContent = "Cambios sin guardar"; $("#fxEstado").classList.add("sucio"); }

  // ------------------------------------------------------------ catálogo de nodos
  const ICONO = { disparador: "⚡", mensaje: "💬", esperar: "⏳", condicion: "🔀", ia: "✨", accion: "⚙️", espera: "⏱", fin: "🏁" };
  const DEFECTO = {
    disparador: () => ({ evento: "mensaje" }),
    mensaje: () => ({ modo: "texto", texto: "Hola {nombre} 👋" }),
    esperar: () => ({ pregunta: "", campo: "", variable: "" }),
    condicion: () => ({ ramas: [{ nombre: "Contiene", tipo: "texto", valor: "" }] }),
    ia: () => ({ prompt: "Ayuda al cliente con su consulta sobre reparación de equipos y pídele marca, modelo y falla.",
                 conocimiento: "", turnos: 6, historial: 12,
                 mensaje_error: "En un momento una asesora te responde 🙌" }),
    accion: () => ({ acciones: [{ tipo: "etapa", valor: "contactado" }] }),
    espera: () => ({ cantidad: 5, unidad: "minutos" }),
    fin: () => ({}),
  };
  const ACCIONES = {
    etapa: "Cambiar etapa del pipeline", etiqueta_agregar: "Agregar etiqueta", etiqueta_quitar: "Quitar etiqueta",
    seguimiento: "Marcar Seguimiento ⭐", asignar: "Asignar asesora", pausar_bot: "Pausar bot (pasa a humano)",
    notificar: "Notificar al equipo", guardar_campo: "Guardar dato en la ficha",
  };
  const REGLAS = {
    texto: "El mensaje contiene", etiqueta: "Tiene la etiqueta", etapa: "Está en la etapa", horario: "Dentro del horario",
    sede: "Es de la sede", categoria: "Es de la categoría", campo: "Campo del cliente",
  };

  function salidas(n) {
    const c = n.config || {};
    if (n.tipo === "fin") return [];
    if (n.tipo === "mensaje" && c.modo === "opciones")
      return (c.opciones || []).map((o, i) => ({ id: "op" + i, label: `${i + 1}. ${o || "Opción"}` })).concat([{ id: "otro", label: "Otra respuesta" }]);
    if (n.tipo === "condicion")
      return (c.ramas || []).map((r, i) => ({ id: "r" + i, label: r.nombre || REGLAS[r.tipo] || "Rama" })).concat([{ id: "no", label: "Si no" }]);
    if (n.tipo === "ia")
      return [{ id: "asesora", label: "Pasar a asesora" }, { id: "fin", label: "Terminó" }, { id: "error", label: "Sin IA" }];
    return [{ id: "sig", label: "" }];
  }

  function resumen(n) {
    const c = n.config || {};
    switch (n.tipo) {
      case "disparador": {
        let t = CAT.eventos[c.evento] || "Mensaje recibido";
        if (c.evento === "palabra") t += `: ${c.palabras || "—"}`;
        if (c.evento === "sin_responder") t += ` ${c.minutos || 60} min`;
        if (c.evento === "cambio_etapa") t += c.etapa ? ` a ${CAT.etapas[c.etapa]}` : " (cualquiera)";
        return t;
      }
      case "mensaje":
        if (c.modo === "plantilla") { const p = (CAT.plantillas || []).find(x => String(x.id) === String(c.plantilla)); return "Mensaje predeterminado: " + (p ? p.titulo : "—"); }
        return (c.modo === "archivo" ? "📎 " : "") + (c.texto || "(vacío)");
      case "esperar":
        return (c.pregunta ? c.pregunta + "\n" : "") + "Guarda en: " + (c.campo ? CAT.campos[c.campo] : (c.variable ? "{" + c.variable + "}" : "{respuesta}"));
      case "condicion": return `${(c.ramas || []).length} regla(s)`;
      case "ia": return (c.prompt || "(sin instrucciones)") + `\nHasta ${c.turnos || 6} respuestas`;
      case "accion": return (c.acciones || []).map(a => "• " + (ACCIONES[a.tipo] || a.tipo) + (a.valor && a.tipo !== "asignar" ? `: ${a.tipo === "etapa" ? CAT.etapas[a.valor] : a.valor}` : "")).join("\n") || "(sin acciones)";
      case "espera": return `Esperar ${c.cantidad || 1} ${c.unidad === "horas" ? "hora(s)" : "minuto(s)"}`;
      case "fin": return "Termina el flujo";
    }
    return "";
  }

  // ------------------------------------------------------------ dibujar
  function pintarNodo(id) {
    const n = datos.nodos[id];
    let el = mundo.querySelector(`.fx-nodo[data-id="${id}"]`);
    if (!el) { el = document.createElement("div"); el.className = "fx-nodo"; el.dataset.id = id; mundo.appendChild(el); }
    el.className = `fx-nodo t-${n.tipo}${seleccion === id ? " sel" : ""}${el.classList.contains("actual") ? " actual" : ""}`;
    el.style.left = n.x + "px"; el.style.top = n.y + "px";
    const outs = salidas(n);
    el.innerHTML =
      (est ? `<span class="fx-badge" title="Pasaron por esta caja (30 días)">${est.visitas[id] || 0}</span>` : "") +
      `<div class="fx-nodo-h">${n.tipo !== "disparador" ? '<span class="fx-in" title="Entrada"></span>' : ""}` +
      `<span>${ICONO[n.tipo] || ""} ${esc(CAT.tipos[n.tipo] || n.tipo)}</span><button type="button" class="fx-x" title="Eliminar">×</button></div>` +
      `<div class="fx-nodo-b">${esc(corto(resumen(n), 180)).replace(/\n/g, "<br>")}</div>` +
      (outs.length ? `<div class="fx-outs">${outs.map(o => `<div class="fx-out" data-salida="${o.id}">${est ? `<b class="fx-cnt">${((est.salidas[id] || {})[o.id]) || 0}</b>` : ""}<span>${esc(corto(o.label, 34))}</span><i class="fx-port" data-salida="${o.id}"></i></div>`).join("")}</div>` : "");
  }

  function puerto(id, salida) {
    const el = mundo.querySelector(`.fx-nodo[data-id="${id}"] .fx-port[data-salida="${salida}"]`);
    return el ? centro(el) : null;
  }
  function entrada(id) {
    const el = mundo.querySelector(`.fx-nodo[data-id="${id}"]`);
    if (!el) return null;
    const m = mundo.getBoundingClientRect(), r = el.getBoundingClientRect();
    return { x: (r.left - m.left) / vista.z, y: (r.top - m.top) / vista.z + 18 };
  }
  function centro(el) {
    const m = mundo.getBoundingClientRect(), r = el.getBoundingClientRect();
    return { x: (r.left + r.width / 2 - m.left) / vista.z, y: (r.top + r.height / 2 - m.top) / vista.z };
  }
  function curva(a, b) {
    const dx = Math.max(60, Math.abs(b.x - a.x) / 2);
    return `M${a.x},${a.y} C${a.x + dx},${a.y} ${b.x - dx},${b.y} ${b.x},${b.y}`;
  }
  function pintarLineas() {
    let html = "";
    datos.conexiones.forEach((c, i) => {
      const a = puerto(c.de, c.salida), b = entrada(c.a);
      if (!a || !b) return;
      const rojo = c.salida === "otro" || c.salida === "no" || c.salida === "error";
      html += `<path class="fx-linea${rojo ? " alt" : ""}${lineaSel === i ? " sel" : ""}" data-i="${i}" d="${curva(a, b)}"/>` +
              `<path class="fx-linea-hit" data-i="${i}" d="${curva(a, b)}"/>`;
    });
    svg.innerHTML = html + '<path id="fxTemp" class="fx-linea temp" d=""/>';
  }
  function pintarTodo() {
    $$(".fx-nodo", mundo).forEach(el => { if (!datos.nodos[el.dataset.id]) el.remove(); });
    Object.keys(datos.nodos).forEach(pintarNodo);
    aplicarVista();
    pintarLineas();
  }
  function aplicarVista() {
    mundo.style.transform = `translate(${vista.x}px, ${vista.y}px) scale(${vista.z})`;
    $("#fxPct").textContent = Math.round(vista.z * 100) + "%";
  }
  function limpiarConexiones() {
    datos.conexiones = datos.conexiones.filter(c => {
      const de = datos.nodos[c.de], a = datos.nodos[c.a];
      return de && a && salidas(de).some(s => s.id === c.salida);
    });
  }

  // ------------------------------------------------------------ interacción con el lienzo
  let arrastre = null; // {tipo: "fondo"|"nodo"|"linea", ...}
  lienzo.addEventListener("mousedown", e => {
    if (e.button !== 0) return;
    const port = e.target.closest(".fx-port");
    const nodo = e.target.closest(".fx-nodo");
    if (e.target.closest(".fx-x")) return;
    if (port && nodo) {
      arrastre = { tipo: "linea", de: nodo.dataset.id, salida: port.dataset.salida, desde: centro(port) };
      e.preventDefault(); return;
    }
    if (nodo) {
      seleccionar(nodo.dataset.id);
      const n = datos.nodos[nodo.dataset.id];
      arrastre = { tipo: "nodo", id: nodo.dataset.id, sx: e.clientX, sy: e.clientY, nx: n.x, ny: n.y, movio: false };
      e.preventDefault(); return;
    }
    const hit = e.target.closest(".fx-linea-hit");
    if (hit) { lineaSel = Number(hit.dataset.i); seleccionar(null, true); pintarLineas(); return; }
    if (e.target.closest(".fx-zoom")) return;
    lineaSel = null; seleccionar(null);
    arrastre = { tipo: "fondo", sx: e.clientX, sy: e.clientY, vx: vista.x, vy: vista.y };
    lienzo.classList.add("moviendo");
  });
  window.addEventListener("mousemove", e => {
    if (!arrastre) return;
    if (arrastre.tipo === "fondo") {
      vista.x = arrastre.vx + e.clientX - arrastre.sx; vista.y = arrastre.vy + e.clientY - arrastre.sy; aplicarVista();
    } else if (arrastre.tipo === "nodo") {
      const n = datos.nodos[arrastre.id];
      if (!arrastre.movio && Math.abs(e.clientX - arrastre.sx) + Math.abs(e.clientY - arrastre.sy) < 4) return;
      n.x = Math.round(arrastre.nx + (e.clientX - arrastre.sx) / vista.z);
      n.y = Math.round(arrastre.ny + (e.clientY - arrastre.sy) / vista.z);
      arrastre.movio = true;
      const el = mundo.querySelector(`.fx-nodo[data-id="${arrastre.id}"]`);
      el.style.left = n.x + "px"; el.style.top = n.y + "px";
      pintarLineas();
    } else if (arrastre.tipo === "linea") {
      const m = mundo.getBoundingClientRect();
      const b = { x: (e.clientX - m.left) / vista.z, y: (e.clientY - m.top) / vista.z };
      $("#fxTemp").setAttribute("d", curva(arrastre.desde, b));
    }
  });
  window.addEventListener("mouseup", e => {
    if (!arrastre) return;
    if (arrastre.tipo === "linea") {
      const destino = document.elementFromPoint(e.clientX, e.clientY);
      const nodo = destino && destino.closest(".fx-nodo");
      if (nodo && nodo.dataset.id !== arrastre.de && datos.nodos[nodo.dataset.id].tipo !== "disparador") {
        datos.conexiones = datos.conexiones.filter(c => !(c.de === arrastre.de && c.salida === arrastre.salida));
        datos.conexiones.push({ de: arrastre.de, salida: arrastre.salida, a: nodo.dataset.id });
        marcarSucio();
      }
      pintarLineas();
    } else if (arrastre.tipo === "nodo" && arrastre.movio) {
      marcarSucio();
    }
    lienzo.classList.remove("moviendo");
    arrastre = null;
  });
  lienzo.addEventListener("click", e => {
    const x = e.target.closest(".fx-x");
    if (x) borrarNodo(x.closest(".fx-nodo").dataset.id);
  });
  lienzo.addEventListener("wheel", e => {
    e.preventDefault();
    const r = lienzo.getBoundingClientRect();
    zoom(e.deltaY < 0 ? 1.1 : 1 / 1.1, e.clientX - r.left, e.clientY - r.top);
  }, { passive: false });
  function zoom(f, cx, cy) {
    const z = Math.min(2, Math.max(0.25, vista.z * f));
    if (cx == null) { const r = lienzo.getBoundingClientRect(); cx = r.width / 2; cy = r.height / 2; }
    vista.x = cx - (cx - vista.x) * (z / vista.z); vista.y = cy - (cy - vista.y) * (z / vista.z); vista.z = z;
    aplicarVista(); pintarLineas();
  }
  function ajustar() {
    const ns = Object.values(datos.nodos);
    if (!ns.length) return;
    const minX = Math.min(...ns.map(n => n.x)), minY = Math.min(...ns.map(n => n.y));
    const maxX = Math.max(...ns.map(n => n.x)) + 240, maxY = Math.max(...ns.map(n => n.y)) + 160;
    const r = lienzo.getBoundingClientRect();
    vista.z = Math.min(1.2, Math.max(0.25, Math.min(r.width / (maxX - minX + 80), r.height / (maxY - minY + 80))));
    vista.x = 40 - minX * vista.z; vista.y = 40 - minY * vista.z;
    aplicarVista(); pintarLineas();
  }
  $("#fxMas").onclick = () => zoom(1.2); $("#fxMenos").onclick = () => zoom(1 / 1.2); $("#fxAjustar").onclick = ajustar;

  document.addEventListener("keydown", e => {
    if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "s") { e.preventDefault(); guardar(); return; }
    if (e.target.closest("input, textarea, select")) return;
    if (e.key === "Delete" || e.key === "Backspace") {
      if (lineaSel != null) { datos.conexiones.splice(lineaSel, 1); lineaSel = null; marcarSucio(); pintarLineas(); }
      else if (seleccion) borrarNodo(seleccion);
    }
  });

  function nuevoId() { let i = 1; while (datos.nodos["n" + i]) i++; return "n" + i; }
  $$("[data-nuevo]").forEach(b => b.addEventListener("click", () => {
    const tipo = b.dataset.nuevo, id = nuevoId();
    const r = lienzo.getBoundingClientRect();
    datos.nodos[id] = { tipo, x: Math.round((r.width / 2 - 110 - vista.x) / vista.z), y: Math.round((r.height / 2 - 60 - vista.y) / vista.z), config: DEFECTO[tipo]() };
    if (seleccion && datos.nodos[seleccion] && salidas(datos.nodos[seleccion]).length === 1 && tipo !== "disparador") {
      const s = datos.nodos[seleccion];
      datos.nodos[id].x = s.x + 300; datos.nodos[id].y = s.y;
      if (!datos.conexiones.some(c => c.de === seleccion && c.salida === "sig")) datos.conexiones.push({ de: seleccion, salida: "sig", a: id });
    }
    marcarSucio(); pintarNodo(id); seleccionar(id); pintarLineas();
  }));
  function borrarNodo(id) {
    if (!datos.nodos[id]) return;
    if (!confirm("¿Eliminar esta caja y sus conexiones?")) return;
    delete datos.nodos[id];
    datos.conexiones = datos.conexiones.filter(c => c.de !== id && c.a !== id);
    if (seleccion === id) seleccionar(null);
    marcarSucio(); pintarTodo();
  }

  // ------------------------------------------------------------ panel de propiedades
  function seleccionar(id, mantenerLinea) {
    if (!mantenerLinea) lineaSel = null;
    seleccion = id;
    $$(".fx-nodo", mundo).forEach(el => el.classList.toggle("sel", el.dataset.id === id));
    pintarPanel();
  }
  function cambio(id) { marcarSucio(); limpiarConexiones(); pintarNodo(id); pintarLineas(); }

  function opts(obj, actual, vacio) {
    const pares = Array.isArray(obj) ? obj.map(v => [v, v]) : Object.entries(obj);
    return (vacio != null ? `<option value="">${esc(vacio)}</option>` : "") +
      pares.map(([v, n]) => `<option value="${esc(v)}" ${String(v) === String(actual) ? "selected" : ""}>${esc(n)}</option>`).join("");
  }
  function campo(label, html, ayuda) {
    return `<div class="field"><label>${esc(label)}</label>${html}${ayuda ? `<small class="help">${ayuda}</small>` : ""}</div>`;
  }
  const asesorasObj = () => Object.assign({ rotacion: "La que tenga menos clientes", responsable: "La responsable del cliente" },
    Object.fromEntries((CAT.asesoras || []).map(a => [a.id, a.nombre])));

  function pintarPanel() {
    if (!seleccion || !datos.nodos[seleccion]) {
      panel.innerHTML = `<div class="fx-panel-vacio"><h3>Propiedades</h3><p class="muted small">Selecciona una caja para editarla. Usa <b>Probar flujo</b> para hablar con el flujo como si fueras el cliente: no se envía nada real.</p>
        <p class="muted small">Variables en los textos: <code>{nombre}</code> <code>{equipo}</code> <code>{servicio}</code> <code>{horario}</code> <code>{asesor}</code> <code>{respuesta}</code> y las que guardes.</p></div>`;
      return;
    }
    const id = seleccion, n = datos.nodos[id], c = n.config = n.config || {};
    let h = `<div class="fx-panel-h"><b>${ICONO[n.tipo]} ${esc(CAT.tipos[n.tipo])}</b><span class="muted small">${id}</span></div><div class="form fx-form">`;
    if (n.tipo === "disparador") {
      h += campo("Cuándo empieza", `<select data-k="evento">${opts(CAT.eventos, c.evento || "mensaje")}</select>`);
      if (c.evento === "palabra") h += campo("Palabras clave", `<textarea data-k="palabras" rows="3">${esc(c.palabras || "")}</textarea>`, "Separadas por coma. Ej.: hola, menú, precio");
      if (c.evento === "sin_responder") h += campo("Minutos sin respuesta del cliente", `<input type="number" min="1" data-k="minutos" value="${esc(c.minutos || 60)}">`, "Después de tu último mensaje. Lo revisa el sistema cada minuto.");
      if (c.evento === "cambio_etapa") h += campo("A la etapa", `<select data-k="etapa">${opts(CAT.etapas, c.etapa, "Cualquier etapa")}</select>`);
    } else if (n.tipo === "mensaje") {
      h += campo("Tipo de mensaje", `<select data-k="modo">${opts({ texto: "Texto", plantilla: "Mensaje predeterminado", opciones: "Opciones numeradas", archivo: "Imagen o archivo (enlace)" }, c.modo || "texto")}</select>`);
      if (c.modo === "plantilla") h += campo("Mensaje predeterminado", `<select data-k="plantilla">${opts(Object.fromEntries((CAT.plantillas || []).map(p => [p.id, p.titulo])), c.plantilla, "Elegir…")}</select>`);
      else h += campo(c.modo === "archivo" ? "Texto que acompaña" : "Texto", `<textarea data-k="texto" rows="4">${esc(c.texto || "")}</textarea>`, "*negrita* y _cursiva_ como en WhatsApp.");
      if (c.modo === "archivo") h += campo("Enlace de la imagen o archivo", `<input data-k="url" value="${esc(c.url || "")}" placeholder="https://…">`, "Se envía el enlace dentro del mensaje.");
      if (c.modo === "opciones") {
        h += `<div class="field"><label>Opciones (cada una es una salida)</label><div class="fx-lista">` +
          (c.opciones || []).map((o, i) => `<div class="fx-fila"><span>${i + 1}.</span><input data-op="${i}" value="${esc(o)}"><button type="button" class="btn sm danger" data-quitar-op="${i}">×</button></div>`).join("") +
          `</div><button type="button" class="btn sm" id="fxAddOp">+ Opción</button><small class="help">El cliente responde con el número o el nombre. Si responde otra cosa, sigue por «Otra respuesta».</small></div>`;
        h += campo("Guardar la elección en la variable", `<input data-k="variable" value="${esc(c.variable || "")}" placeholder="opcion_menu">`);
      }
    } else if (n.tipo === "esperar") {
      h += campo("Pregunta (opcional)", `<textarea data-k="pregunta" rows="3">${esc(c.pregunta || "")}</textarea>`, "Se envía antes de esperar.");
      h += campo("Guardar la respuesta en la ficha", `<select data-k="campo">${opts(CAT.campos, c.campo, "No guardar en la ficha")}</select>`);
      h += campo("Y en la variable", `<input data-k="variable" value="${esc(c.variable || "")}" placeholder="equipo">`, "Úsala después como {nombre_variable}. Siempre queda también en {respuesta}.");
    } else if (n.tipo === "condicion") {
      h += `<div class="field"><label>Ramas (se revisan en orden; la primera que cumple gana)</label><div class="fx-lista">` +
        (c.ramas || []).map((r, i) => `<div class="fx-bloque">
          <div class="fx-fila"><input data-rama="${i}" data-rk="nombre" value="${esc(r.nombre || "")}" placeholder="Nombre de la rama"><button type="button" class="btn sm danger" data-quitar-rama="${i}">×</button></div>
          <select data-rama="${i}" data-rk="tipo">${opts(REGLAS, r.tipo || "texto")}</select>
          ${valorRegla(r, i)}</div>`).join("") +
        `</div><button type="button" class="btn sm" id="fxAddRama">+ Rama</button><small class="help">Si ninguna cumple, sigue por «Si no».</small></div>`;
    } else if (n.tipo === "ia") {
      if (!CAT.ia_activa) h += `<p class="fx-aviso">La IA no está conectada: falta <code>GEMINI_API_KEY</code> en el .env. Mientras tanto esta caja sigue por «Sin IA».</p>`;
      h += campo("Instrucciones para la IA", `<textarea data-k="prompt" rows="5">${esc(c.prompt || "")}</textarea>`, "Qué debe hacer en esta parte de la conversación. Ej.: «Resuelve dudas de garantía y pide el código del equipo».");
      h += campo("Información que puede usar", `<textarea data-k="conocimiento" rows="6" placeholder="Precios de diagnóstico, horarios, direcciones, garantías…">${esc(c.conocimiento || "")}</textarea>`, "La IA no inventa datos: solo usa lo que escribas aquí y los datos del cliente.");
      h += campo("Máximo de respuestas seguidas", `<input type="number" min="1" max="30" data-k="turnos" value="${esc(c.turnos || 6)}">`, "Al llegar al máximo sale por «Terminó».");
      h += campo("Mensajes de contexto", `<input type="number" min="2" max="30" data-k="historial" value="${esc(c.historial || 12)}">`, "Cuántos mensajes recientes del chat lee la IA.");
      h += campo("Mensaje si la IA no responde", `<input data-k="mensaje_error" value="${esc(c.mensaje_error || "")}">`, "Se envía antes de seguir por «Sin IA». Déjalo vacío para no enviar nada.");
      h += `<p class="muted small">Sale por <b>Pasar a asesora</b> si el cliente pide una persona o la IA no puede ayudar; por <b>Terminó</b> si resolvió la consulta.</p>`;
    } else if (n.tipo === "accion") {
      h += `<div class="field"><label>Acciones (se hacen todas, en orden)</label><div class="fx-lista">` +
        (c.acciones || []).map((a, i) => `<div class="fx-bloque">
          <div class="fx-fila"><select data-acc="${i}" data-ak="tipo">${opts(ACCIONES, a.tipo)}</select><button type="button" class="btn sm danger" data-quitar-acc="${i}">×</button></div>
          ${valorAccion(a, i)}</div>`).join("") +
        `</div><button type="button" class="btn sm" id="fxAddAcc">+ Acción</button></div>`;
    } else if (n.tipo === "espera") {
      h += campo("Esperar", `<div class="fx-fila"><input type="number" min="1" data-k="cantidad" value="${esc(c.cantidad || 5)}"><select data-k="unidad">${opts({ minutos: "minutos", horas: "horas" }, c.unidad || "minutos")}</select></div>`, "Luego sigue solo. En «Probar flujo» no espera.");
    } else {
      h += `<p class="muted small">Aquí termina el flujo. El chat queda libre para el siguiente mensaje.</p>`;
    }
    h += `<button type="button" class="btn sm danger" id="fxBorrarNodo">Eliminar caja</button></div>`;
    panel.innerHTML = h;
    enlazarPanel(id);
  }
  function valorRegla(r, i) {
    const v = esc(r.valor || "");
    switch (r.tipo) {
      case "etiqueta": return `<input data-rama="${i}" data-rk="valor" value="${v}" list="fxEtiquetas" placeholder="Nombre de la etiqueta">`;
      case "etapa": return `<select data-rama="${i}" data-rk="valor">${opts(CAT.etapas, r.valor, "Elegir…")}</select>`;
      case "sede": return `<select data-rama="${i}" data-rk="valor">${opts(CAT.sedes, r.valor, "Elegir…")}</select>`;
      case "categoria": return `<select data-rama="${i}" data-rk="valor">${opts(CAT.categorias, r.valor, "Elegir…")}</select>`;
      case "campo": return `<select data-rama="${i}" data-rk="campo">${opts(CAT.campos, r.campo, "Campo…")}</select><input data-rama="${i}" data-rk="valor" value="${v}" placeholder="Contiene… (vacío = tiene dato)">`;
      case "horario": {
        const dias = (r.dias || [0, 1, 2, 3, 4, 5]).map(Number);
        return `<div class="fx-fila"><input type="time" data-rama="${i}" data-rk="desde" value="${esc(r.desde || "09:00")}"><span>a</span><input type="time" data-rama="${i}" data-rk="hasta" value="${esc(r.hasta || "18:00")}"></div>
          <div class="fx-dias">${CAT.dias.map((d, k) => `<label><input type="checkbox" data-rama="${i}" data-dia="${k}" ${dias.includes(k) ? "checked" : ""}>${d}</label>`).join("")}</div>`;
      }
      default: return `<input data-rama="${i}" data-rk="valor" value="${v}" placeholder="Palabras separadas por coma">`;
    }
  }
  function valorAccion(a, i) {
    const v = esc(a.valor || "");
    switch (a.tipo) {
      case "etapa": return `<select data-acc="${i}" data-ak="valor">${opts(CAT.etapas, a.valor, "Elegir…")}</select>`;
      case "etiqueta_agregar": case "etiqueta_quitar": return `<input data-acc="${i}" data-ak="valor" value="${v}" list="fxEtiquetas" placeholder="Nombre de la etiqueta">`;
      case "asignar": return `<select data-acc="${i}" data-ak="valor">${opts(asesorasObj(), a.valor || "rotacion")}</select>`;
      case "notificar": return `<input data-acc="${i}" data-ak="valor" value="${v}" placeholder="Texto del aviso">`;
      case "guardar_campo": return `<select data-acc="${i}" data-ak="campo">${opts(CAT.campos, a.campo, "Campo…")}</select><input data-acc="${i}" data-ak="valor" value="${v}" placeholder="Valor, p. ej. {respuesta}">`;
      default: return "";
    }
  }
  function enlazarPanel(id) {
    const n = datos.nodos[id], c = n.config;
    const repintar = () => { cambio(id); pintarPanel(); };
    $$("[data-k]", panel).forEach(el => el.addEventListener(el.tagName === "SELECT" ? "change" : "input", () => {
      c[el.dataset.k] = el.type === "number" ? Number(el.value) : el.value;
      if (el.tagName === "SELECT") repintar(); else cambio(id);
    }));
    $$("[data-op]", panel).forEach(el => el.addEventListener("input", () => { c.opciones[Number(el.dataset.op)] = el.value; cambio(id); }));
    $$("[data-quitar-op]", panel).forEach(b => b.addEventListener("click", () => { quitarSalida(id, "op", Number(b.dataset.quitarOp), c.opciones); repintar(); }));
    const addOp = $("#fxAddOp", panel); if (addOp) addOp.onclick = () => { (c.opciones = c.opciones || []).push(""); repintar(); };
    $$("[data-rama]", panel).forEach(el => el.addEventListener(el.tagName === "SELECT" || el.type === "checkbox" ? "change" : "input", () => {
      const r = c.ramas[Number(el.dataset.rama)];
      if (el.dataset.dia != null) {
        const set = new Set((r.dias || [0, 1, 2, 3, 4, 5]).map(Number));
        el.checked ? set.add(Number(el.dataset.dia)) : set.delete(Number(el.dataset.dia));
        r.dias = Array.from(set).sort();
      } else r[el.dataset.rk] = el.value;
      if (el.dataset.rk === "tipo") { r.valor = ""; repintar(); } else cambio(id);
    }));
    $$("[data-quitar-rama]", panel).forEach(b => b.addEventListener("click", () => { quitarSalida(id, "r", Number(b.dataset.quitarRama), c.ramas); repintar(); }));
    const addR = $("#fxAddRama", panel); if (addR) addR.onclick = () => { (c.ramas = c.ramas || []).push({ nombre: "", tipo: "texto", valor: "" }); repintar(); };
    $$("[data-acc]", panel).forEach(el => el.addEventListener(el.tagName === "SELECT" ? "change" : "input", () => {
      const a = c.acciones[Number(el.dataset.acc)];
      a[el.dataset.ak] = el.value;
      if (el.dataset.ak === "tipo") { a.valor = ""; repintar(); } else cambio(id);
    }));
    $$("[data-quitar-acc]", panel).forEach(b => b.addEventListener("click", () => { c.acciones.splice(Number(b.dataset.quitarAcc), 1); repintar(); }));
    const addA = $("#fxAddAcc", panel); if (addA) addA.onclick = () => { (c.acciones = c.acciones || []).push({ tipo: "etiqueta_agregar", valor: "" }); repintar(); };
    $("#fxBorrarNodo", panel).onclick = () => borrarNodo(id);
  }
  // Al quitar la opción/rama i, las conexiones de las siguientes se corren un lugar.
  function quitarSalida(id, pref, i, arr) {
    arr.splice(i, 1);
    datos.conexiones = datos.conexiones.filter(c => !(c.de === id && c.salida === pref + i)).map(c => {
      if (c.de === id && c.salida.startsWith(pref) && /^\d+$/.test(c.salida.slice(pref.length))) {
        const k = Number(c.salida.slice(pref.length));
        if (k > i) return Object.assign({}, c, { salida: pref + (k - 1) });
      }
      return c;
    });
  }

  // ------------------------------------------------------------ guardar y activar
  async function guardar() {
    const r = await fetch(window.FX_URLS.guardar, {
      method: "POST", headers: { "Content-Type": "application/json", "X-CSRFToken": csrf() },
      body: JSON.stringify({ nombre: $("#fxNombre").value, descripcion: $("#fxDesc").value, datos }),
    });
    const j = await r.json().catch(() => ({}));
    if (!r.ok || !j.ok) { toast(j.error || "No se pudo guardar.", "Error"); return false; }
    sucio = false;
    $("#fxEstado").textContent = j.errores && j.errores.length ? "Guardado · revisar: " + j.errores.join(" ") : "Guardado";
    $("#fxEstado").classList.remove("sucio");
    pintarActivo(j.activo);
    toast(j.errores && j.errores.length ? "Guardado como borrador: " + j.errores.join(" ") : "Flujo guardado.", "Flujo");
    return true;
  }
  function pintarActivo(on) { const b = $("#fxActivo"); b.classList.toggle("on", on); b.querySelector("span").textContent = on ? "Activo" : "Borrador"; }
  $("#fxGuardar").onclick = guardar;
  $("#fxActivo").onclick = async () => {
    if (sucio && !(await guardar())) return;
    const r = await fetch($("#fxActivo").dataset.url, { method: "POST", headers: { "X-CSRFToken": csrf(), "x-requested-with": "fetch" } });
    const j = await r.json().catch(() => ({}));
    if (!r.ok || !j.ok) { toast(j.error || "No se pudo cambiar el estado.", "Flujo"); return; }
    pintarActivo(j.activo);
    toast(j.activo ? "Flujo activo: ya responde en WhatsApp según el orden del Centro de IA." : "Flujo en borrador: ya no responde chats.", "Flujo");
  };
  ["#fxNombre", "#fxDesc"].forEach(s => $(s).addEventListener("input", marcarSucio));
  window.addEventListener("beforeunload", e => { if (sucio) { e.preventDefault(); e.returnValue = ""; } });

  // ------------------------------------------------------------ simulador «Probar flujo»
  const sim = $("#fxSim"), simMsgs = $("#fxSimMsgs");
  $("#fxProbar").onclick = () => { sim.hidden = !sim.hidden; $("#fx").classList.toggle("con-sim", !sim.hidden); if (!sim.hidden) $("#fxSimTexto").focus(); setTimeout(pintarLineas, 50); };
  $("#fxSimCerrar").onclick = () => { sim.hidden = true; $("#fx").classList.remove("con-sim"); marcarActual(""); };
  $("#fxSimReset").onclick = () => { simEstado = null; simMsgs.innerHTML = '<p class="muted small">Prueba reiniciada. Escribe como si fueras el cliente.</p>'; $("#fxSimFicha").innerHTML = ""; marcarActual(""); };
  function burbuja(texto, clase) {
    const d = document.createElement("div");
    d.className = "fx-sim-b " + clase;
    d.textContent = texto;
    simMsgs.appendChild(d); simMsgs.scrollTop = simMsgs.scrollHeight;
  }
  function marcarActual(id) { $$(".fx-nodo", mundo).forEach(el => el.classList.toggle("actual", el.dataset.id === id)); }
  $("#fxSimForm").addEventListener("submit", async e => {
    e.preventDefault();
    const inp = $("#fxSimTexto"), texto = inp.value.trim();
    if (!texto) return;
    inp.value = ""; burbuja(texto, "cli");
    const r = await fetch(window.FX_URLS.probar, {
      method: "POST", headers: { "Content-Type": "application/json", "X-CSRFToken": csrf() },
      body: JSON.stringify({ texto, estado: simEstado, datos, nombre: $("#fxNombre").value }),
    });
    const j = await r.json().catch(() => ({}));
    if (!r.ok || !j.ok) { burbuja(j.error || "Error al probar.", "ev"); return; }
    j.eventos.forEach(ev => { if (!ev.startsWith("Envía mensaje")) burbuja(ev, "ev"); });
    j.respuestas.forEach(t => burbuja(t, "bot"));
    if (j.terminado) burbuja(simEstado && !j.estado.nodo ? "— El flujo terminó. El siguiente mensaje vuelve a revisar los disparadores —" : "— Sin pasos pendientes —", "ev fin");
    simEstado = j.estado;
    marcarActual(j.nodo);
    const f = j.estado.ficha || {};
    $("#fxSimFicha").innerHTML = `<span>Etapa: <b>${esc(CAT.etapas[f.etapa] || f.etapa || "—")}</b></span>` +
      `<span>Etiquetas: <b>${esc((f.etiquetas || []).join(", ") || "—")}</b></span>` +
      (f.equipo ? `<span>Equipo: <b>${esc(corto(f.equipo, 30))}</b></span>` : "") +
      `<span>Bot: <b>${j.estado.bot_activo === false ? "pausado (asesora)" : "activo"}</b></span>` +
      (j.estado.seguimiento ? "<span>⭐ Seguimiento</span>" : "");
  });

  // ------------------------------------------------------------ estadísticas sobre las cajas
  $("#fxEst").onclick = async () => {
    const fx = $("#fx");
    if (fx.classList.contains("ver-est")) { fx.classList.remove("ver-est"); $("#fxEstLink").hidden = true; return; }
    const r = await fetch($("#fxEst").dataset.url);
    const j = await r.json().catch(() => ({}));
    if (!r.ok || !j.ok) { toast("No se pudieron cargar las estadísticas.", "Flujo"); return; }
    est = j; fx.classList.add("ver-est"); $("#fxEstLink").hidden = false;
    pintarTodo();
    toast(j.total ? `${j.total} entrada(s) al flujo en los últimos 30 días.` : "Aún no hay datos: se llenan cuando el flujo está activo con chats reales.", "Estadísticas");
  };

  // datalist de etiquetas para los campos de texto
  const dl = document.createElement("datalist"); dl.id = "fxEtiquetas";
  dl.innerHTML = (CAT.etiquetas || []).map(e => `<option value="${esc(e)}">`).join("");
  document.body.appendChild(dl);

  pintarTodo();
  setTimeout(ajustar, 30);
})();
