"""Pruebas de la Bandeja de entrada con Messenger e Instagram (API de Meta)."""
import hashlib
import hmac
import json
import time
from datetime import timedelta
from unittest import mock

from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from . import flujos, meta_api, meta_entrada, services
from .forms import ClienteForm
from .models import (
    Actividad, Canal, Configuracion, Contacto, Conversacion, EstadoFlujo, Flujo, IdentidadCanal, Mensaje, Notificacion,
    Oportunidad, OrigenAnuncio, Perfil,
)
from .tests import BaseCRM

CLAVES = dict(META_APP_SECRET="secreto-app", META_VERIFY_TOKEN="verifica", META_PAGE_ID="100", META_PAGE_TOKEN="token-pagina",
              META_IG_ID="200", META_GRAPH_VERSION="v27.0", WA_API_TOKEN="", WA_API_PHONE_ID="", WA_QR_ACTIVO=False)
NEGOCIO = {"messenger": "100", "instagram": "200"}
ANUNCIO = {"source": "ADS", "type": "OPEN_THREAD", "ad_id": "777", "ref": "promo",
           "ads_context_data": {"ad_title": "Reparamos tu laptop"}}


def evento(canal="messenger", persona="555", texto="hola", mid="m1", eco=False, **mensaje):
    m = {"mid": mid, **mensaje}
    if texto is not None:
        m["text"] = texto
    negocio = NEGOCIO[canal]
    if eco:
        m["is_echo"] = True
    return {"sender": {"id": negocio if eco else persona}, "recipient": {"id": persona if eco else negocio},
            "timestamp": int(time.time() * 1000), "message": m}


def sobre(*eventos, canal="messenger"):
    return {"object": "page" if canal == "messenger" else "instagram",
            "entry": [{"id": NEGOCIO[canal], "messaging": list(eventos)}]}


@override_settings(**CLAVES)
class BaseMeta(BaseCRM):
    def setUp(self):
        Perfil.objects.filter(user=self.asesora2).update(recibe_leads=False)
        self.envios = []
        n = iter(range(1, 1000))

        def _graph(ruta, datos=None):
            if datos is None:
                return {"first_name": "Rosa", "last_name": "Paz"} if ruta.startswith("555") else {"name": "Ana Pérez", "username": "anaperez"}
            self.envios.append(datos)
            return {"message_id": f"propio-{next(n)}"}

        for p in (mock.patch.object(meta_api, "_graph", side_effect=_graph),
                  mock.patch.object(meta_entrada, "en_segundo_plano", side_effect=lambda f, *a: f(*a))):
            p.start()
            self.addCleanup(p.stop)

    def recibir(self, *eventos, canal="messenger", payload=None, firma=None):
        cuerpo = json.dumps(payload or sobre(*eventos, canal=canal)).encode()
        if firma is None:
            firma = "sha256=" + hmac.new(b"secreto-app", cuerpo, hashlib.sha256).hexdigest()
        return self.client.post(reverse("crm:api_meta_webhook"), cuerpo, content_type="application/json",
                                HTTP_X_HUB_SIGNATURE_256=firma)

    def encender(self, **campos):
        Configuracion.actual()
        Configuracion.objects.filter(pk=1).update(**(campos or {"bot_messenger": True, "bot_instagram": True}))


