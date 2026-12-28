"""
Messenger e Instagram por la API oficial de Meta: firma, lectura de eventos, envío y perfil.

Aquí no se toca la base de datos: lo que llega se registra en crm/meta_entrada.py.
Sin las claves META_* en .env ambos canales quedan apagados y el resto del CRM funciona igual.
Cómo conectarlos: docs/META_MESSENGER_INSTAGRAM.md
"""
import hashlib
import hmac
import json
import logging
import re
import urllib.error
import urllib.request

from django.conf import settings

from .models import Canal

log = logging.getLogger(__name__)

CLAVES = {
    Canal.MESSENGER: ("META_APP_SECRET", "META_VERIFY_TOKEN", "META_PAGE_ID", "META_PAGE_TOKEN"),
    Canal.INSTAGRAM: ("META_APP_SECRET", "META_VERIFY_TOKEN", "META_PAGE_ID", "META_PAGE_TOKEN", "META_IG_ID"),
}
ADJUNTOS = {"image": "imagen", "audio": "nota de voz", "video": "video", "file": "documento", "reel": "reel",
            "ig_reel": "reel", "share": "publicación", "story_mention": "mención en historia", "location": "ubicación"}


class ErrorMeta(Exception):
    def __init__(self, codigo, subcodigo=0, detalle=""):
        super().__init__(f"{codigo}/{subcodigo}: {detalle}")
        self.codigo, self.subcodigo = codigo, subcodigo


# ---------------------------------------------------------------- conexión
def estado(canal):
    faltan = [c for c in CLAVES[canal] if not getattr(settings, c, "")]
    return {"activo": not faltan, "faltan": faltan}


def activo(canal):
    return canal in CLAVES and estado(canal)["activo"]


def _iguales(a, b):
    return hmac.compare_digest(str(a).encode(), str(b).encode())


def verificacion_valida(token):
    return bool(settings.META_VERIFY_TOKEN) and _iguales(token, settings.META_VERIFY_TOKEN)


def firma_valida(cuerpo, firma):
    if not settings.META_APP_SECRET:
        return False
    return _iguales(firma, "sha256=" + hmac.new(settings.META_APP_SECRET.encode(), cuerpo, hashlib.sha256).hexdigest())


