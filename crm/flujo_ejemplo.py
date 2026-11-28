"""Flujo de ejemplo: saludo → menú (1 Reparación, 2 Cotización, 3 Hablar con asesora).

Se crea como borrador (apagado) para probarlo con «Probar flujo» sin tocar los chats reales.
"""

NOMBRE = "Ejemplo · Menú de bienvenida"


def datos():
    def n(tipo, x, y, **config):
        return {"tipo": tipo, "x": x, "y": y, "config": config}

    nodos = {
        "n1": n("disparador", 40, 220, evento="palabra",
                palabras="hola, buenas, buenos dias, buenas tardes, buenas noches, menu, info"),
        "n2": n("mensaje", 330, 200, modo="texto",
                texto="¡Hola {nombre}! 👋 Bienvenido a *Econotec*, reparación de tecnología."),
        "n3": n("mensaje", 620, 180, modo="opciones", texto="¿En qué te ayudamos? Responde con el número:",
                opciones=["Reparación", "Cotización", "Hablar con asesora"], variable="opcion_menu"),
        # 1 · Reparación
        "n4": n("accion", 960, 20, acciones=[{"tipo": "etapa", "valor": "contactado"},
                                            {"tipo": "etiqueta_agregar", "valor": "Reparación"}]),
        "n5": n("esperar", 1260, 20, pregunta="Cuéntanos *marca y modelo* del equipo y *qué le pasa* 🛠️",
                campo="equipo", variable="equipo"),
        "n6": n("mensaje", 1560, 20, modo="texto",
                texto="¡Gracias! Anotamos: _{equipo}_. Puedes traerlo a nuestra oficina ({horario}); "
                      "el técnico hace el diagnóstico y te enviamos la cotización."),
        # 2 · Cotización
        "n7": n("accion", 960, 260, acciones=[{"tipo": "etapa", "valor": "propuesta"},
                                             {"tipo": "etiqueta_agregar", "valor": "Cotización"}]),
        "n8": n("mensaje", 1260, 260, modo="texto",
                texto="Perfecto. Envíanos fotos del equipo y la falla, y una asesora te prepara la cotización."),
        # 3 · Hablar con asesora
        "n9": n("accion", 960, 470, acciones=[{"tipo": "pausar_bot"}, {"tipo": "asignar", "valor": "rotacion"},
                                             {"tipo": "seguimiento"},
                                             {"tipo": "notificar", "valor": "Pidió hablar con una asesora"}]),
        "n10": n("mensaje", 1260, 470, modo="texto",
                 texto="Te comunico con una asesora de Econotec. En breve te escribe por aquí 🙌"),
        # Otro
        "n11": n("mensaje", 620, 520, modo="texto", texto="No te entendí 🙈 Responde *1*, *2* o *3*."),
        "n12": n("fin", 1860, 260),
    }
    c = [
        ("n1", "sig", "n2"), ("n2", "sig", "n3"),
        ("n3", "op0", "n4"), ("n4", "sig", "n5"), ("n5", "sig", "n6"), ("n6", "sig", "n12"),
        ("n3", "op1", "n7"), ("n7", "sig", "n8"), ("n8", "sig", "n12"),
        ("n3", "op2", "n9"), ("n9", "sig", "n10"), ("n10", "sig", "n12"),
        ("n3", "otro", "n11"), ("n11", "sig", "n3"),
    ]
    return {"nodos": nodos, "conexiones": [{"de": a, "salida": s, "a": b} for a, s, b in c]}


# ---------------------------------------------------------------- Ubicaciones: «si dice esto → responde esto»
NOMBRE_UBICACIONES = "Ejemplo · Ubicaciones"


def datos_ubicaciones():
    """
    Si el mensaje ya dice la ciudad, manda esa ubicación; si solo pregunta «dónde están», pregunta la ciudad,
    espera la respuesta y manda la que corresponde. Guarda la sede y pone la etiqueta de la ciudad.
    """
    def n(tipo, x, y, **config):
        return {"tipo": tipo, "x": x, "y": y, "config": config}

    quito = ("📍 *Econotec Quito*\n*Edificio Torrenova*\nAv. de los Shyris N32-14 y Diego de Almagro, "
             "piso 5, oficina 5B. Frente a Plaza Argentina, a una cuadra del parque La Carolina.\n\n"
             "🗺️ Google Maps: https://maps.app.goo.gl/cnmYxfaiFuB3tjQT7\n\n"
             "📞 Al llegar presenta tu cédula en recepción o llama al 098 398 9440 para ayudarte con el ingreso al edificio.")
    gye = ("📍 *Econotec Guayaquil*\n[Escribe aquí la dirección de la oficina de Guayaquil]\n\n"
           "🗺️ Google Maps: [enlace de Google Maps]\n\nAtendemos {horario}.")
    nodos = {
        "n1": n("disparador", 40, 220, evento="palabra",
                palabras="ubicacion, ubicados, ubicadas, direccion, donde estan, donde quedan, donde se encuentran, "
                         "local, oficina, sucursal, como llego, maps"),
        "n2": n("condicion", 320, 200, ramas=[
            {"nombre": "Dice Quito", "tipo": "texto", "valor": "quito, uio, norte de quito"},
            {"nombre": "Dice Guayaquil", "tipo": "texto", "valor": "guayaquil, gye, guayas, samborondon, duran"},
        ]),
        "n3": n("mensaje", 620, 420, modo="opciones", texto="¡Claro! ¿De qué ciudad nos escribes?",
                opciones=["Quito", "Guayaquil"], variable="ciudad"),
        "n4": n("mensaje", 960, 40, modo="texto", texto=quito),
        "n5": n("accion", 1260, 40, acciones=[{"tipo": "guardar_campo", "campo": "sede", "valor": "quito"},
                                             {"tipo": "etiqueta_agregar", "valor": "Quito"}]),
        "n6": n("mensaje", 960, 300, modo="texto", texto=gye),
        "n7": n("accion", 1260, 300, acciones=[{"tipo": "guardar_campo", "campo": "sede", "valor": "guayaquil"},
                                              {"tipo": "etiqueta_agregar", "valor": "Guayaquil"}]),
        "n8": n("mensaje", 960, 560, modo="texto",
                texto="Tenemos oficinas en *Quito* y *Guayaquil*. Escríbenos la ciudad y te enviamos la ubicación 😊"),
        "n9": n("fin", 1560, 260),
    }
    c = [
        ("n1", "sig", "n2"),
        ("n2", "r0", "n4"), ("n2", "r1", "n6"), ("n2", "no", "n3"),
        ("n3", "op0", "n4"), ("n3", "op1", "n6"), ("n3", "otro", "n8"),
        ("n4", "sig", "n5"), ("n5", "sig", "n9"),
        ("n6", "sig", "n7"), ("n7", "sig", "n9"),
        ("n8", "sig", "n9"),
    ]
    return {"nodos": nodos, "conexiones": [{"de": a, "salida": s, "a": b} for a, s, b in c]}
