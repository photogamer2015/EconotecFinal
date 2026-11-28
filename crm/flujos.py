"""
Motor de flujos automáticos de WhatsApp (los que se arman en CRM → Flujos).

Cómo funciona:
  1. Llega un mensaje. Si el chat va a la mitad de un flujo (esperando respuesta), se continúa ahí.
  2. Si no, se revisan los flujos activos en el orden del Centro de IA y corre el primero cuyo
     disparador coincide (mensaje recibido, palabra clave, chat nuevo…).
  3. Si ningún flujo coincide, responde EconoBot (crm/bot.py) como siempre.

Cada paso queda en la Bitácora. El mismo motor sirve para el simulador «Probar flujo»:
con `Contexto(simular=True)` no se toca la base de datos ni se envía nada.

Formato del grafo (Flujo.datos):
  {"nodos": {"n1": {"tipo": "disparador", "x": 80, "y": 120, "config": {...}}},
   "conexiones": [{"de": "n1", "salida": "sig", "a": "n2"}]}
"""
import logging
import unicodedata
from datetime import timedelta

from django.db import transaction
from django.urls import reverse
from django.utils import timezone

log = logging.getLogger(__name__)

MAX_PASOS = 40
ESPERA_MAXIMA = timedelta(hours=24)  # una respuesta pendiente más vieja que esto se olvida

TIPOS_NODO = {
    "disparador": "Disparador",
    "mensaje": "Mensaje",
    "esperar": "Esperar respuesta",
    "condicion": "Condición",
    "ia": "Responder con IA",
    "accion": "Acción",
    "espera": "Espera / retraso",
    "fin": "Fin",
}
EVENTOS = {
    "mensaje": "Mensaje recibido",
    "palabra": "Contiene palabra clave",
    "chat_nuevo": "Chat nuevo",
    "sin_responder": "Cliente sin responder",
    "cambio_etapa": "Cambio de etapa",
}
CAMPOS_FICHA = {
    "nombre": "Nombre", "email": "Correo", "ruc": "Cédula / RUC", "empresa": "Empresa", "ciudad": "Ciudad",
    "direccion": "Dirección", "equipo": "Equipo (marca / modelo)", "notas": "Notas", "servicio": "Categoría",
    "sede": "Sede",
}
CAMPOS_CONTACTO = ("nombre", "email", "ruc", "empresa", "ciudad", "direccion")
DIAS = ["lun", "mar", "mié", "jue", "vie", "sáb", "dom"]


# ---------------------------------------------------------------- utilidades del grafo
def norm(texto):
    t = unicodedata.normalize("NFKD", (texto or "").lower())
    t = "".join(c for c in t if not unicodedata.combining(c))
    for ch in "¿?¡!,.;:()\"'*_":
        t = t.replace(ch, " ")
    return " ".join(t.split())


def lista(texto):
    return [norm(p) for p in (texto or "").replace(";", ",").replace("\n", ",").split(",") if norm(p)]


def contiene(texto, palabras):
    """Alguna palabra/frase aparece en el texto (frases dentro; palabras sueltas al inicio de una palabra)."""
    t = norm(texto)
    for p in palabras:
        if " " in p and f" {p}" in f" {t}":
            return True
        if " " not in p and any(w.startswith(p) for w in t.split()):
            return True
    return False


def salidas_de(nodo):
    """Nombres de las salidas de un nodo (mismo cálculo que el editor en JavaScript)."""
    tipo, cfg = nodo.get("tipo"), nodo.get("config") or {}
    if tipo == "fin":
        return []
    if tipo == "mensaje" and cfg.get("modo") == "opciones":
        return [f"op{i}" for i in range(len(cfg.get("opciones") or []))] + ["otro"]
    if tipo == "condicion":
        return [f"r{i}" for i in range(len(cfg.get("ramas") or []))] + ["no"]
    if tipo == "ia":
        return ["asesora", "fin", "error"]
    return ["sig"]


class Grafo:
    def __init__(self, datos):
        datos = datos or {}
        self.nodos = datos.get("nodos") or {}
        self.conexiones = datos.get("conexiones") or []

    def siguiente(self, nodo_id, salida):
        for c in self.conexiones:
            if c.get("de") == nodo_id and c.get("salida") == salida:
                return c.get("a")
        return None

    def disparadores(self):
        return [(k, n) for k, n in self.nodos.items() if n.get("tipo") == "disparador"]