class DatosTests(BaseMeta):
    def test_bot_apagado_por_canal_al_inicio(self):
        cfg = Configuracion.actual()
        self.assertTrue(cfg.bot_para(Canal.WHATSAPP))
        self.assertFalse(cfg.bot_para(Canal.MESSENGER))
        self.assertFalse(cfg.bot_para(Canal.INSTAGRAM))
        cfg.bot_messenger = True
        self.assertTrue(cfg.bot_para(Canal.MESSENGER))
        cfg.bot_activo = False
        self.assertFalse(cfg.bot_para(Canal.MESSENGER))

    def test_plazo_para_responder(self):
        self.recibir(evento())
        conv = Conversacion.objects.get()
        self.assertFalse(conv.plazo_vencido)
        conv.mensajes.update(fecha=timezone.now() - timedelta(hours=25))
        self.assertTrue(Conversacion.objects.get().plazo_vencido)
        OrigenAnuncio.objects.create(contacto=conv.contacto, conversacion=conv, canal=conv.canal, anuncio_id="1",
                                     fecha=timezone.now() - timedelta(days=6))
        self.assertFalse(Conversacion.objects.get().plazo_vencido)
        OrigenAnuncio.objects.update(fecha=timezone.now() - timedelta(days=8))
        self.assertTrue(Conversacion.objects.get().plazo_vencido)

    def test_whatsapp_no_tiene_plazo_en_esta_etapa(self):
        conv, _, _ = services.registrar_entrante(Canal.WHATSAPP, "Rosa", "hola", telefono="0992222222")
        conv.mensajes.update(fecha=timezone.now() - timedelta(days=30))
        self.assertIsNone(conv.plazo_hasta)
        self.assertFalse(conv.plazo_vencido)

    def test_registrar_cliente_no_ofrece_los_canales_nuevos(self):
        valores = [v for v, _ in ClienteForm().fields["canal"].choices]
        self.assertNotIn("messenger", valores)
        self.assertNotIn("instagram", valores)
        self.assertIn("redes", valores)