def _graph(ruta, datos=None):
    req = urllib.request.Request(
        f"https://graph.facebook.com/{settings.META_GRAPH_VERSION}/{ruta}",
        data=json.dumps(datos).encode() if datos is not None else None,
        method="GET" if datos is None else "POST",
        headers={"Authorization": f"Bearer {settings.META_PAGE_TOKEN}", "Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            error = json.loads(e.read() or b"{}").get("error", {})
        except ValueError:
            error = {}
        raise ErrorMeta(error.get("code", e.code), error.get("error_subcode", 0), error.get("message", "")) from e


# ---------------------------------------------------------------- lo que llega
def _dic(valor):
    return valor if isinstance(valor, dict) else {}


def _lista(valor):
    return valor if isinstance(valor, list) else []


def _anuncio(referral):
    r = _dic(referral)
    if not (r.get("ad_id") or r.get("ref")):
        return None
    return {"anuncio_id": str(r.get("ad_id") or "")[:100], "ref": str(r.get("ref") or "")[:255],
            "titulo": str(_dic(r.get("ads_context_data")).get("ad_title") or "")[:255], "datos": r}


def _texto(mensaje, eco):
    texto = str(mensaje.get("text") or "").strip()
    adjuntos = [ADJUNTOS.get(_dic(a).get("type"), "archivo") for a in _lista(mensaje.get("attachments"))]
    if mensaje.get("is_unsupported") and not adjuntos:
        adjuntos = ["mensaje no compatible"]
    marcas = " ".join(f"[{a} {'enviado' if eco else 'recibido'}]" if a not in ("imagen", "nota de voz", "publicación",
                      "mención en historia", "ubicación") else f"[{a} {'enviada' if eco else 'recibida'}]" for a in adjuntos)
    return f"{marcas} {texto}".strip()[:4000]


def eventos(payload):
    """
    Mensajes, respuestas a botones y anuncios de un aviso de Meta, ya simplificados:
    {"canal", "persona", "texto", "mid", "eco", "anuncio"}. Se ignoran otras páginas, reacciones y lecturas.
    El canal sale de la cuenta que recibe (la página o la de Instagram), no de `object`.
    """
    cuentas = {str(settings.META_PAGE_ID): Canal.MESSENGER, str(settings.META_IG_ID): Canal.INSTAGRAM}
    cuentas.pop("", None)
    salida = []
    for entrada in _lista(_dic(payload).get("entry")):
        for e in _lista(_dic(entrada).get("messaging")):
            e = _dic(e)
            mensaje, boton = _dic(e.get("message")), _dic(e.get("postback"))
            eco = bool(mensaje.get("is_echo"))
            de, para = str(_dic(e.get("sender")).get("id") or ""), str(_dic(e.get("recipient")).get("id") or "")
            persona, cuenta = (para, de) if eco else (de, para)
            canal = cuentas.get(cuenta)
            if not canal or not activo(canal) or not persona or mensaje.get("is_deleted"):
                continue
            texto = _texto(mensaje, eco) or str(boton.get("title") or "").strip()[:4000]
            anuncio = _anuncio(mensaje.get("referral") or boton.get("referral") or e.get("referral"))
            mid = str(mensaje.get("mid") or boton.get("mid") or "")[:200] or None
            if texto or (anuncio and not eco):
                salida.append({"canal": canal, "persona": persona[:100], "texto": texto, "mid": mid, "eco": eco,
                               "anuncio": anuncio})
    return salida


# ---------------------------------------------------------------- lo que sale
def partes(canal, texto):
    """Texto listo para enviar: sin las *negritas* de WhatsApp (aquí se verían los asteriscos) y partido al
    máximo de cada canal (Messenger 2000 caracteres, Instagram 1000 bytes)."""
    resto = re.sub(r"(?<!\w)\*(?!\s)([^*\n]+)(?<!\s)\*(?!\w)", r"\1", texto or "").strip()
    salida = []
    while resto:
        if canal == Canal.INSTAGRAM:
            trozo = resto.encode()[:1000].decode(errors="ignore")
        else:
            trozo = resto[:2000]
        if len(trozo) < len(resto):
            corte = max(trozo.rfind(" "), trozo.rfind("\n"))
            trozo = trozo[:corte] if corte > 0 else trozo
        salida.append(trozo.strip())
        resto = resto[len(trozo):].strip()
    return salida


def enviar(canal, persona, texto):
    """Envía un texto. Devuelve (ok, estado, id del primer mensaje en Meta)."""
    nombre, mid = Canal(canal).label, ""
    if not activo(canal):
        return False, f"error: {nombre} sin conectar", ""
    try:
        for parte in partes(canal, texto):
            r = _graph(f"{settings.META_PAGE_ID}/messages", {
                "recipient": {"id": persona}, "messaging_type": "RESPONSE", "message": {"text": parte},
            })
            mid = mid or r.get("message_id", "")
    except ErrorMeta as e:
        log.warning("%s no envió: %s", nombre, e)
        motivo = {190: "clave de Meta vencida", 10: "Meta no lo permite"}.get(e.codigo, f"Meta respondió {e.codigo}")
        if e.subcodigo == 2018278:
            motivo = "venció el plazo de respuesta"
        return False, f"error: {motivo}"[:40], mid
    except Exception as e:
        log.warning("%s sin conexión: %s", nombre, e)
        return False, "error: Meta sin conexión", mid
    return True, f"enviado por {nombre}", mid


def perfil(canal, persona):
    """Nombre y usuario del cliente; vacíos si Meta no los entrega (requiere permiso aprobado)."""
    campos = "name,username" if canal == Canal.INSTAGRAM else "first_name,last_name"
    try:
        r = _graph(f"{persona}?fields={campos}")
    except Exception as e:
        log.info("Meta no entregó el perfil: %s", e)
        return {"nombre": "", "usuario": ""}
    usuario = r.get("username") or ""
    nombre = r.get("name") or f"{r.get('first_name', '')} {r.get('last_name', '')}".strip() or usuario
    return {"nombre": nombre[:150], "usuario": usuario[:100]}