def describir_disparador(datos):
    partes = []
    for _, n in Grafo(datos).disparadores():
        cfg = n.get("config") or {}
        ev = cfg.get("evento", "mensaje")
        txt = EVENTOS.get(ev, ev)
        if ev == "palabra" and cfg.get("palabras"):
            txt += f": {cfg['palabras'][:40]}"
        elif ev == "sin_responder":
            txt += f" {cfg.get('minutos') or 60} min"
        elif ev == "cambio_etapa" and cfg.get("etapa"):
            from .models import Oportunidad

            txt += f" a {dict(Oportunidad.Etapa.choices).get(cfg['etapa'], cfg['etapa'])}"
        partes.append(txt)
    return " · ".join(partes) or "Sin disparador"


def validar(datos):
    """Errores que impiden activar el flujo (lista vacía = listo)."""
    g = Grafo(datos)
    errores = []
    if not g.disparadores():
        errores.append("Falta un nodo Disparador.")
    for k, n in g.nodos.items():
        if n.get("tipo") not in TIPOS_NODO:
            errores.append(f"Nodo {k}: tipo desconocido.")
        cfg = n.get("config") or {}
        if n.get("tipo") == "mensaje" and cfg.get("modo") == "opciones" and not cfg.get("opciones"):
            errores.append(f"«{cfg.get('titulo') or k}»: agrega al menos una opción.")
    for c in g.conexiones:
        if c.get("de") not in g.nodos or c.get("a") not in g.nodos:
            errores.append("Hay una conexión suelta.")
            break
    return errores


# ---------------------------------------------------------------- contexto (real o simulado)
class Contexto:
    """Todo lo que un flujo lee o cambia. En modo simulado trabaja sobre un diccionario `ficha`."""

    def __init__(self, conv=None, op=None, simular=False, estado_sim=None, chat_nuevo=False):
        self.conv, self.op, self.simular = conv, op, simular
        self.salidas = []   # textos que se envían al cliente
        self.eventos = []   # pasos (para el simulador)
        self.chat_nuevo = chat_nuevo
        self.texto = ""     # último mensaje del cliente
        self.sim = estado_sim if estado_sim is not None else {}
        self.ejecucion = None       # EjecucionFlujo (solo real), para las estadísticas
        self.paso_a_asesora = False
        if simular:
            self.sim.setdefault("ficha", {"nombre": "Cliente de prueba", "etapa": "nuevo", "etiquetas": [],
                                          "sede": "guayaquil", "servicio": "Por definir", "equipo": "",
                                          "notas": "", "email": "", "ruc": ""})
            self.sim.setdefault("vars", {})
            self.sim.setdefault("bot_activo", True)
            self.sim.setdefault("asignado", "")
            self.sim.setdefault("seguimiento", False)
            self.vars = self.sim["vars"]
        else:
            est = getattr(conv, "estado_flujo", None) if conv else None
            self.vars = dict(est.variables) if est and est.variables else {}

    # ---- lectura
    @property
    def ficha(self):
        return self.sim["ficha"] if self.simular else None

    def etapa(self):
        return self.ficha["etapa"] if self.simular else (self.op.etapa if self.op else "")

    def etiquetas(self):
        if self.simular:
            return [norm(e) for e in self.ficha["etiquetas"]]
        return [norm(n) for n in self.op.etiquetas.values_list("nombre", flat=True)] if self.op else []

    def campo(self, nombre):
        if self.simular:
            return str(self.ficha.get(nombre, "") or "")
        if nombre in CAMPOS_CONTACTO:
            return str(getattr(self.conv.contacto, nombre, "") or "")
        return str(getattr(self.op, nombre, "") or "") if self.op else ""

    def variables_texto(self):
        from . import services

        if self.simular:
            base = {"nombre": self.ficha["nombre"].split()[0], "empresa": "su empresa",
                    "servicio": self.ficha["servicio"], "equipo": self.ficha["equipo"] or "su equipo",
                    "asesor": "Tu asesora", "horario": services.Configuracion.actual().horario, "menu": ""}
        else:
            base = services.variables(self.conv.contacto, self.op)
        base.update({k: v for k, v in self.vars.items() if isinstance(v, (str, int, float))})
        return base

    # ---- escritura
    def registrar(self, flujo, texto):
        self.eventos.append(texto)
        if not self.simular:
            from .models import Actividad

            Actividad.objects.create(
                oportunidad=self.op, contacto=self.conv.contacto, tipo=Actividad.Tipo.FLUJO,
                detalle=f"Flujo «{flujo.nombre}»: {texto}"[:1000],
            )

    def paso(self, nodo, salida="", visita=True):
        if self.simular or self.ejecucion is None:
            return
        from .models import PasoFlujo

        PasoFlujo.objects.create(ejecucion=self.ejecucion, nodo=nodo, salida=salida or "", visita=visita)

    def historial(self, limite=12):
        """Conversación reciente para la IA: [{'rol': 'cliente'|'empresa', 'texto'}]."""
        if self.simular:
            h = list(self.sim.get("historial", []))
        else:
            msgs = list(self.conv.mensajes.order_by("-fecha", "-id")[:limite])[::-1]
            h = [{"rol": "cliente" if m.entrante else "empresa", "texto": m.texto} for m in msgs]
        h += [{"rol": "empresa", "texto": t} for t in self.salidas]
        return h[-limite:]

    def datos_cliente(self):
        from .models import Oportunidad

        etapas = dict(Oportunidad.Etapa.choices)
        return {"nombre": self.campo("nombre") if self.simular else self.conv.contacto.nombre,
                "etapa": etapas.get(self.etapa(), ""), "categoría": self.campo("servicio"),
                "equipo": self.campo("equipo"), "sede": self.campo("sede")}

    def enviar(self, texto):
        texto = (texto or "").strip()
        if texto:
            self.salidas.append(texto)