class WebhookTests(BaseMeta):
    def test_verificacion(self):
        url = reverse("crm:api_meta_webhook")
        d = {"hub.mode": "subscribe", "hub.verify_token": "verifica", "hub.challenge": "42"}
        self.assertEqual(self.client.get(url, d).content, b"42")
        self.assertEqual(self.client.get(url, {**d, "hub.verify_token": "otra"}).status_code, 403)
        self.assertEqual(self.client.get(url, {**d, "hub.verify_token": "ñ"}).status_code, 403)

    def test_firma_falsa_o_ausente(self):
        for firma in ("sha256=falsa", "", "ñ"):
            self.assertEqual(self.recibir(evento(), firma=firma).status_code, 403)
        self.assertFalse(Mensaje.objects.exists())

    def test_sin_claves_no_acepta_nada(self):
        with override_settings(META_APP_SECRET=""):
            self.assertEqual(self.recibir(evento()).status_code, 404)

    def test_json_con_forma_rara_no_rompe(self):
        for p in ([], {"entry": "x"}, {"entry": [None, {"messaging": [None, {"sender": None}]}]}):
            cuerpo = json.dumps(p).encode()
            firma = "sha256=" + hmac.new(b"secreto-app", cuerpo, hashlib.sha256).hexdigest()
            r = self.client.post(reverse("crm:api_meta_webhook"), cuerpo, content_type="application/json",
                                 HTTP_X_HUB_SIGNATURE_256=firma)
            self.assertIn(r.status_code, (200, 400))

    def test_mensaje_nuevo_en_ambos_canales(self):
        self.assertEqual(self.recibir(evento()).status_code, 200)
        self.assertEqual(self.recibir(evento("instagram", "888", mid="m2"), canal="instagram").status_code, 200)
        rosa, ana = Conversacion.objects.get(canal="messenger"), Conversacion.objects.get(canal="instagram")
        self.assertEqual(rosa.contacto.nombre, "Rosa Paz")
        self.assertEqual(ana.contacto.nombre, "Ana Pérez")
        self.assertEqual(IdentidadCanal.objects.get(canal="instagram").usuario, "anaperez")
        self.assertEqual(rosa.asignado, self.asesora)
        self.assertEqual(rosa.contacto.oportunidades.get().canal, "messenger")
        self.assertTrue(Actividad.objects.filter(tipo="messenger").exists())

    def test_sin_nombre_de_meta_queda_nombre_generico(self):
        meta_api._graph.side_effect = OSError("sin red")
        self.recibir(evento())
        self.assertEqual(Contacto.objects.get().nombre, "Cliente de Messenger")

    def test_nombre_editado_a_mano_no_se_pisa(self):
        self.recibir(evento())
        Contacto.objects.update(nombre="Rosita")
        self.recibir(evento(mid="m2"))
        self.assertEqual(Contacto.objects.get().nombre, "Rosita")

    def test_repetido_no_se_duplica(self):
        self.recibir(evento())
        self.recibir(evento())
        self.assertEqual(Mensaje.objects.count(), 1)
        self.assertEqual(Conversacion.objects.get().no_leidos, 1)

    def test_archivo(self):
        self.recibir(evento(texto=None, attachments=[{"type": "image", "payload": {"url": "https://x/y.jpg"}}]))
        self.assertEqual(Mensaje.objects.get().texto, "[imagen recibida]")

    def test_anuncio_en_ambos_canales(self):
        self.recibir(evento(referral=ANUNCIO))
        self.recibir(evento("instagram", "888", mid="m2", referral=ANUNCIO), canal="instagram")
        self.assertEqual(OrigenAnuncio.objects.count(), 2)
        o = OrigenAnuncio.objects.get(canal="messenger")
        self.assertEqual((o.anuncio_id, o.titulo, o.ref), ("777", "Reparamos tu laptop", "promo"))
        self.assertEqual(o.oportunidad, Oportunidad.objects.get(canal="messenger"))

    def test_boton_inicial_con_anuncio(self):
        self.recibir({"sender": {"id": "555"}, "recipient": {"id": "100"}, "timestamp": 1,
                      "postback": {"mid": "p1", "title": "Empezar", "payload": "X", "referral": ANUNCIO}})
        self.assertEqual(Mensaje.objects.get().texto, "Empezar")
        self.assertEqual(OrigenAnuncio.objects.get().anuncio_id, "777")

    def test_anuncio_con_chat_ya_abierto(self):
        self.recibir(evento())
        self.recibir({"sender": {"id": "555"}, "recipient": {"id": "100"}, "timestamp": 1, "referral": ANUNCIO})
        self.assertEqual(Mensaje.objects.count(), 1)
        self.assertEqual(OrigenAnuncio.objects.get().conversacion, Conversacion.objects.get())

    def test_otra_pagina_se_ignora(self):
        e = evento()
        e["recipient"]["id"] = "999"
        self.assertEqual(self.recibir(e).status_code, 200)
        self.assertFalse(Mensaje.objects.exists())

    def test_vuelve_al_mismo_cliente_con_el_chat_eliminado(self):
        self.recibir(evento())
        contacto = Contacto.objects.get()
        Conversacion.objects.all().delete()
        self.recibir(evento(mid="m2"))
        self.assertEqual(Contacto.objects.count(), 1)
        self.assertEqual(Conversacion.objects.get().contacto, contacto)

    def test_un_evento_con_error_no_frena_al_siguiente(self):
        real = meta_entrada.registrar

        def falla(ev):
            if ev["mid"] == "malo":
                raise ValueError("x")
            return real(ev)

        with mock.patch.object(meta_entrada, "registrar", side_effect=falla), self.assertLogs("crm.views_api", "ERROR"):
            r = self.recibir(evento(mid="malo"), evento(mid="bueno"))
        self.assertEqual(r.status_code, 200)
        self.assertEqual(Mensaje.objects.get().externo_id, "bueno")


