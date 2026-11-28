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