# ---------------------------------------------------------------- evaluación de nodos
def _render(texto, ctx):
    from . import services

    return services.render(texto or "", ctx.variables_texto())


def texto_mensaje(cfg, ctx):
    from .models import Respuesta

    modo = cfg.get("modo", "texto")
    if modo == "plantilla":
        r = Respuesta.objects.filter(pk=cfg.get("plantilla") or 0).first()
        return _render(r.texto if r else "", ctx)
    texto = _render(cfg.get("texto", ""), ctx)
    if modo == "opciones":
        filas = "\n".join(f"*{i}.* {o}" for i, o in enumerate(cfg.get("opciones") or [], start=1))
        texto = f"{texto}\n\n{filas}".strip()
    if modo == "archivo" and cfg.get("url"):
        texto = f"{texto}\n{cfg['url']}".strip()
    return texto


def evaluar_regla(regla, ctx):
    tipo, valor = regla.get("tipo"), (regla.get("valor") or "")
    if tipo == "texto":
        return contiene(ctx.texto, lista(valor))
    if tipo == "etiqueta":
        return norm(valor) in ctx.etiquetas()
    if tipo == "etapa":
        return ctx.etapa() == valor
    if tipo == "sede":
        return ctx.campo("sede") == valor
    if tipo == "categoria":
        return norm(ctx.campo("servicio")) == norm(valor)
    if tipo == "campo":
        actual = ctx.campo(regla.get("campo", ""))
        return bool(actual.strip()) if not valor else norm(valor) in norm(actual)
    if tipo == "horario":
        ahora = timezone.localtime()
        dias = regla.get("dias") or [0, 1, 2, 3, 4, 5]
        hm = ahora.strftime("%H:%M")
        return ahora.weekday() in [int(d) for d in dias] and (regla.get("desde") or "09:00") <= hm < (regla.get("hasta") or "18:00")
    return False


def _etiqueta(nombre, crear=True):
    from .models import Etiqueta

    nombre = (nombre or "").strip()[:40]
    if not nombre:
        return None
    e = Etiqueta.objects.filter(nombre__iexact=nombre).first()
    if e is None and crear:
        e = Etiqueta.objects.create(nombre=nombre, color="azul")
    return e


