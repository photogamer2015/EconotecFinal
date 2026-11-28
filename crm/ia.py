"""
Respuestas con IA para la caja «Responder con IA» de los flujos (Google Gemini, sin librerías extra).

Configuración en .env:
    GEMINI_API_KEY=<clave de Google AI Studio>
    GEMINI_MODELO=gemini-2.5-flash        (opcional)

La IA responde corto, estilo WhatsApp, con las instrucciones y la información de la caja. Para que el
flujo sepa qué hacer después, se le pide que termine con una marca que se quita antes de enviar:
    [ASESORA]  → el cliente necesita a una persona (sale por «Pasar a asesora»)
    [FIN]      → la consulta quedó resuelta (sale por «Terminó»)
"""
import json
import logging
import re
import urllib.error
import urllib.request

from django.conf import settings

log = logging.getLogger(__name__)

URL = "https://generativelanguage.googleapis.com/v1beta/models/{modelo}:generateContent"

BASE = (
    "Eres la asistente virtual de WhatsApp de Econotec, empresa de reparación de tecnología en Ecuador "
    "(oficinas en Guayaquil y Quito: laptops, PC, impresoras, celulares, consolas, monitores y máquinas de coser). "
    "Responde en español, cordial y breve (máximo 3 o 4 líneas), como un mensaje de WhatsApp; usa *negrita* "
    "con un solo asterisco. No inventes precios, plazos ni datos que no estén en la información dada: si no "
    "lo sabes, ofrece que una asesora lo confirme. Nunca digas que eres un modelo de IA de Google."
)
REGLAS_MARCAS = (
    "Al final de tu respuesta, en una línea aparte, escribe [ASESORA] si el cliente pide hablar con una "
    "persona, está molesto, quiere confirmar un precio o agendar, o no puedes ayudarle. Escribe [FIN] si su "
    "consulta quedó resuelta y se despide. Si la conversación sigue, no escribas ninguna marca."
)


def activo():
    return bool(getattr(settings, "GEMINI_API_KEY", ""))


def modelo():
    return getattr(settings, "GEMINI_MODELO", "") or "gemini-2.5-flash"


def instrucciones(cfg, datos_cliente):
    partes = [BASE]
    if cfg.get("prompt"):
        partes.append("Instrucciones de esta conversación:\n" + cfg["prompt"].strip())
    if cfg.get("conocimiento"):
        partes.append("Información de Econotec que puedes usar:\n" + cfg["conocimiento"].strip())
    if datos_cliente:
        partes.append("Datos del cliente: " + "; ".join(f"{k}: {v}" for k, v in datos_cliente.items() if v))
    partes.append(REGLAS_MARCAS)
    return "\n\n".join(partes)


def separar_marca(texto):
    """'Hola…\\n[ASESORA]' → ('Hola…', 'asesora'). Marca: 'asesora', 'fin' o ''."""
    marca = ""
    m = re.search(r"\[(ASESORA|FIN)\]", texto or "", flags=re.I)
    if m:
        marca = m.group(1).lower()
    limpio = re.sub(r"\s*\[(ASESORA|FIN)\]\s*", " ", texto or "", flags=re.I).strip()
    return limpio, marca


def responder(cfg, historial, datos_cliente=None):
    """
    historial: [{"rol": "cliente"|"empresa", "texto": "..."}] (el último es el mensaje del cliente).
    Devuelve (texto, marca) o lanza RuntimeError si la IA no está disponible.
    """
    if not activo():
        raise RuntimeError("Falta GEMINI_API_KEY en .env")
    contenidos = []
    for h in historial[-30:]:
        rol = "user" if h.get("rol") == "cliente" else "model"
        texto = (h.get("texto") or "").strip()
        if not texto:
            continue
        if contenidos and contenidos[-1]["role"] == rol:
            contenidos[-1]["parts"][0]["text"] += "\n" + texto
        else:
            contenidos.append({"role": rol, "parts": [{"text": texto}]})
    if not contenidos or contenidos[0]["role"] != "user":
        contenidos.insert(0, {"role": "user", "parts": [{"text": "Hola"}]})
    cuerpo = {
        "systemInstruction": {"parts": [{"text": instrucciones(cfg, datos_cliente or {})}]},
        "contents": contenidos,
        "generationConfig": {"temperature": float(cfg.get("temperatura") or 0.4), "maxOutputTokens": 500},
    }
    req = urllib.request.Request(
        URL.format(modelo=modelo()), data=json.dumps(cuerpo).encode(), method="POST",
        headers={"Content-Type": "application/json", "x-goog-api-key": settings.GEMINI_API_KEY},
    )
    try:
        with urllib.request.urlopen(req, timeout=25) as r:
            datos = json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        log.warning("Gemini HTTP %s", e.code)
        raise RuntimeError(f"La IA respondió con error {e.code}") from e
    except Exception as e:
        log.warning("Gemini sin conexión: %s", e)
        raise RuntimeError("No se pudo conectar con la IA") from e
    try:
        texto = "".join(p.get("text", "") for p in datos["candidates"][0]["content"]["parts"])
    except (KeyError, IndexError, TypeError) as e:
        raise RuntimeError("La IA no devolvió respuesta") from e
    texto, marca = separar_marca(texto)
    if not texto and not marca:
        raise RuntimeError("La IA devolvió una respuesta vacía")
    return texto, marca
