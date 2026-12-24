"""Repuestos usados al finalizar el equipo y «Egresos de producto con equipo».

- Finalizar / Editar finalización piden, obligatorio, si se usaron repuestos;
  con «Sí» hay que poner el nombre y el valor de cada repuesto (hasta 5).
- Solo el administrador ve esos valores: página con filtros, resultado por mes
  y un PDF interno. No salen en el PDF del cliente; el repuesto del técnico
  genera solo su egreso en caja (ver test_repuestos_caja).
"""
from datetime import date, timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import TestCase
from django.urls import reverse

from .forms import SalidaEquipoForm
from .models import Cliente, Egreso, IngresoEquipo, SalidaEquipo


class RepuestosEquipoTests(TestCase):
    def setUp(self):
        User = get_user_model()
        asesores = Group.objects.get_or_create(name='Asesores')[0]
        tecnicos = Group.objects.get_or_create(name='Tecnicos')[0]
        self.tecnico = User.objects.create_user(username='victor', first_name='Victor', password='x')
        self.tecnico.groups.add(tecnicos)
        self.asesora = User.objects.create_user(username='ana', first_name='Ana', password='x')
        self.asesora.groups.add(asesores)
        self.admin = User.objects.create_superuser(username='jefe', password='x', email='jefe@example.com')
        self.cliente = Cliente.objects.create(cedula='0912345678', nombres='Randy Rodriguez', whatsapp='0991234567')
        self.client.force_login(self.tecnico)

    def crear_ingreso(self, sede='guayaquil', valor='85.00'):
        return IngresoEquipo.objects.create(
            sede=sede, fecha_ingreso=date.today(), cliente=self.cliente,
            tipo_equipo='impresora', marca='Epson', modelo_serie='L3150', problema_reportado='No imprime',
            valor_acordado=Decimal(valor), tecnico_encargado=self.tecnico, registrado_por=self.tecnico,
            estado='en_reparacion', subestado_reparacion='en_reparacion',
        )

    def crear_salida(self, costo, fecha=None, sede='guayaquil', valor='85.00', uso='si', detalle='Cabezal Epson'):
        ingreso = self.crear_ingreso(sede=sede, valor=valor)
        return SalidaEquipo.objects.create(
            ingreso=ingreso, fecha_salida=fecha or date.today(), estado_reparacion='pendiente_retiro',
            tecnico_reparo=self.tecnico, registrado_por=self.tecnico,
            uso_repuestos=uso, costo_repuestos=Decimal(costo),
            detalle_repuestos=detalle if uso == 'si' else '',
        )

    def datos(self, **extra):
        datos = {
            'fecha_salida': date.today().isoformat(),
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

    def finalizar(self, ingreso, **extra):
        return self.client.post(
            reverse('econotec:salida_registrar', kwargs={'ingreso_pk': ingreso.pk}), self.datos(**extra),
        )

    # ── Reporte del técnico obligatorio ──────────────────────────────
    def test_pantalla_lo_marca_obligatorio(self):
        ingreso = self.crear_ingreso()
        r = self.client.get(reverse('econotec:salida_registrar', kwargs={'ingreso_pk': ingreso.pk}))
        self.assertTrue(r.context['form'].fields['reporte_tecnico'].required)
        self.assertRegex(r.content.decode(), r'<textarea[^>]*name="reporte_tecnico"[^>]*\srequired')

    def test_sin_texto_no_se_finaliza(self):
        ingreso = self.crear_ingreso()
        for reporte in ('', '  \n ', '.', '---', '123'):
            r = self.finalizar(ingreso, uso_repuestos='no', reporte_tecnico=reporte)
            self.assertContains(r, SalidaEquipoForm.MENSAJE_REPORTE)
        self.assertFalse(SalidaEquipo.objects.filter(ingreso=ingreso).exists())

    def test_con_texto_libre_se_finaliza_y_guarda(self):
        ingreso = self.crear_ingreso()
        self.finalizar(ingreso, uso_repuestos='no', reporte_tecnico='Limpieza')
        self.assertTrue(SalidaEquipo.objects.filter(ingreso=ingreso).exists())
        ingreso.refresh_from_db()
        self.assertEqual(ingreso.reporte_tecnico, 'Limpieza')

    def test_editar_no_permite_borrarlo(self):
        ingreso = self.crear_ingreso()
        self.finalizar(ingreso, uso_repuestos='no', reporte_tecnico='Limpieza')
        url = reverse('econotec:salida_editar', kwargs={'pk': ingreso.salida.pk})
        r = self.client.post(url, self.datos(uso_repuestos='no', reporte_tecnico=' '))
        self.assertContains(r, SalidaEquipoForm.MENSAJE_REPORTE)
        ingreso.refresh_from_db()
        self.assertEqual(ingreso.reporte_tecnico, 'Limpieza')

    # ── Formulario del técnico ───────────────────────────────────────
    def test_formulario_pregunta_por_los_repuestos(self):
        ingreso = self.crear_ingreso()
        respuesta = self.client.get(reverse('econotec:salida_registrar', kwargs={'ingreso_pk': ingreso.pk}))
        self.assertContains(respuesta, '¿Has usado repuestos para reparar este equipo?')
        self.assertContains(respuesta, 'type="radio" name="uso_repuestos"', count=2)
        self.assertContains(respuesta, 'solo lo ve el administrador')
        self.assertContains(respuesta, 'Nombre del repuesto *')

    def test_sin_responder_no_se_finaliza(self):
        ingreso = self.crear_ingreso()
        respuesta = self.finalizar(ingreso)
        self.assertEqual(respuesta.status_code, 200)
        self.assertContains(respuesta, 'Indica si usaste repuestos')
        self.assertFalse(SalidaEquipo.objects.filter(ingreso=ingreso).exists())

    def test_si_exige_el_valor(self):
        ingreso = self.crear_ingreso()
        for valor in ('', '0'):
            respuesta = self.finalizar(ingreso, uso_repuestos='si', detalle_repuestos='Cabezal', costo_repuestos=valor)
            self.assertContains(respuesta, 'Indica cuánto costó el repuesto (mayor a $0)')
        self.assertFalse(SalidaEquipo.objects.filter(ingreso=ingreso).exists())

    def test_si_exige_el_nombre_del_repuesto(self):
        ingreso = self.crear_ingreso()
        for nombre in ('', '   '):
            respuesta = self.finalizar(ingreso, uso_repuestos='si', detalle_repuestos=nombre, costo_repuestos='55')
            self.assertContains(respuesta, 'Escribe el nombre del repuesto que usaste.')
        self.assertFalse(SalidaEquipo.objects.filter(ingreso=ingreso).exists())

    def test_si_guarda_el_valor_y_crea_su_egreso_en_caja(self):
        ingreso = self.crear_ingreso()
        respuesta = self.finalizar(
            ingreso, uso_repuestos='si', detalle_repuestos='  Cabezal Epson L3150 ', costo_repuestos='55.00',
            forma_pago_repuestos='transferencia', banco_repuestos='guayaquil',
        )
        salida = SalidaEquipo.objects.get(ingreso=ingreso)
        self.assertRedirects(respuesta, reverse('econotec:salida_listo_aviso', kwargs={'pk': salida.pk}),
                             fetch_redirect_response=False)
        self.assertEqual((salida.uso_repuestos, salida.costo_repuestos), ('si', Decimal('55.00')))
        self.assertEqual(salida.detalle_repuestos, 'Cabezal Epson L3150')
        self.assertEqual(salida.forma_pago_repuestos, 'transferencia')
        egreso = Egreso.objects.get()
        self.assertEqual(egreso.salida_repuesto, salida)
        self.assertEqual((egreso.monto, egreso.metodo, egreso.banco), (Decimal('55.00'), 'transferencia', 'guayaquil'))
        self.assertEqual(egreso.forma_pago_texto, 'Transferencia · Banco Guayaquil')

    def test_transferencia_exige_el_banco(self):
        ingreso = self.crear_ingreso()
        datos = dict(uso_repuestos='si', detalle_repuestos='Cabezal', costo_repuestos='55',
                     forma_pago_repuestos='transferencia')
        respuesta = self.finalizar(ingreso, **datos)
        self.assertContains(respuesta, 'Elige de qué banco fue la transferencia del repuesto.')
        respuesta = self.finalizar(ingreso, banco_repuestos='otro', **datos)
        self.assertContains(respuesta, 'Escribe el nombre del banco.')
        self.assertFalse(SalidaEquipo.objects.filter(ingreso=ingreso).exists())

        self.finalizar(ingreso, banco_repuestos='otro', banco_otro_repuestos=' Banco de Loja ', **datos)
        salida = SalidaEquipo.objects.get(ingreso=ingreso)
        self.assertEqual(salida.forma_pago_repuestos_texto, 'Transferencia · Banco de Loja')
        self.assertEqual(Egreso.objects.get().forma_pago_texto, 'Transferencia · Banco de Loja')

    def test_efectivo_no_guarda_banco(self):
        ingreso = self.crear_ingreso()
        self.finalizar(ingreso, uso_repuestos='si', detalle_repuestos='Cabezal', costo_repuestos='55',
                       forma_pago_repuestos='efectivo', banco_repuestos='pichincha')
        salida = SalidaEquipo.objects.get(ingreso=ingreso)
        self.assertEqual((salida.banco_repuestos, Egreso.objects.get().banco), ('', ''))

    def test_si_exige_la_forma_de_pago(self):
        ingreso = self.crear_ingreso()
        respuesta = self.finalizar(ingreso, uso_repuestos='si', detalle_repuestos='Cabezal', costo_repuestos='55')
        self.assertContains(respuesta, 'Indica si el repuesto se pagó en efectivo, por transferencia o con Payphone.')
        self.assertFalse(SalidaEquipo.objects.filter(ingreso=ingreso).exists())

    def test_no_guarda_cero_aunque_venga_un_valor(self):
        ingreso = self.crear_ingreso()
        self.finalizar(ingreso, uso_repuestos='no', detalle_repuestos='Cabezal', costo_repuestos='40',
                       forma_pago_repuestos='efectivo')
        salida = SalidaEquipo.objects.get(ingreso=ingreso)
        self.assertEqual((salida.uso_repuestos, salida.costo_repuestos), ('no', Decimal('0.00')))
        self.assertEqual((salida.detalle_repuestos, salida.forma_pago_repuestos), ('', ''))

    def test_editar_finalizacion_cambia_los_repuestos(self):
        salida = self.crear_salida('20.00')
        url = reverse('econotec:salida_editar', kwargs={'pk': salida.pk})
        pagina = self.client.get(url)
        self.assertContains(pagina, 'value="20.00"')
        self.assertContains(pagina, 'value="Cabezal Epson"')
        self.client.post(url, self.datos(uso_repuestos='si', detalle_repuestos='Rodillo', costo_repuestos='35.50',
                                         forma_pago_repuestos='efectivo'))
        salida.refresh_from_db()
        self.assertEqual((salida.detalle_repuestos, salida.costo_repuestos), ('Rodillo', Decimal('35.50')))

    def test_hoja_del_cliente_no_muestra_los_repuestos(self):
        salida = self.crear_salida('55.00')
        respuesta = self.client.get(reverse('econotec:salida_imprimir', kwargs={'pk': salida.pk}))
        self.assertEqual(respuesta.status_code, 200)
        self.assertNotContains(respuesta, 'epuesto')
        self.assertNotContains(respuesta, '55,00')
        self.assertNotContains(respuesta, 'Cabezal Epson')

    # ── Apartado del administrador ───────────────────────────────────
    def test_solo_el_administrador_entra(self):
        self.crear_salida('55.00')
        for usuario in (self.tecnico, self.asesora):
            self.client.force_login(usuario)
            for nombre in ('admin_repuestos_equipos', 'admin_repuestos_equipos_pdf'):
                respuesta = self.client.get(reverse(f'econotec:{nombre}'))
                self.assertNotEqual(respuesta.status_code, 200, (usuario.username, nombre))

    def test_lista_resta_los_repuestos_del_valor_del_equipo(self):
        self.crear_salida('55.00', valor='85.00')
        self.crear_salida('100.00', valor='60.00')
        self.crear_salida('0.00', uso='no')
        self.client.force_login(self.admin)
        respuesta = self.client.get(reverse('econotec:admin_repuestos_equipos'))
        totales = respuesta.context['totales']
        self.assertEqual(totales['cantidad'], 2)
        self.assertEqual(totales['valor'], Decimal('145.00'))
        self.assertEqual(totales['repuestos'], Decimal('155.00'))
        self.assertEqual(totales['resultado'], Decimal('-10.00'))
        resultados = sorted(f['resultado'] for f in respuesta.context['filas'])
        self.assertEqual(resultados, [Decimal('-40.00'), Decimal('30.00')])
        self.assertContains(respuesta, 'Ver PDF exclusivo para mí')
        self.assertContains(respuesta, 'Cabezal Epson')
        self.assertContains(respuesta, 'Resultado total por mes')

    def test_filtros_hoy_ayer_y_oficina(self):
        hoy = date.today()
        self.crear_salida('10.00', fecha=hoy)
        self.crear_salida('20.00', fecha=hoy - timedelta(days=1), sede='quito')
        self.client.force_login(self.admin)
        url = reverse('econotec:admin_repuestos_equipos')

        def total(**filtros):
            return self.client.get(url, filtros).context['totales']['repuestos']

        self.assertEqual(total(periodo='hoy'), Decimal('10.00'))
        self.assertEqual(total(periodo='ayer'), Decimal('20.00'))
        desde = (hoy - timedelta(days=1)).isoformat()
        self.assertEqual(total(periodo='rango', desde=desde, hasta=hoy.isoformat()), Decimal('30.00'))
        self.assertEqual(total(periodo='rango', desde=desde, hasta=hoy.isoformat(), sede='quito'), Decimal('20.00'))

    def test_resultado_por_mes(self):
        hoy = date.today()
        self.crear_salida('55.00', fecha=hoy.replace(day=1), valor='85.00')
        self.client.force_login(self.admin)
        respuesta = self.client.get(reverse('econotec:admin_repuestos_equipos'))
        mes = respuesta.context['meses'][hoy.month - 1]
        self.assertEqual((mes['cantidad'], mes['repuestos'], mes['resultado']), (1, Decimal('55.00'), Decimal('30.00')))
        self.assertEqual(respuesta.context['total_ano']['repuestos'], Decimal('55.00'))

    def test_pdf_del_periodo_y_de_un_equipo(self):
        salida = self.crear_salida('55.00', detalle='Cabezal & tinta <negra>')
        self.client.force_login(self.admin)
        url = reverse('econotec:admin_repuestos_equipos_pdf')
        for consulta in ({}, {'salida': salida.pk}):
            respuesta = self.client.get(url, consulta)
            self.assertEqual(respuesta['Content-Type'], 'application/pdf')
            self.assertTrue(respuesta.content.startswith(b'%PDF'))
        self.assertIn(salida.ingreso.codigo_equipo, respuesta['Content-Disposition'])

    def test_tarjeta_en_el_registro_administrativo(self):
        self.crear_salida('55.00')
        self.crear_salida('12.50')
        self.client.force_login(self.admin)
        respuesta = self.client.get(reverse('econotec:admin_dashboard'))
        self.assertContains(respuesta, 'Egresos de producto con equipo')
        self.assertContains(respuesta, '$67,50')
        self.assertContains(respuesta, reverse('econotec:admin_repuestos_equipos'))