def aplicar_accion(acc, flujo, ctx):
    """Aplica una acción y devuelve su descripción para la bitácora."""
    from . import notificaciones as notif
    from . import services
    from .models import Oportunidad

    tipo, valor = acc.get("tipo"), (acc.get("valor") or "")
    etapas = dict(Oportunidad.Etapa.choices)
    if tipo == "etapa" and valor in etapas:
        if ctx.simular:
            ctx.ficha["etapa"] = valor
        elif ctx.op:
            services.cambiar_etapa(ctx.op, valor, None, disparar_flujos=False)
        return f"Etapa → {etapas[valor]}"
    if tipo in ("etiqueta_agregar", "etiqueta_quitar") and valor.strip():
        agregar = tipo == "etiqueta_agregar"
        if ctx.simular:
            ets = [e for e in ctx.ficha["etiquetas"] if norm(e) != norm(valor)]
            ctx.ficha["etiquetas"] = ets + ([valor.strip()] if agregar else [])
        elif ctx.op:
            e = _etiqueta(valor, crear=agregar)
            if e:
                (ctx.op.etiquetas.add if agregar else ctx.op.etiquetas.remove)(e)
        return f"{'Agrega' if agregar else 'Quita'} etiqueta «{valor.strip()}»"
    if tipo == "seguimiento":
        if ctx.simular:
            ctx.sim["seguimiento"] = True
        else:
            ctx.conv.seguimiento = True
            ctx.conv.save(update_fields=["seguimiento"])
        return "Marca el chat para Seguimiento ⭐"
    if tipo == "asignar":
        if ctx.simular:
            ctx.sim["asignado"] = valor or "rotacion"
            return "Asigna el chat a " + ("la asesora con menos clientes" if valor in ("", "rotacion") else "la asesora elegida")
        from django.contrib.auth import get_user_model

        usuario = None
        if valor.isdigit():
            usuario = get_user_model().objects.filter(pk=valor, is_active=True).first()
        elif valor == "responsable" and ctx.op:
            usuario = ctx.op.responsable
        if usuario is None:
            usuario = services.asignar_responsable()
        if usuario:
            ctx.conv.asignado = usuario
            ctx.conv.save(update_fields=["asignado"])
            if ctx.op and not ctx.op.responsable_id:
                ctx.op.responsable = usuario
                ctx.op.save(update_fields=["responsable", "actualizado"])
            notif.notificar_usuarios([usuario], None, notif.Tipo.ASIGNACION,
                                     f"El flujo «{flujo.nombre}» te asignó el chat de {ctx.conv.contacto.nombre}.",
                                     reverse("crm:bandeja_conv", args=[ctx.conv.pk]))
        return f"Asigna el chat a {notif.nombre(usuario) if usuario else 'nadie (no hay asesoras activas)'}"
    if tipo == "pausar_bot":
        ctx.paso_a_asesora = True
        if ctx.simular:
            ctx.sim["bot_activo"] = False
        else:
            ctx.conv.bot_activo = False
            ctx.conv.bot_estado = ""
            ctx.conv.save(update_fields=["bot_activo", "bot_estado"])
        return "Pausa el bot: el chat pasa a una asesora"
    if tipo == "notificar":
        texto = _render(valor or "Un cliente necesita atención", ctx)
        if not ctx.simular:
            destino = [ctx.conv.asignado or (ctx.op.responsable if ctx.op else None)]
            notif.notificar(None, notif.Tipo.MENSAJE, f"{ctx.conv.contacto.nombre}: {texto}",
                            reverse("crm:bandeja_conv", args=[ctx.conv.pk]), tambien=destino)
        return f"Notifica: {texto}"
    if tipo == "guardar_campo":
        campo = acc.get("campo", "")
        dato = _render(valor, ctx)
        if campo in CAMPOS_FICHA:
            guardar_campo(campo, dato, ctx)
            return f"Guarda {CAMPOS_FICHA[campo].lower()}: {dato[:80]}"
    return ""


def guardar_campo(campo, dato, ctx):
    if ctx.simular:
        ctx.ficha[campo] = (ctx.ficha.get(campo, "") + "\n" + dato).strip() if campo == "notas" else dato
        return
    if campo in CAMPOS_CONTACTO:
        c = ctx.conv.contacto
        setattr(c, campo, dato[:c._meta.get_field(campo).max_length or 200])
        c.save(update_fields=[campo])
    elif ctx.op is not None:
        if campo == "notas":
            ctx.op.notas = (ctx.op.notas + "\n" if ctx.op.notas else "") + dato
        else:
            setattr(ctx.op, campo, dato[:ctx.op._meta.get_field(campo).max_length])
        ctx.op.save(update_fields=[campo, "actualizado"])


PAUSA = object()
PIDE_PERSONA = ["asesor", "asesora", "humano", "una persona", "hablar con alguien", "agente"]