class RespuestasTests(BaseMeta):
    def setUp(self):
        super().setUp()
        self.recibir(evento())
        self.conv = Conversacion.objects.get()
        self.url = reverse("crm:bandeja_conv", args=[self.conv.pk])
        self.entrar(self.asesora)

    def test_asesora_responde_por_messenger(self):
        with mock.patch("crm.whatsapp_api.enviar") as wa, mock.patch("crm.whatsapp_qr.enviar") as qr:
            self.client.post(self.url, {"texto": "Hola *Rosa*", "via": "wa"})
        wa.assert_not_called()
        qr.assert_not_called()
        self.assertEqual(len(self.envios), 1)
        self.assertEqual(self.envios[0]["recipient"], {"id": "555"})
        self.assertEqual(self.envios[0]["message"], {"text": "Hola Rosa"})
        m = Mensaje.objects.get(entrante=False)
        self.assertEqual((m.externo_id, m.estado_envio), ("propio-1", "enviado por Messenger"))

    def test_eco_propio_no_se_duplica(self):
        self.client.post(self.url, {"texto": "Hola Rosa"})
        self.recibir(evento(texto="Hola Rosa", mid="propio-1", eco=True))
        self.assertEqual(Mensaje.objects.filter(entrante=False).count(), 1)

    def test_eco_propio_que_llega_antes_de_guardar_el_id(self):
        self.encender()
        Conversacion.objects.update(bot_activo=True)
        Mensaje.objects.create(conversacion=self.conv, entrante=False, texto="Hola *Rosa*", bot=True, estado_envio="enviando")
        self.recibir(evento(texto="Hola Rosa", mid="aun-sin-guardar", eco=True))
        self.assertEqual(Mensaje.objects.filter(entrante=False).count(), 1)
        self.conv.refresh_from_db()
        self.assertTrue(self.conv.bot_activo)

    def test_eco_de_otra_aplicacion_se_registra_y_pausa_el_bot(self):
        self.encender()
        Conversacion.objects.update(bot_activo=True)
        for _ in range(2):
            self.recibir(evento(texto="Le atiende Whapify", mid="otro", eco=True))
        m = Mensaje.objects.get(entrante=False)
        self.assertEqual(m.estado_envio, "enviado desde otra aplicación")
        self.conv.refresh_from_db()
        self.assertFalse(self.conv.bot_activo)
        self.assertContains(self.client.get(self.url), "Otra aplicación")

    def test_texto_largo_se_parte(self):
        self.client.post(self.url, {"texto": "palabra " * 400})
        self.assertGreater(len(self.envios), 1)
        self.assertTrue(all(len(e["message"]["text"]) <= 2000 for e in self.envios))
        largo = meta_api.partes("instagram", "ñandú " * 400)
        self.assertTrue(all(len(t.encode()) <= 1000 for t in largo))
        self.assertEqual("".join(largo).replace(" ", ""), "ñandú" * 400)

    def test_eco_de_cada_parte_de_un_texto_largo(self):
        self.client.post(self.url, {"texto": "palabra " * 400})
        for i, e in enumerate(list(self.envios)):
            self.recibir(evento(texto=e["message"]["text"], mid=f"parte-{i}", eco=True))
        self.assertEqual(Mensaje.objects.filter(entrante=False).count(), 1)

    def test_error_de_envio_queda_en_el_chat(self):
        meta_api._graph.side_effect = meta_api.ErrorMeta(190, 0, "token")
        r = self.client.post(self.url, {"texto": "Hola"}, follow=True)
        self.assertTrue(Mensaje.objects.get(entrante=False).estado_envio.startswith("error"))
        self.assertContains(r, "no se envió")

    def test_plazo_vencido_bloquea(self):
        Mensaje.objects.update(fecha=timezone.now() - timedelta(hours=25))
        r = self.client.get(self.url)
        self.assertContains(r, "Venció el plazo")
        self.assertNotContains(r, 'name="texto"')
        self.client.post(self.url, {"texto": "Hola"})
        self.assertEqual(self.envios, [])


