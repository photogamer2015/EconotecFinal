"""
Registra en el CRM lo que llega por Messenger e Instagram.

Meta exige respuesta en 5 segundos: `registrar` solo guarda el mensaje, y lo lento (pedir el nombre a Meta y
enviar la respuesta del bot) lo hace `despues` en otro hilo, cuando ya se le contestó a Meta.
"""
import logging
import threading
from datetime import timedelta

from django.db import IntegrityError, close_old_connections, transaction
from django.utils import timezone

from . import meta_api, services
from .models import Canal, Configuracion, Contacto, Conversacion, IdentidadCanal, Mensaje, Oportunidad, OrigenAnuncio

log = logging.getLogger(__name__)

ENVIANDO = "enviando"
OTRA_APP = "enviado desde otra aplicación"


def nombre_generico(canal):
    return f"Cliente de {Canal(canal).label}"


def _identidad(canal, persona):
    identidad = IdentidadCanal.objects.select_related("contacto").filter(canal=canal, externo_id=persona).first()
    if identidad:
        return identidad
    try:
        with transaction.atomic():
            contacto = Contacto.objects.create(nombre=nombre_generico(canal))
            return IdentidadCanal.objects.create(contacto=contacto, canal=canal, externo_id=persona)
    except IntegrityError:  # otro mensaje de la misma persona llegó a la vez
        return IdentidadCanal.objects.select_related("contacto").get(canal=canal, externo_id=persona)


def _guardar_anuncio(anuncio, contacto, conv, op):
    OrigenAnuncio.objects.create(contacto=contacto, conversacion=conv, oportunidad=op, canal=conv.canal, **anuncio)


def _es_propio(conv, texto):
    """¿Este aviso es de un mensaje que salió del CRM? Se compara el texto porque Meta puede avisar antes de
    que se guarde el identificador, y porque un texto largo sale en varias partes."""
    salidos = conv.mensajes.filter(entrante=False, fecha__gte=timezone.now() - timedelta(hours=1)).exclude(
        estado_envio=OTRA_APP)
    return any(texto in meta_api.partes(conv.canal, m.texto) for m in salidos)


def _registrar_eco(ev):
    """Respuesta que salió de la página: si no fue del CRM, queda en el chat y el bot se calla."""
    conv = Conversacion.objects.filter(
        canal=ev["canal"], contacto__identidades__canal=ev["canal"], contacto__identidades__externo_id=ev["persona"],
    ).first()
    if conv is None or _es_propio(conv, ev["texto"]):
        return
    Mensaje.objects.create(conversacion=conv, entrante=False, texto=ev["texto"], externo_id=ev["mid"], estado_envio=OTRA_APP)
    conv.ultimo_mensaje, conv.bot_activo, conv.bot_estado = timezone.now(), False, ""
    conv.save(update_fields=["ultimo_mensaje", "bot_activo", "bot_estado"])


@transaction.atomic
def registrar(ev):
    """Guarda un evento de meta_api.eventos(). Devuelve lo que falta hacer después, o None."""
    canal = ev["canal"]
    if ev["mid"] and Mensaje.objects.filter(externo_id=ev["mid"]).exists():
        return None
    if ev["eco"]:
        _registrar_eco(ev)
        return None
    if not ev["texto"]:  # abrió un anuncio con el chat ya empezado: no hay mensaje, solo el origen
        conv = Conversacion.objects.filter(canal=canal, contacto__identidades__canal=canal,
                                           contacto__identidades__externo_id=ev["persona"]).first()
        if conv:
            op = conv.contacto.oportunidades.filter(etapa__in=Oportunidad.ETAPAS_ABIERTAS).first()
            _guardar_anuncio(ev["anuncio"], conv.contacto, conv, op)
        return None

    contacto = _identidad(canal, ev["persona"]).contacto
    bot_canal = Configuracion.actual().bot_para(canal)
    conv, nuevo = Conversacion.objects.get_or_create(contacto=contacto, canal=canal, defaults={"bot_activo": bot_canal})
    conv, op, _ = services.registrar_entrante(
        canal=canal, nombre=contacto.nombre, texto=ev["texto"], externo_id=ev["mid"], contacto=contacto,
        avisar=not (bot_canal and conv.bot_activo),
    )
    if ev["anuncio"]:
        _guardar_anuncio(ev["anuncio"], contacto, conv, op)
    return {"conv": conv.pk, "op": op.pk if op else None, "persona": ev["persona"], "texto": ev["texto"], "nuevo": nuevo}


# ---------------------------------------------------------------- después de contestarle a Meta
def en_segundo_plano(funcion, *args):
    def correr():
        close_old_connections()
        try:
            funcion(*args)
        finally:
            close_old_connections()

    threading.Thread(target=correr, daemon=True).start()


def despues(tareas):
    for t in tareas:
        for paso in (_completar_nombre, _responder_bot):
            try:
                paso(t)
            except Exception:
                log.exception("Messenger/Instagram: falló %s", paso.__name__)


def _completar_nombre(t):
    conv = Conversacion.objects.select_related("contacto").get(pk=t["conv"])
    generico = nombre_generico(conv.canal)
    if conv.contacto.nombre != generico:
        return
    p = meta_api.perfil(conv.canal, t["persona"])
    if p["nombre"]:
        Contacto.objects.filter(pk=conv.contacto_id, nombre=generico).update(nombre=p["nombre"])
    if p["usuario"]:
        IdentidadCanal.objects.filter(canal=conv.canal, externo_id=t["persona"]).update(usuario=p["usuario"])


def _responder_bot(t):
    from . import bot, flujos

    with transaction.atomic():  # la fila bloqueada evita dos respuestas si llegan dos mensajes seguidos
        conv = Conversacion.objects.select_for_update().get(pk=t["conv"])
        if not conv.bot_activo or not Configuracion.actual().bot_para(conv.canal):
            return
        op = Oportunidad.objects.filter(pk=t["op"]).first()
        ultimo = conv.mensajes.order_by("-pk").values_list("pk", flat=True).first() or 0
        try:
            with transaction.atomic():
                del_flujo = flujos.al_recibir(conv, t["texto"], op, chat_nuevo=t["nuevo"], estado=ENVIANDO)
        except Exception:
            log.exception("Error en flujos; responde EconoBot")
            del_flujo = None
        if del_flujo is None:
            bot.responder(conv, t["texto"], op, estado=ENVIANDO)
    for m in conv.mensajes.filter(pk__gt=ultimo, bot=True, estado_envio=ENVIANDO).order_by("pk"):
        services.enviar_mensaje(m)