def turno_ia(nid, nodo, flujo, ctx):
    """Una respuesta de la IA. Devuelve 'asesora', 'fin', 'error' o (PAUSA, 'ia', None) para seguir conversando."""
    from . import ia

    cfg = nodo.get("config") or {}
    clave = f"_ia_{nid}"
    turnos = int(ctx.vars.get(clave, 0))
    try:
        texto, marca = ia.responder(cfg, ctx.historial(int(cfg.get("historial") or 12)), ctx.datos_cliente())
    except RuntimeError as e:
        ctx.registrar(flujo, f"IA no disponible ({e}): sigue por «Sin IA»")
        if cfg.get("mensaje_error"):
            ctx.enviar(_render(cfg["mensaje_error"], ctx))
        ctx.vars.pop(clave, None)
        return "error"
    if texto:
        ctx.enviar(texto)
        ctx.registrar(flujo, f"IA respondió: {texto[:120]}")
    turnos += 1
    ctx.vars[clave] = turnos
    if marca == "asesora":
        ctx.registrar(flujo, "La IA pasa el chat a una asesora")
        ctx.vars.pop(clave, None)
        return "asesora"
    if marca == "fin" or turnos >= int(cfg.get("turnos") or 6):
        ctx.registrar(flujo, "La IA terminó la conversación" if marca == "fin" else f"La IA llegó a {turnos} respuestas")
        ctx.vars.pop(clave, None)
        return "fin"
    return (PAUSA, "ia", None)


def ejecutar_nodo(nid, nodo, flujo, ctx):
    """Corre un nodo. Devuelve la salida a seguir, None (termina) o (PAUSA, esperando, reanudar_en)."""
    tipo, cfg = nodo.get("tipo"), nodo.get("config") or {}
    if tipo == "disparador":
        ctx.registrar(flujo, f"Inicia por «{EVENTOS.get(cfg.get('evento', 'mensaje'), 'mensaje')}»")
        return "sig"
    if tipo == "mensaje":
        texto = texto_mensaje(cfg, ctx)
        ctx.enviar(texto)
        ctx.registrar(flujo, f"Envía mensaje: {texto[:120]}")
        if cfg.get("modo") == "opciones":
            return (PAUSA, "opciones", None)
        return "sig"
    if tipo == "esperar":
        if cfg.get("pregunta"):
            ctx.enviar(_render(cfg["pregunta"], ctx))
        ctx.registrar(flujo, "Espera la respuesta del cliente")
        return (PAUSA, "respuesta", None)
    if tipo == "condicion":
        for i, regla in enumerate(cfg.get("ramas") or []):
            if evaluar_regla(regla, ctx):
                ctx.registrar(flujo, f"Condición: cumple «{regla.get('nombre') or regla.get('tipo')}»")
                return f"r{i}"
        ctx.registrar(flujo, "Condición: no cumple ninguna rama")
        return "no"
    if tipo == "accion":
        for acc in cfg.get("acciones") or []:
            d = aplicar_accion(acc, flujo, ctx)
            if d:
                ctx.registrar(flujo, d)
        return "sig"
    if tipo == "espera":
        cant = max(1, int(cfg.get("cantidad") or 1))
        delta = timedelta(hours=cant) if cfg.get("unidad") == "horas" else timedelta(minutes=cant)
        etiqueta = f"{cant} {'hora' if cfg.get('unidad') == 'horas' else 'minuto'}{'s' if cant != 1 else ''}"
        if ctx.simular:
            ctx.registrar(flujo, f"Esperaría {etiqueta} (en la prueba sigue de inmediato)")
            return "sig"
        ctx.registrar(flujo, f"Espera {etiqueta}")
        return (PAUSA, "espera", timezone.now() + delta)
    if tipo == "ia":
        if contiene(ctx.texto, lista(", ".join(PIDE_PERSONA))):
            ctx.registrar(flujo, "El cliente pidió una persona: no responde la IA")
            return "asesora"
        return turno_ia(nid, nodo, flujo, ctx)
    if tipo == "fin":
        ctx.registrar(flujo, "Fin del flujo")
        return None
    return None