class BotCanalTests(BaseMeta):
    def test_apagado_no_responde_y_avisa(self):
        self.recibir(evento())
        self.recibir(evento(mid="m2", texto="¿siguen ahí?"))
        conv = Conversacion.objects.get()
        self.assertFalse(conv.bot_activo)
        self.assertEqual(self.envios, [])
        self.assertTrue(Notificacion.objects.filter(destinatario=self.asesora, texto__contains="siguen ahí").exists())
        self.entrar(self.admin)
        self.client.post(reverse("crm:bandeja_accion", args=[conv.pk]), {"accion": "bot"})
        self.client.post(reverse("crm:bandeja_bot", args=[conv.pk]))
        conv.refresh_from_db()
        self.assertFalse(conv.bot_activo)

    def test_encendido_responde_una_vez(self):
        self.encender()
        Flujo.objects.update(activo=False)
        self.recibir(evento(texto="mi impresora no imprime"))
        self.recibir(evento(texto="mi impresora no imprime"))
        self.assertEqual(len(self.envios), 1)
        self.assertIn("Impresoras", self.envios[0]["message"]["text"])
        m = Mensaje.objects.get(bot=True)
        self.assertEqual((m.estado_envio, m.externo_id), ("enviado por Messenger", "propio-1"))

    def test_pedir_asesor_habla_del_mismo_chat(self):
        self.encender()
        Flujo.objects.update(activo=False)
        self.recibir(evento(texto="asesor"))
        self.assertIn("por aquí", self.envios[0]["message"]["text"])
        self.assertNotIn("WhatsApp", self.envios[0]["message"]["text"])

    def test_apagar_el_canal_pasa_sus_chats_a_humano(self):
        self.encender()
        self.recibir(evento())
        wa, _, _ = services.registrar_entrante(Canal.WHATSAPP, "Leo", "hola", telefono="0993333333")
        self.assertTrue(Conversacion.objects.get(canal="messenger").bot_activo)
        self.entrar(self.admin)
        cfg = Configuracion.actual()
        r = self.client.post(reverse("crm:whatsapp"), {
            "numero_whatsapp": "", "mensaje_boton": cfg.mensaje_boton, "horario": cfg.horario, "bot_activo": "on",
            "bienvenida": cfg.bienvenida, "no_entendi": cfg.no_entendi, "bot_instagram": "on"})
        self.assertEqual(r.status_code, 302)
        self.assertFalse(Conversacion.objects.get(canal="messenger").bot_activo)
        wa.refresh_from_db()
        self.assertTrue(wa.bot_activo)

    def test_flujo_en_espera_sigue_por_messenger(self):
        self.encender()
        self.recibir(evento())
        self.envios.clear()
        conv = Conversacion.objects.get()
        datos = {"nodos": {"n1": {"tipo": "disparador", "config": {"evento": "mensaje"}},
                           "n2": {"tipo": "espera", "config": {}},
                           "n3": {"tipo": "mensaje", "config": {"modo": "texto", "texto": "¿Sigues interesada?"}}},
                 "conexiones": [{"de": "n1", "salida": "sig", "a": "n2"}, {"de": "n2", "salida": "sig", "a": "n3"}]}
        flujo = Flujo.objects.create(nombre="Espera", activo=True, datos=datos)

        def pausar():
            EstadoFlujo.objects.update_or_create(conversacion=conv, defaults={
                "flujo": flujo, "nodo": "n2", "esperando": "espera", "reanudar_en": timezone.now()})

        pausar()
        with mock.patch("crm.whatsapp_api.enviar") as wa, mock.patch("crm.whatsapp_qr.enviar") as qr:
            flujos.procesar_pendientes()
            self.assertEqual([e["message"]["text"] for e in self.envios], ["¿Sigues interesada?"])
            pausar()
            self.encender(bot_messenger=False)
            flujos.procesar_pendientes()
        self.assertEqual(len(self.envios), 1)
        self.assertEqual(EstadoFlujo.objects.get(conversacion=conv).esperando, "")
        wa.assert_not_called()
        qr.assert_not_called()


