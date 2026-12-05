"""
Conexión con el puente de WhatsApp por código QR (carpeta whatsapp_qr/, Node.js + whatsapp-web.js).

No es la API oficial de Meta: el puente se vincula al número como WhatsApp Web.
  • Mensaje que llega  → el puente lo envía a /api/whatsapp/qr/entrante/ y manda la respuesta del bot.
  • Asesor responde    → el CRM llama a enviar() y el puente lo entrega por WhatsApp.
"""
import json
import logging
import urllib.error
import urllib.request

from django.conf import settings

log = logging.getLogger(__name__)


def activo():
    return bool(getattr(settings, "WA_QR_ACTIVO", False) and getattr(settings, "WA_QR_TOKEN", ""))


def _pedir(ruta, datos=None, timeout=4):
    url = settings.WA_QR_URL.rstrip("/") + ruta
    body = json.dumps(datos).encode() if datos is not None else None
    req = urllib.request.Request(
        url, data=body, method="POST" if body else "GET",
        headers={"Content-Type": "application/json", "X-Bridge-Token": settings.WA_QR_TOKEN},
    )
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read() or b"{}")


def estado():
    """{'estado': 'conectado'|'esperando_qr'|'iniciando'|'desconectado'|'apagado', 'qr': dataURL|None, 'numero': ...}"""
    if not activo():
        return {"estado": "apagado", "qr": None, "numero": ""}
    try:
        return _pedir("/estado", timeout=2)
    except Exception as e:  # el programa del QR no está abierto
        log.info("Puente WhatsApp QR no responde: %s", e)
        return {"estado": "sin_conexion", "qr": None, "numero": ""}


def desconectar():
    """Cierra la sesión del número vinculado; el puente muestra luego un QR nuevo.
    Devuelve (ok, mensaje)."""
    if not activo():
        return False, "El bot de WhatsApp por QR está apagado."
    try:
        r = _pedir("/desconectar", {}, timeout=5)
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return False, ("El programa del QR todavía es la versión anterior. Reinícialo "
                           "(en el servidor: sudo systemctl restart econotec-whatsapp) y vuelve a intentar.")
        try:
            error = json.loads(e.read() or b"{}").get("error", "")
        except Exception:
            error = ""
        return False, error or f"El programa del QR respondió con error {e.code}."
    except Exception as e:
        log.info("Puente WhatsApp QR no responde al desconectar: %s", e)
        return False, "El programa del QR no está abierto."
    numero = r.get("numero") or ""
    return True, f"Se está desconectando el número{' +' + numero if numero else ''}. En unos segundos aparecerá un QR nuevo."


def _error_http(e):
    if e.code == 404:
        return ("El programa del QR todavía es la versión anterior. Reinícialo "
                "(en el servidor: sudo systemctl restart econotec-whatsapp) y vuelve a intentar.")
    try:
        error = json.loads(e.read() or b"{}").get("error", "")
    except Exception:
        error = ""
    return error or f"El programa del QR respondió con error {e.code}."


def normalizar_numero(numero):
    """Deja solo dígitos con código de país. Un celular de Ecuador escrito 09XXXXXXXX pasa a 5939XXXXXXXX."""
    d = "".join(c for c in str(numero or "") if c.isdigit())
    if len(d) == 10 and d.startswith("09"):
        d = "593" + d[1:]
    return d


def pedir_codigo(numero):
    """Vincular sin QR: WhatsApp da un código de 8 letras para escribir en el celular.
    Devuelve (ok, codigo | mensaje de error)."""
    if not activo():
        return False, "El bot de WhatsApp por QR está apagado."
    numero = normalizar_numero(numero)
    if not 10 <= len(numero) <= 15:
        return False, "Escribe el número con código de país, por ejemplo 593991234567."
    try:
        r = _pedir("/codigo", {"numero": numero}, timeout=40)
    except urllib.error.HTTPError as e:
        return False, _error_http(e)
    except Exception as e:
        log.info("Puente WhatsApp QR no responde al pedir código: %s", e)
        return False, "El programa del QR no está abierto o tardó demasiado."
    return (True, r["codigo"]) if r.get("codigo") else (False, r.get("error") or "WhatsApp no entregó el código.")


def cancelar_codigo():
    """Deja de usar el código y vuelve a mostrar el QR."""
    if not activo():
        return
    try:
        _pedir("/codigo/cancelar", {}, timeout=5)
    except Exception as e:
        log.info("Puente WhatsApp QR no responde al cancelar código: %s", e)


def enviar(numero, texto):
    """Envía un mensaje por el WhatsApp vinculado. Devuelve (ok, estado)."""
    if not activo():
        return False, "WhatsApp por QR desactivado"
    try:
        r = _pedir("/enviar", {"numero": numero, "texto": texto}, timeout=20)
        return (True, "enviado por WhatsApp") if r.get("ok") else (False, f"error: {r.get('error', 'no enviado')}"[:40])
    except urllib.error.HTTPError as e:
        return False, f"error {e.code} del puente"
    except Exception:
        return False, "error: WhatsApp no conectado"