def resolver_respuesta(nodo, texto, ctx, nid="", flujo=None):
    """El cliente respondió a un nodo que esperaba: guarda el dato y elige la salida."""
    cfg = nodo.get("config") or {}
    if nodo.get("tipo") == "ia":
        ctx.texto = texto
        if contiene(texto, lista(", ".join(PIDE_PERSONA))):
            ctx.registrar(flujo, "El cliente pidió una persona")
            ctx.vars.pop(f"_ia_{nid}", None)
            return "asesora"
        return turno_ia(nid, nodo, flujo, ctx)
    ctx.vars["respuesta"] = texto
    if cfg.get("variable"):
        ctx.vars[cfg["variable"]] = texto
    if nodo.get("tipo") == "mensaje":  # opciones numeradas
        opciones = cfg.get("opciones") or []
        t = norm(texto)
        for i, o in enumerate(opciones):
            if t == str(i + 1) or t.startswith(f"{i + 1} ") or (norm(o) and norm(o) in t):
                ctx.vars["opcion"] = o
                return f"op{i}"
        return "otro"
    if nodo.get("tipo") == "esperar" and cfg.get("campo") in CAMPOS_FICHA:
        guardar_campo(cfg["campo"], texto, ctx)
    return "sig"


def recorrer(flujo, grafo, nodo_id, ctx, respuesta=None):
    """Avanza por el flujo desde `nodo_id`. Devuelve (nodo, esperando, reanudar_en) si queda en pausa, o None."""
    actual, pasos = nodo_id, 0
    while actual and pasos < MAX_PASOS:
        nodo = grafo.nodos.get(actual)
        if nodo is None:
            break
        pasos += 1
        if respuesta is not None:
            ctx.registrar(flujo, f"Cliente respondió: {respuesta[:80]}")
            salida = resolver_respuesta(nodo, respuesta, ctx, actual, flujo)
            respuesta = None
            if isinstance(salida, tuple) and salida and salida[0] is PAUSA:
                return (actual, salida[1], salida[2])
            ctx.paso(actual, salida or "", visita=False)
        else:
            salida = ejecutar_nodo(actual, nodo, flujo, ctx)
            if isinstance(salida, tuple) and salida and salida[0] is PAUSA:
                ctx.paso(actual, "", visita=True)
                return (actual, salida[1], salida[2])
            ctx.paso(actual, salida or "", visita=True)
        if salida is None:
            break
        actual = grafo.siguiente(actual, salida)
    if pasos >= MAX_PASOS:
        ctx.registrar(flujo, "Se detuvo: demasiados pasos seguidos (revisa si hay un ciclo).")
    return None


def coincide(nodo, evento, ctx, etapa=None):
    cfg = nodo.get("config") or {}
    ev = cfg.get("evento", "mensaje")
    if evento == "mensaje":
        if ev == "mensaje":
            return True
        if ev == "palabra":
            return contiene(ctx.texto, lista(cfg.get("palabras", "")))
        if ev == "chat_nuevo":
            return ctx.chat_nuevo
        return False
    if evento == "cambio_etapa":
        return ev == "cambio_etapa" and (not cfg.get("etapa") or cfg.get("etapa") == etapa)
    if evento == "sin_responder":
        return ev == "sin_responder"
    return False


# ---------------------------------------------------------------- estado real (base de datos)
def _estado(conv):
    from .models import EstadoFlujo

    est, _ = EstadoFlujo.objects.get_or_create(conversacion=conv)
    return est


def _guardar_pausa(conv, flujo, pausa, ctx):
    est = _estado(conv)
    est.flujo, est.nodo, est.esperando, est.reanudar_en = flujo, pausa[0], pausa[1], pausa[2]
    est.variables = ctx.vars
    est.ejecucion = ctx.ejecucion
    est.save()
    if ctx.ejecucion:
        ctx.ejecucion.ultimo_nodo = pausa[0]
        ctx.ejecucion.save(update_fields=["ultimo_nodo"])


def _limpiar(conv, ctx=None, abandonado=False):
    from .models import EjecucionFlujo, EstadoFlujo

    est = EstadoFlujo.objects.filter(conversacion=conv).first()
    if est is None:
        return
    if abandonado and est.ejecucion_id:
        EjecucionFlujo.objects.filter(pk=est.ejecucion_id, estado=EjecucionFlujo.Estado.EN_CURSO).update(
            estado=EjecucionFlujo.Estado.ABANDONADO, fin=timezone.now())
    variables = {k: v for k, v in (ctx.vars if ctx else est.variables or {}).items() if not str(k).startswith("_ia_")}
    EstadoFlujo.objects.filter(pk=est.pk).update(
        flujo=None, nodo="", esperando="", reanudar_en=None, ejecucion=None, variables=variables)