class BandejaMulticanalTests(BaseMeta):
    def setUp(self):
        super().setUp()
        self.recibir(evento())
        self.recibir(evento("instagram", "888", mid="m2"), canal="instagram")
        services.registrar_entrante(Canal.WHATSAPP, "Leo WhatsApp", "hola", telefono="0993333333")
        Conversacion.objects.filter(canal="instagram").update(asignado=self.asesora2)
        Oportunidad.objects.filter(canal="instagram").update(responsable=self.asesora2)
        self.url = reverse("crm:bandeja")

    def nombres(self, **filtros):
        return {c.contacto.nombre for c in self.client.get(self.url, filtros).context["convs"]}

    def test_los_tres_canales_y_filtros(self):
        self.entrar(self.admin)
        self.assertEqual(self.nombres(), {"Rosa Paz", "Ana Pérez", "Leo WhatsApp"})
        self.assertEqual(self.nombres(canal="instagram"), {"Ana Pérez"})
        self.assertEqual(self.nombres(canal="inventado"), {"Rosa Paz", "Ana Pérez", "Leo WhatsApp"})
        self.assertEqual(self.nombres(asesora=self.asesora2.pk), {"Ana Pérez"})
        r = self.client.get(self.url, {"canal": "instagram", "asesora": self.asesora2.pk})
        self.assertContains(r, f"f=no_leido&amp;canal=instagram&amp;asesora={self.asesora2.pk}")
        self.assertEqual(r.context["filtros"][0]["n"], 1)

    def test_la_asesora_no_ve_chats_ajenos(self):
        self.entrar(self.asesora)
        self.assertNotIn("Ana Pérez", self.nombres())
        self.assertNotIn("Ana Pérez", self.nombres(canal="instagram"))
        self.assertNotIn("Ana Pérez", self.nombres(asesora=self.asesora2.pk))
        self.assertNotContains(self.client.get(self.url), 'name="asesora"')
        ajeno = Conversacion.objects.get(canal="instagram")
        self.assertEqual(self.client.post(reverse("crm:bandeja_accion", args=[ajeno.pk]), {"accion": "bot"}).status_code, 404)

    def test_cliente_sin_telefono_abre_en_todas_partes(self):
        self.entrar(self.admin)
        op = Oportunidad.objects.get(canal="instagram")
        for url in (reverse("crm:oportunidad", args=[op.pk]), reverse("crm:cliente_editar", args=[op.pk]),
                    reverse("crm:clientes") + "?canal=instagram", reverse("crm:dashboard"), reverse("crm:bitacora"),
                    reverse("crm:bandeja_conv", args=[Conversacion.objects.get(canal="instagram").pk])):
            self.assertEqual(self.client.get(url).status_code, 200, url)
        self.assertNotContains(self.client.get(reverse("crm:clientes") + "?canal=instagram"), "wa-rapido")

    def test_eliminar_nombra_el_canal(self):
        self.entrar(self.admin)
        conv = Conversacion.objects.get(canal="instagram")
        self.client.post(reverse("crm:bandeja_accion", args=[conv.pk]), {"accion": "eliminar"})
        self.assertTrue(Actividad.objects.filter(detalle__startswith="Chat de Instagram eliminado").exists())


class IntegracionesMetaTests(BaseMeta):
    def test_conectado_sin_mostrar_claves(self):
        self.entrar(self.admin)
        r = self.client.get(reverse("crm:integraciones"))
        self.assertContains(r, "Messenger")
        self.assertContains(r, reverse("crm:api_meta_webhook"))
        self.assertNotContains(r, "secreto-app")
        self.assertNotContains(r, "token-pagina")

    @override_settings(META_PAGE_TOKEN="", META_IG_ID="")
    def test_pendiente_dice_que_falta(self):
        self.entrar(self.admin)
        r = self.client.get(reverse("crm:integraciones"))
        self.assertContains(r, "META_PAGE_TOKEN")
        self.assertContains(r, "META_IG_ID")
        self.assertEqual(self.client.get(reverse("crm:bandeja")).status_code, 200)
