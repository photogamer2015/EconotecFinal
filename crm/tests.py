"""Pruebas del CRM integrado en Econotec: acceso por rol, pantallas, pipeline, etiquetas y WhatsApp."""
import json
from unittest import mock

from django.contrib.auth.models import Group, User
from django.test import TestCase, override_settings
from django.urls import reverse

from econotec.models import Cliente

from . import bot, services
from .models import Canal, Categoria, Contacto, Conversacion, Etiqueta, Mensaje, Oportunidad, Perfil, Rol
from .roles import rol_de


class BaseCRM(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = User.objects.create_superuser("jefe", "jefe@x.com", "clave-larga-123", first_name="Jefe")
        cls.asesora = User.objects.create_user("ana", "ana@x.com", "clave-larga-123", first_name="Ana")
        cls.asesora.groups.add(Group.objects.get_or_create(name="Asesores")[0])
        cls.asesora2 = User.objects.create_user("bea", "bea@x.com", "clave-larga-123", first_name="Bea")
        cls.asesora2.groups.add(Group.objects.get_or_create(name="Asesora - Asistente de caja")[0])
        cls.tecnico = User.objects.create_user("tito", "tito@x.com", "clave-larga-123", first_name="Tito")
        cls.tecnico.groups.add(Group.objects.get_or_create(name="Tecnicos")[0])

    def entrar(self, user):
        self.client.force_login(user)


class RolesTests(BaseCRM):
    def test_roles_salen_de_econotec(self):
        self.assertEqual(rol_de(self.admin), Rol.ADMIN)
        self.assertEqual(rol_de(self.asesora), Rol.EJECUTIVO)
        self.assertEqual(rol_de(self.asesora2), Rol.EJECUTIVO)
        self.assertIsNone(rol_de(self.tecnico))

    def test_supervisora(self):
        Perfil.objects.filter(user=self.asesora).update(rol=Rol.GERENTE)
        self.asesora.refresh_from_db()
        self.assertEqual(rol_de(User.objects.get(pk=self.asesora.pk)), Rol.GERENTE)

    def test_tecnico_no_entra(self):
        self.entrar(self.tecnico)
        self.assertEqual(self.client.get(reverse("crm:dashboard")).status_code, 403)

    def test_menu_muestra_chats_de_whatsapp_en_cualquier_pagina(self):
        self.entrar(self.asesora)
        for nombre in ("crm:dashboard", "crm:clientes", "crm:oportunidades"):
            r = self.client.get(reverse(nombre))
            self.assertContains(r, f'<a href="{reverse("crm:bandeja")}" class="">', msg_prefix=nombre)
            self.assertContains(r, "<span>Bandeja de entrada</span>", msg_prefix=nombre)
            self.assertContains(r, f'<a href="{reverse("crm:oportunidades")}"', msg_prefix=nombre)

    def test_sin_sesion_va_al_login(self):
        r = self.client.get(reverse("crm:clientes"))
        self.assertEqual(r.status_code, 302)
        self.assertIn("/login/", r["Location"])


class PantallasTests(BaseCRM):
    def test_todas_las_pantallas_admin(self):
        self.entrar(self.admin)
        op = services.registrar_entrante(Canal.WHATSAPP, "Carlos Pérez", "Hola, mi laptop no prende", telefono="0991234567")[1]
        for nombre in ["dashboard", "clientes", "cliente_nuevo", "oportunidades", "bitacora", "actividad_nueva",
                       "seguimientos", "seguimiento_nuevo", "etiquetas", "whatsapp", "notificaciones",
                       "usuarios", "integraciones", "bandeja"]:
            r = self.client.get(reverse(f"crm:{nombre}"))
            self.assertIn(r.status_code, (200, 302), nombre)
        r = self.client.get(reverse("crm:oportunidad", args=[op.pk]))
        self.assertContains(r, "Equipo ingresado")
        self.assertContains(r, "En Econotec")
        self.assertNotContains(self.client.get(reverse("crm:integraciones")), "Power BI")

    def test_asesora_solo_ve_lo_suyo(self):
        Perfil.objects.filter(user=self.asesora2).update(recibe_leads=False)
        _, op, _ = services.registrar_entrante(Canal.WEB, "Luis", "Consulta", telefono="0990000001")
        self.assertEqual(op.responsable, self.asesora)
        self.entrar(self.asesora2)
        self.assertEqual(self.client.get(reverse("crm:oportunidad", args=[op.pk])).status_code, 403)
        self.entrar(self.asesora)
        self.assertEqual(self.client.get(reverse("crm:oportunidad", args=[op.pk])).status_code, 200)

    def test_boton_crm_en_bienvenida(self):
        self.entrar(self.asesora)
        r = self.client.get(reverse("econotec:bienvenida"))
        self.assertContains(r, 'class="dashboard-crm-btn"')
        self.entrar(self.tecnico)
        r = self.client.get(reverse("econotec:bienvenida"))
        self.assertNotContains(r, 'class="dashboard-crm-btn"')


class RegistroTests(BaseCRM):
    def test_registrar_cliente_y_enlazar_con_econotec(self):
        Cliente.objects.create(cedula="0912345678", nombres="María López", whatsapp="0987654321")
        self.entrar(self.asesora)
        cat = Categoria.objects.get(nombre="Reparación de laptops")
        r = self.client.post(reverse("crm:cliente_nuevo"), {
            "canal": "whatsapp", "nombre": "María López", "telefono": "0987654321", "ruc": "",
            "sede": "quito", "servicio": cat.nombre, "equipo": "HP Pavilion", "etapa": "nuevo",
            "valor": "0", "cantidad": "1", "etiquetas": [Etiqueta.objects.get(nombre="Urgente").pk],
            "seguimiento_tipo": "llamada",
        })
        self.assertEqual(r.status_code, 302)
        op = Oportunidad.objects.get()
        self.assertEqual((op.sede, op.equipo, op.responsable), ("quito", "HP Pavilion", self.asesora))
        self.assertEqual(op.contacto.cliente_econotec.cedula, "0912345678")
        self.assertEqual(list(op.etiquetas.values_list("nombre", flat=True)), ["Urgente"])

    def test_mover_en_el_pipeline(self):
        self.entrar(self.admin)
        _, op, _ = services.registrar_entrante(Canal.LLAMADA, "Pedro", "Llamó", telefono="0991111111")
        r = self.client.post(reverse("crm:oportunidad_mover", args=[op.pk]), json.dumps({"etapa": "ganado"}),
                             content_type="application/json")
        self.assertEqual(r.json()["etapa"], "Equipo ingresado")


class WhatsAppTests(BaseCRM):
    def test_bot_categoria_y_detalle(self):
        _, op, _ = services.registrar_entrante(Canal.WHATSAPP, "Rosa", "hola", telefono="0992222222")
        conv = Conversacion.objects.get()
        r1 = bot.responder(conv, "mi impresora no imprime", op)
        self.assertIn("Impresoras", r1)
        op.refresh_from_db()
        self.assertEqual(op.servicio, "Impresoras")
        r2 = bot.responder(conv, "Epson L3250, sale manchada", op)
        self.assertIn("Anotado", r2)

    def test_webhook_api_sin_conectar(self):
        r = self.client.post(reverse("crm:api_whatsapp_webhook"), "{}", content_type="application/json")
        self.assertEqual(r.status_code, 404)

    @override_settings(WA_API_TOKEN="t", WA_API_PHONE_ID="123", WA_API_VERIFY_TOKEN="v", WA_API_APP_SECRET="")
    def test_webhook_api_conectada(self):
        r = self.client.get(reverse("crm:api_whatsapp_webhook"),
                            {"hub.mode": "subscribe", "hub.verify_token": "v", "hub.challenge": "42"})
        self.assertEqual(r.content, b"42")
        payload = {"entry": [{"changes": [{"value": {
            "contacts": [{"wa_id": "593993333333", "profile": {"name": "Jorge"}}],
            "messages": [{"from": "593993333333", "id": "wamid.1", "type": "text", "text": {"body": "hola"}}],
        }}]}]}
        with mock.patch("crm.whatsapp_api.enviar", return_value=(True, "enviado por la API de WhatsApp")) as env:
            r = self.client.post(reverse("crm:api_whatsapp_webhook"), json.dumps(payload), content_type="application/json")
        self.assertEqual(r.status_code, 200)
        self.assertTrue(Contacto.objects.filter(telefono="593993333333", nombre="Jorge").exists())
        env.assert_called_once()


class BandejaTests(BaseCRM):
    def setUp(self):
        Perfil.objects.filter(user=self.asesora2).update(recibe_leads=False)
        self.conv, self.op, _ = services.registrar_entrante(Canal.WHATSAPP, "Rosa", "hola", telefono="0992222222")
        self.entrar(self.admin)

    def test_chat_asignado_a_la_responsable_y_filtros(self):
        self.assertEqual(self.conv.asignado, self.asesora)
        url = reverse("crm:bandeja")
        for f in ["", "mia", "sin_asignar", "sin_responder", "seguimiento", "no_leido"]:
            self.assertEqual(self.client.get(url, {"f": f, "modo": "bot"}).status_code, 200, f)
        r = self.client.get(url, {"f": "sin_responder"})
        self.assertContains(r, "Rosa")
        self.assertContains(r, "El bot está activo")

    def test_acciones(self):
        url = reverse("crm:bandeja_accion", args=[self.conv.pk])
        self.client.post(url, {"accion": "asignar", "usuario": self.asesora2.pk})
        self.client.post(url, {"accion": "seguimiento"})
        self.client.post(url, {"accion": "bot"})
        self.client.post(url, {"accion": "etiquetas", "nueva": "Consola"})
        self.client.post(url, {"accion": "etapa", "etapa": "propuesta"})
        self.conv.refresh_from_db()
        self.op.refresh_from_db()
        self.assertEqual(self.conv.asignado, self.asesora2)
        self.assertTrue(self.conv.seguimiento)
        self.assertFalse(self.conv.bot_activo)
        self.assertEqual(list(self.op.etiquetas.values_list("nombre", flat=True)), ["Consola"])
        self.assertEqual(self.op.etapa, "propuesta")
        r = self.client.get(reverse("crm:bandeja"), {"f": "seguimiento", "modo": "humano"})
        self.assertContains(r, "Rosa")

    def test_eliminar_chat_solo_admin_y_el_cliente_queda(self):
        url = reverse("crm:bandeja_accion", args=[self.conv.pk])
        self.assertContains(self.client.get(reverse("crm:bandeja_conv", args=[self.conv.pk])), "Eliminar chat")
        self.entrar(self.asesora)
        self.assertNotContains(self.client.get(reverse("crm:bandeja_conv", args=[self.conv.pk])), "Eliminar chat")
        self.assertEqual(self.client.post(url, {"accion": "eliminar"}).status_code, 403)
        self.assertTrue(Conversacion.objects.filter(pk=self.conv.pk).exists())
        self.entrar(self.admin)
        r = self.client.post(url, {"accion": "eliminar"})
        self.assertRedirects(r, reverse("crm:bandeja"), fetch_redirect_response=False)
        self.assertFalse(Conversacion.objects.filter(pk=self.conv.pk).exists())
        self.assertFalse(Mensaje.objects.filter(conversacion_id=self.conv.pk).exists())
        self.assertTrue(Oportunidad.objects.filter(pk=self.op.pk).exists())
        # Si vuelve a escribir, se abre un chat nuevo con el mismo cliente
        services.registrar_entrante(Canal.WHATSAPP, "Rosa", "hola otra vez", telefono="0992222222")
        nueva = Conversacion.objects.get()
        self.assertEqual(nueva.contacto_id, self.op.contacto_id)

    def test_responder_por_wa_me_asigna_y_pausa_bot(self):
        Conversacion.objects.filter(pk=self.conv.pk).update(asignado=None)
        r = self.client.post(reverse("crm:bandeja_conv", args=[self.conv.pk]), {"texto": "Hola Rosa", "via": "wa"})
        self.assertEqual(r.status_code, 302)
        self.conv.refresh_from_db()
        self.assertEqual(self.conv.asignado, self.admin)
        self.assertFalse(self.conv.bot_activo)


class FlujosTests(BaseCRM):
    """Motor de flujos: disparadores, opciones, acciones, espera, orden y simulador."""

    def setUp(self):
        from . import flujo_ejemplo
        from .models import Flujo

        Perfil.objects.filter(user=self.asesora2).update(recibe_leads=False)
        self.ejemplo = Flujo.objects.get(nombre=flujo_ejemplo.NOMBRE)
        self.ejemplo.activo = True
        self.ejemplo.save()

    def _llega(self, texto, numero="593995550001", i=[0]):
        from django.conf import settings

        i[0] += 1
        return self.client.post(
            reverse("crm:api_whatsapp_qr"),
            json.dumps({"numero": numero, "nombre": "Ana Cliente", "texto": texto, "id": f"t-{i[0]}"}),
            content_type="application/json", HTTP_X_BRIDGE_TOKEN=settings.WA_QR_TOKEN,
        ).json()

    def test_menu_reparacion_cambia_etapa_etiqueta_y_guarda_equipo(self):
        r = self._llega("Hola")
        self.assertTrue(r.get("flujo"))
        self.assertIn("Bienvenido", r["respuestas"][0])
        self.assertIn("*3.* Hablar con asesora", r["respuestas"][1])
        r = self._llega("1")
        self.assertIn("marca y modelo", r["respuestas"][0])
        op = Oportunidad.objects.get()
        self.assertEqual(op.etapa, "contactado")
        self.assertIn("Reparación", list(op.etiquetas.values_list("nombre", flat=True)))
        r = self._llega("Epson L3250 no imprime")
        self.assertIn("Epson L3250", r["respuestas"][0])
        op.refresh_from_db()
        self.assertEqual(op.equipo, "Epson L3250 no imprime")
        conv = Conversacion.objects.get()
        self.assertEqual(conv.estado_flujo.nodo, "")  # terminó
        from .models import Actividad

        self.assertTrue(Actividad.objects.filter(tipo="flujo", detalle__contains="Etapa → Contactado").exists())

    def test_opcion_3_pausa_bot_y_asigna(self):
        self._llega("buenas")
        r = self._llega("3")
        self.assertIn("asesora", r["respuestas"][0])
        conv = Conversacion.objects.get()
        self.assertFalse(conv.bot_activo)
        self.assertTrue(conv.seguimiento)
        self.assertEqual(conv.asignado, self.asesora)
        # Con el bot pausado ya no responden ni flujos ni EconoBot
        self.assertEqual(self._llega("hola otra vez")["respuestas"], [])

    def test_respuesta_no_valida_vuelve_al_menu(self):
        self._llega("hola")
        r = self._llega("no sé")
        self.assertIn("No te entendí", r["respuestas"][0])
        self.assertIn("*1.* Reparación", r["respuestas"][1])
        self.assertEqual(self._llega("Cotización")["respuestas"][0][:9], "Perfecto.")
        self.assertEqual(Oportunidad.objects.get().etapa, "propuesta")

    def test_sin_flujo_que_coincida_responde_econobot(self):
        r = self._llega("mi consola no prende")
        self.assertFalse(r.get("flujo"))
        self.assertIn("Consolas", r["respuestas"][0])

    def test_orden_del_centro_de_ia(self):
        from .models import Flujo

        primero = Flujo.objects.create(nombre="Todo", activo=True, orden=0, datos={
            "nodos": {"a": {"tipo": "disparador", "config": {"evento": "mensaje"}},
                      "b": {"tipo": "mensaje", "config": {"modo": "texto", "texto": "Primero"}}},
            "conexiones": [{"de": "a", "salida": "sig", "a": "b"}]})
        self.assertEqual(self._llega("hola")["respuestas"], ["Primero"])
        primero.orden = 5
        primero.save()
        self.assertIn("Bienvenido", self._llega("hola", numero="593995550002")["respuestas"][0])

    def test_condicion_y_espera_con_cron(self):
        from datetime import timedelta

        from django.utils import timezone

        from . import flujos
        from .models import EstadoFlujo, Flujo

        self.ejemplo.activo = False
        self.ejemplo.save()
        Flujo.objects.create(nombre="Espera", activo=True, datos={
            "nodos": {
                "a": {"tipo": "disparador", "config": {"evento": "palabra", "palabras": "precio"}},
                "c": {"tipo": "condicion", "config": {"ramas": [{"tipo": "texto", "valor": "impresora"}]}},
                "m1": {"tipo": "mensaje", "config": {"modo": "texto", "texto": "Impresoras desde $15"}},
                "m2": {"tipo": "mensaje", "config": {"modo": "texto", "texto": "Depende del equipo"}},
                "e": {"tipo": "espera", "config": {"cantidad": 10, "unidad": "minutos"}},
                "m3": {"tipo": "mensaje", "config": {"modo": "texto", "texto": "¿Te ayudo en algo más?"}},
            },
            "conexiones": [{"de": "a", "salida": "sig", "a": "c"}, {"de": "c", "salida": "r0", "a": "m1"},
                           {"de": "c", "salida": "no", "a": "m2"}, {"de": "m1", "salida": "sig", "a": "e"},
                           {"de": "e", "salida": "sig", "a": "m3"}]})
        self.assertEqual(self._llega("precio de impresora")["respuestas"], ["Impresoras desde $15"])
        est = EstadoFlujo.objects.get()
        self.assertEqual(est.esperando, "espera")
        self.assertEqual(self._llega("ok")["respuestas"], [])  # no interrumpe la espera
        EstadoFlujo.objects.update(reanudar_en=timezone.now() - timedelta(seconds=1))
        with mock.patch("crm.whatsapp_qr.enviar", return_value=(True, "enviado por WhatsApp")) as env:
            self.assertEqual(flujos.procesar_pendientes(), 1)
        env.assert_called_once()
        self.assertEqual(Conversacion.objects.get().mensajes.last().texto, "¿Te ayudo en algo más?")
        self.assertEqual(self._llega("precio", numero="593995550003")["respuestas"], ["Depende del equipo"])

    def test_cambio_de_etapa_dispara_flujo(self):
        from .models import Flujo

        Flujo.objects.create(nombre="Cotizado", activo=True, datos={
            "nodos": {"a": {"tipo": "disparador", "config": {"evento": "cambio_etapa", "etapa": "propuesta"}},
                      "b": {"tipo": "mensaje", "config": {"modo": "texto", "texto": "Te enviamos la cotización"}}},
            "conexiones": [{"de": "a", "salida": "sig", "a": "b"}]})
        _, op, _ = services.registrar_entrante(Canal.WHATSAPP, "Leo", "hola", telefono="0993334444")
        with mock.patch("crm.whatsapp_qr.enviar", return_value=(True, "enviado por WhatsApp")):
            services.cambiar_etapa(op, "propuesta", self.admin)
        self.assertEqual(Conversacion.objects.get().mensajes.last().texto, "Te enviamos la cotización")

    def test_simulador_no_toca_nada(self):
        from . import flujo_ejemplo, flujos

        r = flujos.simular(flujo_ejemplo.datos(), "hola")
        r = flujos.simular(flujo_ejemplo.datos(), "3", r["estado"])
        self.assertFalse(r["estado"]["bot_activo"])
        self.assertTrue(r["terminado"])
        self.assertEqual(Conversacion.objects.count(), 0)
        self.assertFalse(Etiqueta.objects.filter(nombre="Reparación").exists())

    def test_pantallas_y_api_del_editor(self):
        from .models import Flujo

        self.entrar(self.admin)
        for nombre in ["flujos", "centro_ia"]:
            self.assertEqual(self.client.get(reverse(f"crm:{nombre}")).status_code, 200)
        self.assertContains(self.client.get(reverse("crm:flujo_editar", args=[self.ejemplo.pk])), "fx-datos")
        r = self.client.post(reverse("crm:flujo_probar", args=[self.ejemplo.pk]),
                             json.dumps({"texto": "hola"}), content_type="application/json")
        self.assertEqual(r.json()["nodo"], "n3")
        r = self.client.post(reverse("crm:flujo_guardar", args=[self.ejemplo.pk]),
                             json.dumps({"nombre": "Sin disparador", "datos": {"nodos": {}, "conexiones": []}}),
                             content_type="application/json")
        self.assertFalse(r.json()["activo"])  # con errores vuelve a borrador
        nuevo = Flujo.objects.create(nombre="B", orden=9)
        self.client.post(reverse("crm:flujos_orden"), json.dumps({"orden": [nuevo.pk, self.ejemplo.pk]}),
                         content_type="application/json")
        self.assertEqual(Flujo.objects.get(pk=nuevo.pk).orden, 1)
        self.entrar(self.asesora)
        self.assertEqual(self.client.get(reverse("crm:flujos")).status_code, 403)


class EstadisticasFlujosTests(BaseCRM):
    """Estadísticas de flujos: entradas, pasos por caja y salidas elegidas."""

    def setUp(self):
        Perfil.objects.filter(user=self.asesora2).update(recibe_leads=False)

    def _llega(self, texto, i=[0]):
        from django.conf import settings

        i[0] += 1
        return self.client.post(
            reverse("crm:api_whatsapp_qr"),
            json.dumps({"numero": "593996660001", "nombre": "Ana", "texto": texto, "id": f"f2-{i[0]}"}),
            content_type="application/json", HTTP_X_BRIDGE_TOKEN=settings.WA_QR_TOKEN,
        ).json()

    def test_estadisticas(self):
        from . import flujo_ejemplo
        from .models import EjecucionFlujo, Flujo

        Flujo.objects.update(activo=False)
        ej = Flujo.objects.get(nombre=flujo_ejemplo.NOMBRE)
        ej.activo = True
        ej.save()
        self._llega("hola")
        self._llega("2")
        self.assertEqual(EjecucionFlujo.objects.get(flujo=ej).estado, "terminado")
        self.entrar(self.admin)
        j = self.client.get(reverse("crm:flujo_estadisticas", args=[ej.pk]), {"formato": "json"}).json()
        self.assertEqual(j["total"], 1)
        self.assertEqual(j["visitas"]["n3"], 1)
        self.assertEqual(j["salidas"]["n3"], {"op1": 1})
        r = self.client.get(reverse("crm:flujo_estadisticas", args=[ej.pk]), {"nodo": "n3"})
        self.assertContains(r, "2. Cotización")
        self.assertContains(r, "eligió «2. Cotización»")
        self.assertContains(self.client.get(reverse("crm:flujo_editar", args=[ej.pk])), "fxEst")


class UbicacionesFlujoTests(BaseCRM):
    """«Si dice esto → responde esto»: condición por texto, opciones y acciones, sin IA."""

    def setUp(self):
        from . import flujo_ejemplo
        from .models import Flujo

        Flujo.objects.update(activo=False)
        Flujo.objects.filter(nombre=flujo_ejemplo.NOMBRE_UBICACIONES).update(activo=True)

    def _llega(self, texto, numero, i=[0]):
        from django.conf import settings

        i[0] += 1
        return self.client.post(
            reverse("crm:api_whatsapp_qr"),
            json.dumps({"numero": numero, "nombre": "Luis", "texto": texto, "id": f"ub-{i[0]}"}),
            content_type="application/json", HTTP_X_BRIDGE_TOKEN=settings.WA_QR_TOKEN,
        ).json()

    def test_dice_la_ciudad_y_recibe_esa_ubicacion(self):
        r = self._llega("¿Dónde están ubicados en Quito?", "593997770001")
        self.assertIn("Torrenova", r["respuestas"][0])
        op = Oportunidad.objects.get()
        self.assertEqual(op.sede, "quito")
        self.assertEqual(list(op.etiquetas.values_list("nombre", flat=True)), ["Quito"])

    def test_sin_ciudad_pregunta_y_espera(self):
        r = self._llega("cual es la dirección?", "593997770002")
        self.assertIn("¿De qué ciudad", r["respuestas"][0])
        r = self._llega("Guayaquil", "593997770002")
        self.assertIn("Econotec Guayaquil", r["respuestas"][0])
        self.assertEqual(Oportunidad.objects.get().sede, "guayaquil")

    def test_otra_pregunta_no_entra_al_flujo(self):
        r = self._llega("mi laptop no prende", "593997770003")
        self.assertFalse(r.get("flujo"))


class PantallasCompletasTests(BaseCRM):
    """Abre todas las pantallas del CRM con datos reales para detectar errores de plantilla o de vista."""

    def setUp(self):
        from . import flujo_ejemplo
        from .models import Flujo, Seguimiento

        Perfil.objects.filter(user=self.asesora2).update(recibe_leads=False)
        self.conv, self.op, _ = services.registrar_entrante(Canal.WHATSAPP, "Marta Ruiz", "hola", telefono="0991112222")
        Flujo.objects.filter(nombre=flujo_ejemplo.NOMBRE).update(activo=True)
        from django.conf import settings

        self.client.post(reverse("crm:api_whatsapp_qr"),
                         json.dumps({"numero": "593991113333", "nombre": "Pepe", "texto": "hola", "id": "smoke-1"}),
                         content_type="application/json", HTTP_X_BRIDGE_TOKEN=settings.WA_QR_TOKEN)
        from django.utils import timezone

        Seguimiento.objects.create(oportunidad=self.op, responsable=self.asesora, titulo="Llamar",
                                   fecha_hora=timezone.now())
        self.flujo = Flujo.objects.get(nombre=flujo_ejemplo.NOMBRE)
        self.etiqueta = Etiqueta.objects.first()

    def _rutas(self):
        sin = ["dashboard", "clientes", "cliente_nuevo", "oportunidades", "bitacora", "actividad_nueva", "seguimientos",
               "seguimiento_nuevo", "etiquetas", "whatsapp", "whatsapp_conexion", "bandeja", "notificaciones",
               "usuarios", "integraciones", "flujos", "centro_ia", "respuesta_nueva", "categoria_nueva"]
        con = [("oportunidad", self.op.pk), ("cliente_editar", self.op.pk), ("bandeja_conv", self.conv.pk),
               ("etiqueta_editar", self.etiqueta.pk), ("flujo_editar", self.flujo.pk),
               ("flujo_estadisticas", self.flujo.pk), ("usuario_editar", self.asesora2.pk),
               ("categoria_editar", Categoria.objects.first().pk)]
        return [reverse(f"crm:{n}") for n in sin] + [reverse(f"crm:{n}", args=[pk]) for n, pk in con]

    def test_admin_abre_todo(self):
        self.entrar(self.admin)
        for url in self._rutas() + [reverse("crm:clientes") + "?etapa=nuevo&sede=quito&q=marta",
                                    reverse("crm:bandeja") + "?f=sin_responder&modo=bot&q=pe",
                                    reverse("crm:flujo_estadisticas", args=[self.flujo.pk]) + "?dias=0&nodo=n3",
                                    reverse("crm:bitacora") + "?exportar=csv",
                                    reverse("crm:seguimientos") + "?anio=2026&mes=2"]:
            r = self.client.get(url)
            self.assertIn(r.status_code, (200, 302), url)

    def test_asesora_y_tecnico(self):
        self.entrar(self.asesora)
        solo_supervisor = ("usuarios", "integraciones", "flujos", "centro-ia", "whatsapp/", "categorias", "respuestas",
                           f"etiquetas/{self.etiqueta.pk}/")
        for url in self._rutas():
            r = self.client.get(url)
            if any(s in url for s in solo_supervisor):
                self.assertIn(r.status_code, (200, 302, 403), url)
            else:
                self.assertIn(r.status_code, (200, 302), url)
        self.entrar(self.tecnico)
        for url in self._rutas():
            self.assertEqual(self.client.get(url).status_code, 403, url)


class ValidacionFlujosTests(TestCase):
    """Un flujo con cajas vacías no se puede activar y dice exactamente qué falta."""

    def test_ejemplos_validos(self):
        from . import flujo_ejemplo, flujos

        self.assertEqual(flujos.validar(flujo_ejemplo.datos()), [])
        self.assertEqual(flujos.validar(flujo_ejemplo.datos_ubicaciones()), [])

    def test_detecta_lo_que_falta(self):
        from . import flujos

        datos = {"nodos": {
            "n1": {"tipo": "disparador", "config": {"evento": "palabra", "palabras": ""}},
            "n2": {"tipo": "mensaje", "config": {"modo": "opciones", "texto": "", "opciones": ["Sí", ""]}},
            "n3": {"tipo": "condicion", "config": {"ramas": [{"tipo": "texto", "valor": ""}]}},
            "n4": {"tipo": "accion", "config": {"acciones": [{"tipo": "etiqueta_agregar", "valor": ""},
                                                             {"tipo": "guardar_campo", "campo": "", "valor": "x"}]}},
            "n5": {"tipo": "espera", "config": {"cantidad": 0}},
        }, "conexiones": [{"de": "n1", "salida": "sig", "a": "n2"}, {"de": "n2", "salida": "op0", "a": "n9"}]}
        errores = " | ".join(flujos.validar(datos))
        for esperado in ["(n1): escribe las palabras", "(n2): el mensaje está vacío", "(n2): hay una opción sin texto",
                         "(n3): la rama 1", "(n4): la acción 1", "(n4): la acción 2", "(n5): la espera", "línea suelta"]:
            self.assertIn(esperado, errores)

    def test_no_se_activa_con_errores(self):
        from .models import Flujo

        admin = User.objects.create_superuser("jefe2", "j2@x.com", "clave-larga-123")
        f = Flujo.objects.create(nombre="Vacío", datos={"nodos": {"n1": {"tipo": "disparador", "config": {}}},
                                                        "conexiones": []})
        self.client.force_login(admin)
        r = self.client.post(reverse("crm:flujo_activar", args=[f.pk]), HTTP_X_REQUESTED_WITH="fetch")
        self.assertEqual(r.status_code, 400)
        self.assertIn("conéctalo", r.json()["error"])
        f.refresh_from_db()
        self.assertFalse(f.activo)
        self.assertContains(self.client.get(reverse("crm:flujos")), "1 por completar")


@override_settings(WA_QR_ACTIVO=True, WA_QR_TOKEN="tok", WA_QR_URL="http://127.0.0.1:3010")
class DesconectarWhatsAppTests(BaseCRM):
    url = reverse("crm:whatsapp_desconectar")

    def test_admin_desconecta_el_numero(self):
        self.entrar(self.admin)
        with mock.patch("crm.whatsapp_qr._pedir", return_value={"ok": True, "numero": "593939746169"}) as pedir:
            r = self.client.post(self.url, follow=True)
        self.assertEqual(pedir.call_args_list[0], mock.call("/desconectar", {}, timeout=5))
        self.assertRedirects(r, reverse("crm:whatsapp_conexion"))
        self.assertContains(r, "Se está desconectando el número +593939746169")

    def test_boton_en_la_pagina_de_conexion(self):
        self.entrar(self.admin)
        with mock.patch("crm.whatsapp_qr._pedir", return_value={"estado": "conectado", "qr": None, "numero": "593"}):
            r = self.client.get(reverse("crm:whatsapp_conexion"))
        self.assertContains(r, f'action="{self.url}"')
        self.assertContains(r, "Desconectar número")

    def test_programa_del_qr_viejo_avisa_que_hay_que_reiniciarlo(self):
        import urllib.error
        self.entrar(self.admin)
        error = urllib.error.HTTPError(self.url, 404, "Not Found", {}, None)
        with mock.patch("crm.whatsapp_qr._pedir", side_effect=error):
            r = self.client.post(self.url, follow=True)
        self.assertContains(r, "sudo systemctl restart econotec-whatsapp")

    def test_sin_numero_conectado_muestra_el_motivo(self):
        import io
        import urllib.error
        self.entrar(self.admin)
        cuerpo = io.BytesIO(json.dumps({"ok": False, "error": "No hay ningún número conectado"}).encode())
        error = urllib.error.HTTPError(self.url, 409, "Conflict", {}, cuerpo)
        with mock.patch("crm.whatsapp_qr._pedir", side_effect=error):
            r = self.client.post(self.url, follow=True)
        self.assertContains(r, "No hay ningún número conectado")

    def test_programa_del_qr_cerrado(self):
        self.entrar(self.admin)
        with mock.patch("crm.whatsapp_qr._pedir", side_effect=OSError("conexión rechazada")):
            r = self.client.post(self.url, follow=True)
        self.assertContains(r, "El programa del QR no está abierto.")

    def test_asesora_no_puede_desconectar(self):
        self.entrar(self.asesora)
        with mock.patch("crm.whatsapp_qr._pedir") as pedir:
            r = self.client.post(self.url)
        self.assertEqual(r.status_code, 403)
        pedir.assert_not_called()

    def test_solo_por_post(self):
        self.entrar(self.admin)
        with mock.patch("crm.whatsapp_qr._pedir") as pedir:
            r = self.client.get(self.url)
        self.assertEqual(r.status_code, 405)
        pedir.assert_not_called()