def _correr(flujo, nodo_id, ctx, respuesta=None, ejecucion=None):
    from .models import EjecucionFlujo

    if not ctx.simular:
        ctx.ejecucion = ejecucion or EjecucionFlujo.objects.create(flujo=flujo, conversacion=ctx.conv)
    pausa = recorrer(flujo, Grafo(flujo.datos), nodo_id, ctx, respuesta)
    if not ctx.simular:
        if pausa:
            _guardar_pausa(ctx.conv, flujo, pausa, ctx)
        else:
            ctx.ejecucion.estado = (EjecucionFlujo.Estado.ASESORA if ctx.paso_a_asesora
                                    else EjecucionFlujo.Estado.TERMINADO)
            ctx.ejecucion.fin = timezone.now()
            ctx.ejecucion.save(update_fields=["estado", "fin"])
            _limpiar(ctx.conv, ctx)
    return pausa


def al_recibir(conv, texto, op=None, chat_nuevo=False):
    """
    Un mensaje de WhatsApp llegó. Devuelve la lista de respuestas del flujo (ya guardadas en el chat)
    o None si ningún flujo lo atendió (entonces responde EconoBot).
    """
    from .models import Configuracion, Flujo

    if not Configuracion.actual().bot_activo or not conv.bot_activo:
        return None
    ctx = Contexto(conv=conv, op=op, chat_nuevo=chat_nuevo)
    ctx.texto = texto
    est = getattr(conv, "estado_flujo", None)
    with transaction.atomic():
        if est and est.flujo_id and est.nodo:
            vencida = est.actualizado < timezone.now() - ESPERA_MAXIMA
            if est.esperando in ("respuesta", "opciones", "ia") and not vencida and est.flujo.activo:
                _correr(est.flujo, est.nodo, ctx, respuesta=texto, ejecucion=est.ejecucion)
                return _guardar_salidas(conv, ctx)
            if est.esperando == "espera" and not vencida:
                return []  # el flujo está en una espera programada: no interrumpir
            _limpiar(conv, abandonado=True)
        for flujo in Flujo.objects.filter(activo=True).order_by("orden", "id"):
            for nid, nodo in Grafo(flujo.datos).disparadores():
                if coincide(nodo, "mensaje", ctx):
                    _correr(flujo, nid, ctx)
                    return _guardar_salidas(conv, ctx)
    return None


def _guardar_salidas(conv, ctx, estado="enviado por WhatsApp"):
    """Deja en el chat los mensajes del flujo; el puente QR / la API los envía con la respuesta."""
    from .models import Mensaje

    for t in ctx.salidas:
        Mensaje.objects.create(conversacion=conv, entrante=False, texto=t, bot=True, estado_envio=estado)
    if ctx.salidas:
        conv.ultimo_mensaje = timezone.now()
        conv.save(update_fields=["ultimo_mensaje"])
    return ctx.salidas


def _enviar_ahora(conv, ctx):
    """Para flujos que no vienen de un mensaje (cambio de etapa, espera vencida, sin responder)."""
    from . import whatsapp_api, whatsapp_qr
    from .models import Mensaje

    for t in ctx.salidas:
        if whatsapp_api.activo():
            ok, estado = whatsapp_api.enviar(conv.contacto.telefono, t)
        elif whatsapp_qr.activo():
            ok, estado = whatsapp_qr.enviar(conv.contacto.telefono, t)
        else:
            ok, estado = False, "pendiente: WhatsApp no conectado"
        Mensaje.objects.create(conversacion=conv, entrante=False, texto=t, bot=True, estado_envio=estado)
    if ctx.salidas:
        conv.ultimo_mensaje = timezone.now()
        conv.save(update_fields=["ultimo_mensaje"])


def al_cambiar_etapa(op, etapa):
    """Disparador «Cambio de etapa»: corre en el chat de WhatsApp del cliente, si tiene."""
    from .models import Canal, Conversacion, Flujo

    conv = Conversacion.objects.filter(contacto=op.contacto, canal=Canal.WHATSAPP).first()
    if conv is None or not conv.bot_activo:
        return
    for flujo in Flujo.objects.filter(activo=True).order_by("orden", "id"):
        for nid, nodo in Grafo(flujo.datos).disparadores():
            ctx = Contexto(conv=conv, op=op)
            if coincide(nodo, "cambio_etapa", ctx, etapa=etapa):
                _correr(flujo, nid, ctx)
                _enviar_ahora(conv, ctx)
                return


