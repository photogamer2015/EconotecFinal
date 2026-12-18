"""Repuestos para equipo registrados por caja y conectados con el técnico y el admin.

- La asesora de caja registra en Seguimiento de pago un egreso «Repuestos para
  equipo» (sede + número). Es un egreso normal: resta del saldo y avisa al admin.
- Al finalizar ese equipo el técnico ve esa lista con nombre y valor; con «Sí»
  no la vuelve a escribir y puede añadir otro repuesto que no esté en ella. Si
  caja no registró nada, escribe nombre y valor como antes. Con «No» se guarda,
  pero lo de caja sigue contando para el equipo.
- La asesora ve lo que declaró el técnico (al buscar el equipo y en la hoja).
- El admin ve las dos vías en «Egresos de producto con equipo».
"""
from datetime import date
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import TestCase
from django.urls import reverse

from .models import CategoriaEgreso, Cliente, Egreso, IngresoEquipo, SalidaEquipo
from .repuestos_equipo import repuestos_caja, repuestos_semana
from .seguimiento_pago import fin_semana, inicio_semana, saldo_semana
from .views_repuestos import _pdf_caja, _pdf_tecnico, repuestos_mes


class RepuestosCajaTests(TestCase):
    def setUp(self):
        User = get_user_model()
        asesores = Group.objects.get_or_create(name='Asesores')[0]
        tecnicos = Group.objects.get_or_create(name='Tecnicos')[0]
        caja = Group.objects.get_or_create(name='Asesora - Asistente de caja')[0]
        self.tecnico = User.objects.create_user(username='victor', first_name='Victor', password='x')
        self.tecnico.groups.add(tecnicos)
        self.asesora = User.objects.create_user(username='ana', first_name='Ana', last_name='Caja', password='x')
        self.asesora.groups.add(asesores, caja)
        self.admin = User.objects.create_superuser(username='jefe', password='x', email='jefe@example.com')
        self.repuestos, _ = CategoriaEgreso.objects.get_or_create(nombre='Repuestos')
        self.otros, _ = CategoriaEgreso.objects.get_or_create(nombre='Otros')
        self.cliente = Cliente.objects.create(cedula='0912345678', nombres='Randy Rodriguez', whatsapp='0991234567')
        self.hoy = date.today()
        self.ingreso = IngresoEquipo.objects.create(
            sede='guayaquil', fecha_ingreso=self.hoy, cliente=self.cliente,
            tipo_equipo='impresora', marca='Epson', modelo_serie='L3150', problema_reportado='No imprime',
            valor_acordado=Decimal('85.00'), abono_anticipo=Decimal('85.00'), anticipo_metodo='efectivo',
            tecnico_encargado=self.tecnico, registrado_por=self.asesora,
            estado='en_reparacion', subestado_reparacion='en_reparacion',
        )

    # ── Ayudas ───────────────────────────────────────────────────────
    def egreso_caja(self, concepto='Cabezal Epson', monto='55.00', ingreso=None):
        return Egreso.objects.create(
            fecha=self.hoy, categoria=self.repuestos, concepto=concepto, monto=Decimal(monto),
            metodo='efectivo', sede='guayaquil', asesora=self.asesora, registrado_por=self.asesora,
            ingreso_repuesto=ingreso or self.ingreso,
        )

    def datos_finalizar(self, **extra):
        datos = {
            'fecha_salida': self.hoy.isoformat(),
            'estado_reparacion': 'pendiente_retiro',
            'tecnico_reparo': str(self.tecnico.pk),
            'reporte_tecnico': 'Cambio de cabezal.',
            'observaciones': '',
            'valor_final_cobrado': '0.00',
            'valor_acordado_revision': '',
            'aplica_valor_acordado_adicional': 'no',
            'valor_acordado_adicional': '0.00',
            'motivo_valor_acordado_adicional': '',
            'metodo_pago_final': 'efectivo',
            'numero_recibo': '',
            'banco': '', 'banco_otro': '', 'tarjeta_app': '', 'comprobante_url': '',
            'monto_1': '', 'metodo_1': '', 'banco_1': '',
            'monto_2': '', 'metodo_2': '', 'banco_2': '',
            'factura_realizada': 'no',
            'factura_nombres': '', 'factura_cedula': '', 'factura_correo': '',
            'aplica_retencion': 'no', 'valor_con_retencion': '',
            'asesora_notificacion': str(self.asesora.pk),
            'mensaje_notificacion': '',
        }
        datos.update(extra)
        return datos

    def finalizar(self, **extra):
        self.client.force_login(self.tecnico)
        return self.client.post(
            reverse('econotec:salida_registrar', kwargs={'ingreso_pk': self.ingreso.pk}),
            self.datos_finalizar(**extra),
        )

    def url_finalizar(self):
        return reverse('econotec:salida_registrar', kwargs={'ingreso_pk': self.ingreso.pk})

    # ── Asesora de caja registra el repuesto para el equipo ─────────
    def test_asesora_de_caja_registra_repuesto_para_equipo(self):
        self.client.force_login(self.asesora)
        respuesta = self.client.post(
            f"{reverse('econotec:seguimiento_pago')}?semana={self.hoy.isoformat()}",
            {
                'fecha': self.hoy.isoformat(), 'concepto': 'Cabezal Epson', 'asesora': self.asesora.pk,
                'categoria': self.repuestos.pk, 'monto': '55.00', 'metodo': 'efectivo', 'sede': 'guayaquil',
                'repuesto_alcance': 'equipo', 'repuesto_sede': 'guayaquil',
                'repuesto_numero': self.ingreso.numero_equipo,
            },
        )
        self.assertEqual(respuesta.status_code, 302, getattr(respuesta, 'context', None)
                         and respuesta.context['form_egreso'].errors)
        egreso = Egreso.objects.get()
        self.assertEqual((egreso.ingreso_repuesto, egreso.monto), (self.ingreso, Decimal('55.00')))

    # ── El técnico ve la lista de caja ──────────────────────────────
    def test_tecnico_ve_la_lista_de_caja(self):
        self.egreso_caja('Cabezal Epson', '55.00')
        self.egreso_caja('Almohadillas', '10.00')
        self.client.force_login(self.tecnico)
        respuesta = self.client.get(self.url_finalizar())
        self.assertContains(respuesta, 'Repuestos que caja ya registró para')
        self.assertContains(respuesta, 'Cabezal Epson')
        self.assertContains(respuesta, 'Almohadillas')
        self.assertContains(respuesta, '$65,00')
        self.assertContains(respuesta, '¿Usaste otro repuesto que no está en esta lista?')
        # Sin lista de caja, el formulario es el de siempre.
        otro = IngresoEquipo.objects.create(
            sede='guayaquil', fecha_ingreso=self.hoy, cliente=self.cliente, tipo_equipo='laptop',
            marca='HP', modelo_serie='X', problema_reportado='-', valor_acordado=Decimal('10.00'),
            registrado_por=self.asesora, estado='en_reparacion', subestado_reparacion='en_reparacion',
        )
        respuesta = self.client.get(reverse('econotec:salida_registrar', kwargs={'ingreso_pk': otro.pk}))
        self.assertNotContains(respuesta, 'Repuestos que caja ya registró')
        self.assertContains(respuesta, 'Caja no registró repuestos para este equipo')

    def test_si_con_lista_de_caja_no_pide_escribir_nada(self):
        self.egreso_caja()
        respuesta = self.finalizar(uso_repuestos='si', detalle_repuestos='', costo_repuestos='')
        self.assertEqual(respuesta.status_code, 302)
        salida = SalidaEquipo.objects.get(ingreso=self.ingreso)
        self.assertEqual((salida.uso_repuestos, salida.detalle_repuestos, salida.costo_repuestos),
                         ('si', '', Decimal('0.00')))
        # No se crea ningún egreso nuevo: el de caja ya está.
        self.assertEqual(Egreso.objects.count(), 1)

    def test_si_con_lista_de_caja_y_otro_repuesto(self):
        self.egreso_caja()
        respuesta = self.finalizar(uso_repuestos='si', detalle_repuestos='Rodillo', costo_repuestos='')
        self.assertContains(respuesta, 'Indica cuánto gastaste en ese otro repuesto')
        respuesta = self.finalizar(uso_repuestos='si', detalle_repuestos='', costo_repuestos='12')
        self.assertContains(respuesta, 'Escribe el nombre del otro repuesto que usaste')
        self.assertFalse(SalidaEquipo.objects.filter(ingreso=self.ingreso).exists())

        respuesta = self.finalizar(uso_repuestos='si', detalle_repuestos=' Rodillo ', costo_repuestos='12.00',
                                   forma_pago_repuestos='transferencia', banco_repuestos='pichincha')

        self.assertEqual(respuesta.status_code, 302)
        salida = SalidaEquipo.objects.get(ingreso=self.ingreso)
        self.assertEqual((salida.detalle_repuestos, salida.costo_repuestos), ('Rodillo', Decimal('12.00')))

    def test_sin_lista_de_caja_sigue_pidiendo_nombre_y_valor(self):
        respuesta = self.finalizar(uso_repuestos='si', detalle_repuestos='', costo_repuestos='')
        self.assertContains(respuesta, 'Escribe el nombre del repuesto que usaste.')
        self.assertContains(respuesta, 'Indica el valor total que gastaste en repuestos')

    def test_no_con_lista_de_caja_se_guarda_con_aviso(self):
        self.egreso_caja()
        self.client.force_login(self.tecnico)
        self.assertContains(self.client.get(self.url_finalizar()), 'Ese gasto seguirá contando para este equipo')

        respuesta = self.finalizar(uso_repuestos='no')

        self.assertEqual(respuesta.status_code, 302)
        salida = SalidaEquipo.objects.get(ingreso=self.ingreso)
        self.assertEqual(salida.uso_repuestos, 'no')
        # Lo de caja sigue contando para el equipo en el admin.
        self.assertEqual(repuestos_mes(self.hoy.year, self.hoy.month)['total'], Decimal('55.00'))

    # ── La asesora ve lo del técnico ────────────────────────────────
    def test_buscar_equipo_trae_lo_de_caja_y_lo_del_tecnico(self):
        egreso = self.egreso_caja()
        self.finalizar(uso_repuestos='si', detalle_repuestos='Rodillo', costo_repuestos='12',
                       forma_pago_repuestos='efectivo')
        self.client.force_login(self.asesora)
        url = reverse('econotec:seguimiento_pago_equipo')

        datos = self.client.get(url, {'sede': 'guayaquil', 'numero': self.ingreso.numero_equipo}).json()

        self.assertTrue(datos['finalizado'])
        self.assertEqual(datos['caja'], [{
            'concepto': 'Cabezal Epson', 'monto_texto': '$55,00',
            'fecha': f'{self.hoy:%d/%m/%Y}', 'asesora': 'Ana Caja',
        }])
        self.assertEqual(datos['tecnico']['detalle'], 'Rodillo')
        self.assertEqual(datos['tecnico']['costo_texto'], '$12,00')
        self.assertEqual(datos['tecnico']['tecnico'], 'Victor')
        self.assertEqual(datos['tecnico']['forma_pago'], 'Efectivo')
        # Al editar ese egreso no se lista a sí mismo.
        datos = self.client.get(url, {
            'sede': 'guayaquil', 'numero': self.ingreso.numero_equipo, 'excluir': egreso.pk,
        }).json()
        self.assertEqual(datos['caja'], [])

    def test_hoja_de_seguimiento_lista_repuestos_de_caja_y_del_tecnico(self):
        self.egreso_caja()
        self.finalizar(uso_repuestos='si', detalle_repuestos='Rodillo', costo_repuestos='12',
                       forma_pago_repuestos='efectivo')
        lunes = inicio_semana(self.hoy)

        datos = repuestos_semana(lunes, fin_semana(lunes))

        self.assertEqual([(f['origen'], f['repuesto'], f['valor']) for f in datos['filas']], [
            ('caja', 'Cabezal Epson', Decimal('55.00')), ('tecnico', 'Rodillo', Decimal('12.00')),
        ])
        self.assertEqual((datos['total_caja'], datos['total_tecnico'], datos['total']),
                         (Decimal('55.00'), Decimal('12.00'), Decimal('67.00')))
        # Mismo equipo con las dos vías: se marca para revisar que no esté duplicado.
        self.assertTrue(datos['revisar'])

        self.client.force_login(self.asesora)
        respuesta = self.client.get(reverse('econotec:seguimiento_pago'), {'semana': self.hoy.isoformat()})
        self.assertContains(respuesta, 'Repuestos para equipos de la semana')
        self.assertContains(respuesta, 'Rodillo')
        self.assertContains(respuesta, 'Pagó en Efectivo · Al finalizar · ya está en los egresos')
        self.assertContains(respuesta, 'revisa que no sea el mismo repuesto')

    # ── El repuesto del técnico pasa solo a caja ────────────────────
    def test_repuesto_del_tecnico_genera_su_egreso_en_caja(self):
        self.finalizar(uso_repuestos='si', detalle_repuestos='Rodillo', costo_repuestos='12',
                       forma_pago_repuestos='transferencia', banco_repuestos='pichincha')
        salida = SalidaEquipo.objects.get(ingreso=self.ingreso)

        egreso = Egreso.objects.get(salida_repuesto=salida)
        self.assertEqual(
            (egreso.fecha, egreso.sede, egreso.categoria, egreso.concepto, egreso.monto, egreso.metodo,
             egreso.ingreso_repuesto, egreso.registrado_por),
            (self.hoy, 'guayaquil', self.repuestos, 'Rodillo', Decimal('12.00'), 'transferencia',
             self.ingreso, self.tecnico),
        )
        self.assertTrue(egreso.es_automatico)
        # Resta del saldo de la semana…
        caja = saldo_semana(self.hoy)
        self.assertEqual(caja['egresos'], [egreso])
        self.assertEqual(caja['total_egresos'], Decimal('12.00'))
        # …pero no cuenta como repuesto de caja (no se suma dos veces).
        self.assertEqual(repuestos_caja(self.ingreso), [])
        lunes = inicio_semana(self.hoy)
        datos = repuestos_semana(lunes, fin_semana(lunes))
        self.assertEqual((datos['total_caja'], datos['total_tecnico'], datos['revisar']),
                         (Decimal('0.00'), Decimal('12.00'), False))

        self.client.force_login(self.asesora)
        respuesta = self.client.get(reverse('econotec:seguimiento_pago'), {'semana': self.hoy.isoformat()})
        self.assertContains(respuesta, 'Del técnico')
        self.assertContains(respuesta, 'Transferencia · Banco Pichincha')
        self.assertNotContains(respuesta, f'editar={egreso.pk}#egresos')

    def test_repuesto_pagado_con_payphone_pasa_a_caja_como_tarjeta(self):
        respuesta = self.finalizar(uso_repuestos='si', detalle_repuestos='Rodillo', costo_repuestos='12',
                                   forma_pago_repuestos='payphone')
        self.assertEqual(respuesta.status_code, 302)
        salida = SalidaEquipo.objects.get(ingreso=self.ingreso)
        self.assertEqual(salida.get_forma_pago_repuestos_display(), 'Payphone')

        egreso = Egreso.objects.get(salida_repuesto=salida)
        self.assertEqual((egreso.metodo, egreso.tarjeta_app, egreso.forma_pago_texto),
                         ('tarjeta', 'payphone', 'Tarjeta · Payphone'))
        # No toca el efectivo de la caja.
        self.assertEqual(saldo_semana(self.hoy)['total_egresos'], Decimal('12.00'))

        self.client.force_login(self.admin)
        respuesta = self.client.get(reverse('econotec:admin_repuestos_equipos'), {'periodo': 'mes'})
        self.assertEqual(respuesta.context['totales']['tecnico_payphone'], Decimal('12.00'))
        self.assertEqual(respuesta.context['cuadre']['advertencias'], 0)
        self.assertContains(respuesta, '💳 Payphone')

        # Si luego cambia a efectivo, el egreso deja de ser de tarjeta.
        salida.forma_pago_repuestos = 'efectivo'
        salida.save()
        egreso.refresh_from_db()
        self.assertEqual((egreso.metodo, egreso.tarjeta_app), ('efectivo', ''))

    def test_formulario_ofrece_payphone(self):
        self.client.force_login(self.tecnico)
        respuesta = self.client.get(self.url_finalizar())
        self.assertContains(respuesta, 'value="payphone"')

    def test_egreso_del_tecnico_sigue_a_la_finalizacion(self):
        self.finalizar(uso_repuestos='si', detalle_repuestos='Rodillo', costo_repuestos='12',
                       forma_pago_repuestos='efectivo')
        salida = SalidaEquipo.objects.get(ingreso=self.ingreso)

        salida.costo_repuestos = Decimal('15.00')
        salida.detalle_repuestos = 'Rodillo y engranaje'
        salida.save()
        egreso = Egreso.objects.get(salida_repuesto=salida)
        self.assertEqual((egreso.concepto, egreso.monto), ('Rodillo y engranaje', Decimal('15.00')))
        self.assertEqual(Egreso.objects.count(), 1)

        salida.uso_repuestos = 'no'
        salida.costo_repuestos = Decimal('0.00')
        salida.save()
        self.assertFalse(Egreso.objects.exists())

    def test_caja_no_edita_ni_borra_el_egreso_del_tecnico(self):
        self.finalizar(uso_repuestos='si', detalle_repuestos='Rodillo', costo_repuestos='12',
                       forma_pago_repuestos='efectivo')
        egreso = Egreso.objects.get()
        self.client.force_login(self.asesora)

        respuesta = self.client.get(reverse('econotec:seguimiento_pago'),
                                    {'semana': self.hoy.isoformat(), 'editar': egreso.pk}, follow=True)
        self.assertContains(respuesta, 'se cambia o se quita desde la finalización del equipo')
        respuesta = self.client.post(
            reverse('econotec:seguimiento_pago_egreso_eliminar', kwargs={'pk': egreso.pk}), follow=True,
        )
        self.assertContains(respuesta, 'se cambia o se quita desde la finalización del equipo')
        self.assertTrue(Egreso.objects.filter(pk=egreso.pk).exists())

    def test_migracion_pasa_a_caja_los_repuestos_ya_declarados(self):
        import importlib

        from django.apps import apps

        migracion = importlib.import_module('econotec.migrations.0105_egresos_repuestos_tecnico_anteriores')
        self.finalizar(uso_repuestos='si', detalle_repuestos='Rodillo', costo_repuestos='12',
                       forma_pago_repuestos='efectivo')
        salida = SalidaEquipo.objects.get(ingreso=self.ingreso)
        Egreso.objects.all().delete()  # como antes del cambio

        migracion.crear(apps, None)
        migracion.crear(apps, None)  # no duplica

        egreso = Egreso.objects.get()
        self.assertEqual((egreso.salida_repuesto_id, egreso.monto, egreso.fecha, egreso.sede),
                         (salida.pk, Decimal('12.00'), self.hoy, 'guayaquil'))

    # ── El admin ve las dos vías ────────────────────────────────────
    def test_admin_suma_caja_y_tecnico(self):
        self.egreso_caja('Cabezal Epson', '55.00')
        self.finalizar(uso_repuestos='si', detalle_repuestos='Rodillo', costo_repuestos='12',
                       forma_pago_repuestos='efectivo')
        # Un egreso de otra categoría o de otro equipo no cuenta para este.
        Egreso.objects.create(fecha=self.hoy, categoria=self.otros, concepto='Luz', monto=Decimal('9.00'),
                              ingreso_repuesto=self.ingreso)
        self.client.force_login(self.admin)

        respuesta = self.client.get(reverse('econotec:admin_repuestos_equipos'), {'periodo': 'mes'})

        fila, = respuesta.context['filas']
        self.assertEqual((fila['repuestos_caja'], fila['repuestos_tecnico'], fila['repuestos']),
                         (Decimal('55.00'), Decimal('12.00'), Decimal('67.00')))
        self.assertEqual(fila['resultado'], Decimal('18.00'))
        # PDF: caja (asesora) y técnico en columnas separadas.
        self.assertEqual(
            _pdf_caja(fila['caja']),
            f'Cabezal Epson <b>$55,00</b><br/><font size="7" color="#6b7280">{self.hoy:%d/%m} · Ana Caja · Efectivo</font>',
        )
        self.assertEqual(_pdf_tecnico(fila), 'Rodillo <b>$12,00</b><br/><font size="7" color="#6b7280">Efectivo</font>')
        self.assertContains(respuesta, '💵 Efectivo')
        self.assertContains(respuesta, 'Caja $55,00 · Técnico $12,00')
        self.assertEqual(repuestos_mes(self.hoy.year, self.hoy.month),
                         {'total': Decimal('67.00'), 'cantidad': 1})
        pdf = self.client.get(reverse('econotec:admin_repuestos_equipos_pdf'), {'salida': fila['salida'].pk})
        self.assertEqual(pdf['Content-Type'], 'application/pdf')

    def test_equipo_sin_finalizar_no_sale_en_el_admin_hasta_finalizarlo(self):
        self.egreso_caja()
        self.assertEqual(repuestos_mes(self.hoy.year, self.hoy.month)['cantidad'], 0)
        self.finalizar(uso_repuestos='si')
        self.assertEqual(repuestos_mes(self.hoy.year, self.hoy.month),
                         {'total': Decimal('55.00'), 'cantidad': 1})

    # ── Admin: caja y técnico por separado, y que cuadre con caja ─────
    def ver_admin(self):
        self.client.force_login(self.admin)
        return self.client.get(reverse('econotec:admin_repuestos_equipos'), {'periodo': 'mes'})

    def otro_ingreso(self):
        return IngresoEquipo.objects.create(
            sede='guayaquil', fecha_ingreso=self.hoy, cliente=self.cliente,
            tipo_equipo='laptop', marca='HP', modelo_serie='240', problema_reportado='No enciende',
            valor_acordado=Decimal('40.00'), tecnico_encargado=self.tecnico, registrado_por=self.asesora,
            estado='en_reparacion', subestado_reparacion='en_reparacion',
        )

    def test_admin_todo_cuadra(self):
        self.finalizar(uso_repuestos='si', detalle_repuestos='Rodillo', costo_repuestos='12',
                       forma_pago_repuestos='efectivo')
        respuesta = self.ver_admin()
        cuadre = respuesta.context['cuadre']
        self.assertEqual((cuadre['egresos_total'], cuadre['reporte_total'], cuadre['diferencia']),
                         (Decimal('12.00'), Decimal('12.00'), Decimal('0.00')))
        self.assertEqual((cuadre['diferencias'], cuadre['advertencias']), ([], 0))
        self.assertContains(respuesta, 'Todo cuadra')
        self.assertContains(respuesta, 'Declarado por los técnicos')
        self.assertContains(respuesta, '✅ Sí')

    def test_admin_separa_caja_y_tecnico_por_persona(self):
        self.egreso_caja('Cabezal Epson', '55.00')
        self.finalizar(uso_repuestos='si', detalle_repuestos='Rodillo', costo_repuestos='12',
                       forma_pago_repuestos='transferencia', banco_repuestos='pichincha')
        respuesta = self.ver_admin()
        asesora, = respuesta.context['por_asesora']
        self.assertEqual((asesora['nombre'], asesora['total'], len(asesora['items'])),
                         ('Ana Caja', Decimal('55.00'), 1))
        tecnico, = respuesta.context['por_tecnico']
        self.assertEqual((tecnico['nombre'], tecnico['total']), ('Victor', Decimal('12.00')))
        totales = respuesta.context['totales']
        self.assertEqual((totales['tecnico_transferencia'], totales['tecnico_efectivo']),
                         (Decimal('12.00'), Decimal('0.00')))
        # Caja y técnico en el mismo equipo: cuadra en dinero, pero se avisa por un posible duplicado.
        fila, = respuesta.context['filas']
        self.assertIn('revisa que no sea el mismo repuesto', fila['avisos'][0])
        self.assertEqual(respuesta.context['cuadre']['diferencia'], Decimal('0.00'))
        self.assertContains(respuesta, 'No todo cuadra')

    def test_admin_avisa_egreso_de_equipo_sin_finalizar(self):
        self.finalizar(uso_repuestos='si', detalle_repuestos='Rodillo', costo_repuestos='12',
                       forma_pago_repuestos='efectivo')
        pendiente = self.otro_ingreso()
        self.egreso_caja('Disco SSD', '30.00', ingreso=pendiente)

        cuadre = self.ver_admin().context['cuadre']

        self.assertEqual(cuadre['diferencia'], Decimal('30.00'))
        diferencia, = cuadre['diferencias']
        self.assertEqual((diferencia['ingreso'], diferencia['efecto']), (pendiente, Decimal('30.00')))
        self.assertIn('todavía no se finaliza', diferencia['motivo'])
        self.assertEqual(sum(d['efecto'] for d in cuadre['diferencias']), cuadre['diferencia'])

    def test_admin_avisa_repuesto_del_tecnico_sin_egreso(self):
        self.finalizar(uso_repuestos='si', detalle_repuestos='Rodillo', costo_repuestos='12',
                       forma_pago_repuestos='efectivo')
        Egreso.objects.filter(salida_repuesto__isnull=False).delete()  # alguien lo borró a mano

        respuesta = self.ver_admin()

        fila, = respuesta.context['filas']
        self.assertEqual(fila['avisos'], ['El repuesto del técnico no tiene su egreso en caja.'])
        cuadre = respuesta.context['cuadre']
        self.assertEqual(cuadre['diferencia'], Decimal('-12.00'))
        self.assertEqual(sum(d['efecto'] for d in cuadre['diferencias']), cuadre['diferencia'])
        self.assertContains(respuesta, '⚠️ No')

    # ── Solo el admin corrige monto y forma de pago del repuesto del técnico ──
    def editar_tecnico(self, usuario, egreso, **datos):
        self.client.force_login(usuario)
        return self.client.post(
            reverse('econotec:seguimiento_pago_egreso_tecnico', kwargs={'pk': egreso.pk}),
            datos, follow=True,
        )

    def test_admin_edita_monto_y_forma_de_pago_del_repuesto_del_tecnico(self):
        self.finalizar(uso_repuestos='si', detalle_repuestos='Rodillo', costo_repuestos='12',
                       forma_pago_repuestos='efectivo')
        egreso = Egreso.objects.get()
        antes = saldo_semana(self.hoy)

        respuesta = self.editar_tecnico(
            self.admin, egreso, costo_repuestos='20.50',
            forma_pago_repuestos='transferencia', banco_repuestos='pichincha',
        )

        self.assertContains(respuesta, 'Repuesto del técnico actualizado')
        # Se guarda en la finalización…
        salida = SalidaEquipo.objects.get(ingreso=self.ingreso)
        self.assertEqual(
            (salida.costo_repuestos, salida.forma_pago_repuestos, salida.banco_repuestos,
             salida.detalle_repuestos, salida.uso_repuestos),
            (Decimal('20.50'), 'transferencia', 'pichincha', 'Rodillo', 'si'),
        )
        # …y el mismo egreso se actualiza solo; lo demás no cambia.
        egreso_nuevo = Egreso.objects.get()
        self.assertEqual(egreso_nuevo.pk, egreso.pk)
        self.assertEqual(
            (egreso_nuevo.monto, egreso_nuevo.forma_pago_texto, egreso_nuevo.concepto, egreso_nuevo.fecha,
             egreso_nuevo.sede, egreso_nuevo.registrado_por, egreso_nuevo.ingreso_repuesto),
            (Decimal('20.50'), 'Transferencia · Banco Pichincha', 'Rodillo', egreso.fecha,
             egreso.sede, self.tecnico, self.ingreso),
        )
        # El saldo de la semana se recalcula: Recaudado − Egresos.
        despues = saldo_semana(self.hoy)
        self.assertEqual(despues['recaudado'], antes['recaudado'])
        self.assertEqual(despues['total_egresos'], antes['total_egresos'] + Decimal('8.50'))
        self.assertEqual(despues['disponible'], antes['disponible'] - Decimal('8.50'))
        # La sección de repuestos de la semana muestra lo mismo.
        lunes = inicio_semana(self.hoy)
        fila, = repuestos_semana(lunes, fin_semana(lunes))['filas']
        self.assertEqual((fila['valor'], fila['forma_pago']), (Decimal('20.50'), 'Transferencia · Banco Pichincha'))

    def test_admin_ve_editar_en_la_fila_del_tecnico_y_la_asesora_no(self):
        self.finalizar(uso_repuestos='si', detalle_repuestos='Rodillo', costo_repuestos='12',
                       forma_pago_repuestos='efectivo')
        egreso = Egreso.objects.get()
        url_editar = reverse('econotec:seguimiento_pago_egreso_tecnico', kwargs={'pk': egreso.pk})

        self.client.force_login(self.admin)
        respuesta = self.client.get(reverse('econotec:seguimiento_pago'), {'semana': self.hoy.isoformat()})
        self.assertContains(respuesta, url_editar)
        self.assertContains(respuesta, 'sp-tecnico-dialogo')

        self.client.force_login(self.asesora)
        respuesta = self.client.get(reverse('econotec:seguimiento_pago'), {'semana': self.hoy.isoformat()})
        self.assertContains(respuesta, 'Del técnico')
        self.assertNotContains(respuesta, url_editar)
        self.assertNotContains(respuesta, 'sp-tecnico-dialogo')

    def test_no_admin_no_puede_editar_el_repuesto_del_tecnico_aunque_envie_el_post(self):
        self.finalizar(uso_repuestos='si', detalle_repuestos='Rodillo', costo_repuestos='12',
                       forma_pago_repuestos='efectivo')
        egreso = Egreso.objects.get()

        for usuario in (self.asesora, self.tecnico):
            self.editar_tecnico(usuario, egreso, costo_repuestos='1.00', forma_pago_repuestos='payphone')

        salida = SalidaEquipo.objects.get(ingreso=self.ingreso)
        self.assertEqual((salida.costo_repuestos, salida.forma_pago_repuestos), (Decimal('12.00'), 'efectivo'))
        egreso.refresh_from_db()
        self.assertEqual((egreso.monto, egreso.metodo), (Decimal('12.00'), 'efectivo'))

    def test_admin_edicion_del_tecnico_valida_monto_y_banco(self):
        self.finalizar(uso_repuestos='si', detalle_repuestos='Rodillo', costo_repuestos='12',
                       forma_pago_repuestos='efectivo')
        egreso = Egreso.objects.get()

        respuesta = self.editar_tecnico(self.admin, egreso, costo_repuestos='0', forma_pago_repuestos='efectivo')
        self.assertContains(respuesta, 'El monto debe ser mayor a $0.')
        respuesta = self.editar_tecnico(self.admin, egreso, costo_repuestos='12', forma_pago_repuestos='transferencia')
        self.assertContains(respuesta, 'Elige de qué banco fue la transferencia del repuesto.')
        respuesta = self.editar_tecnico(self.admin, egreso, costo_repuestos='12',
                                        forma_pago_repuestos='transferencia', banco_repuestos='otro')
        self.assertContains(respuesta, 'Escribe el nombre del banco.')

        egreso.refresh_from_db()
        self.assertEqual((egreso.monto, egreso.metodo), (Decimal('12.00'), 'efectivo'))

        # Con «Otro banco» y su nombre sí se guarda; Payphone pasa a tarjeta · Payphone.
        self.editar_tecnico(self.admin, egreso, costo_repuestos='12', forma_pago_repuestos='transferencia',
                            banco_repuestos='otro', banco_otro_repuestos='Banco Bolivariano')
        egreso.refresh_from_db()
        self.assertEqual(egreso.forma_pago_texto, 'Transferencia · Banco Bolivariano')
        self.editar_tecnico(self.admin, egreso, costo_repuestos='12', forma_pago_repuestos='payphone',
                            banco_repuestos='pichincha')
        egreso.refresh_from_db()
        salida = SalidaEquipo.objects.get(ingreso=self.ingreso)
        self.assertEqual((egreso.forma_pago_texto, salida.banco_repuestos), ('Tarjeta · Payphone', ''))

    def test_editar_repuesto_tecnico_no_sirve_para_egresos_de_caja(self):
        egreso = self.egreso_caja()
        respuesta = self.editar_tecnico(self.admin, egreso, costo_repuestos='1', forma_pago_repuestos='efectivo')
        self.assertContains(respuesta, 'Ese egreso no es un repuesto del técnico')
        egreso.refresh_from_db()
        self.assertEqual(egreso.monto, Decimal('55.00'))