def procesar_pendientes():
    """Cron (cada minuto): esperas vencidas y disparador «cliente sin responder X tiempo»."""
    from .models import Canal, Conversacion, EstadoFlujo, Flujo, Mensaje, Oportunidad

    hechos = 0
    for est in EstadoFlujo.objects.filter(esperando="espera", reanudar_en__lte=timezone.now()).select_related(
            "flujo", "conversacion__contacto"):
        conv = est.conversacion
        op = conv.contacto.oportunidades.filter(etapa__in=Oportunidad.ETAPAS_ABIERTAS).first()
        ctx = Contexto(conv=conv, op=op)
        grafo = Grafo(est.flujo.datos)
        ctx.ejecucion = est.ejecucion
        ctx.paso(est.nodo, "sig", visita=False)
        _correr(est.flujo, grafo.siguiente(est.nodo, "sig"), ctx, ejecucion=est.ejecucion)
        _enviar_ahora(conv, ctx)
        hechos += 1

    ahora = timezone.now()
    for flujo in Flujo.objects.filter(activo=True).order_by("orden", "id"):
        for nid, nodo in Grafo(flujo.datos).disparadores():
            cfg = nodo.get("config") or {}
            if cfg.get("evento") != "sin_responder":
                continue
            limite = ahora - timedelta(minutes=max(1, int(cfg.get("minutos") or 60)))
            for conv in Conversacion.objects.filter(canal=Canal.WHATSAPP, bot_activo=True, ultimo_mensaje__lte=limite,
                                                    ultimo_mensaje__gte=limite - timedelta(days=2)):
                ultimo = conv.mensajes.order_by("-fecha", "-id").first()
                if ultimo is None or ultimo.entrante:
                    continue
                est = _estado(conv)
                clave = f"sin_resp_{flujo.pk}"
                if est.variables.get(clave) == ultimo.pk or (est.flujo_id and est.esperando):
                    continue  # ya se le avisó por este mensaje, o va a la mitad de otro flujo
                op = conv.contacto.oportunidades.filter(etapa__in=Oportunidad.ETAPAS_ABIERTAS).first()
                ctx = Contexto(conv=conv, op=op)
                _correr(flujo, nid, ctx)
                est = _estado(conv)
                est.variables = {**est.variables, clave: ultimo.pk}
                est.save(update_fields=["variables"])
                _enviar_ahora(conv, ctx)
                hechos += 1
    return hechos


# ---------------------------------------------------------------- simulador «Probar flujo»
def simular(datos, texto, estado=None, nombre="Prueba"):
    """
    Corre el flujo sin tocar nada real. `estado` es lo que devolvió la llamada anterior (se guarda en el
    navegador). Devuelve {"respuestas", "eventos", "estado", "nodo", "terminado"}.
    """
    from types import SimpleNamespace

    estado = dict(estado or {})
    flujo = SimpleNamespace(nombre=nombre, pk=0)
    grafo = Grafo(datos)
    ctx = Contexto(simular=True, estado_sim=estado, chat_nuevo=not estado.get("iniciado"))
    ctx.texto = texto
    ctx.sim.setdefault("historial", []).append({"rol": "cliente", "texto": texto})
    pausa = None
    if not ctx.sim.get("bot_activo", True):
        ctx.eventos.append("El bot está pausado: ahora responde una asesora (reinicia la prueba para empezar de nuevo).")
    elif estado.get("nodo"):
        pausa = recorrer(flujo, grafo, estado["nodo"], ctx, respuesta=texto)
    else:
        for nid, nodo in grafo.disparadores():
            if coincide(nodo, "mensaje", ctx) or nodo.get("config", {}).get("evento") in ("sin_responder", "cambio_etapa"):
                pausa = recorrer(flujo, grafo, nid, ctx)
                break
        else:
            ctx.eventos.append("Ningún disparador coincide con este mensaje: respondería EconoBot.")
    ctx.sim["historial"] = (ctx.sim["historial"] + [{"rol": "empresa", "texto": t} for t in ctx.salidas])[-30:]
    estado.update(ctx.sim)
    estado["iniciado"] = True
    estado["nodo"] = pausa[0] if pausa else ""
    return {"respuestas": ctx.salidas, "eventos": ctx.eventos, "estado": estado,
            "nodo": estado["nodo"], "terminado": not pausa}
