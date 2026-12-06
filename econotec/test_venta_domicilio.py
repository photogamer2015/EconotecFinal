"""Venta de producto «¿Se hizo a domicilio?».

- Por defecto No: la venta funciona exactamente igual que antes.
- Con Sí: «Valor a domicilio (USD)», que se paga con el mismo método de la
  venta (sin selector propio). «Valor total de la venta» sigue siendo solo el
  producto; el total a cobrar es producto + domicilio. En pago mixto, las dos
  partes cubren producto + domicilio.
- El domicilio se cobra completo al registrar (también en ventas por abono)
  y entra a Ventas en Caja, Seguimiento de pago y el resumen del mes.
- Las ventas viejas quedan con «A domicilio: No» y valor $0.00.
"""
from datetime import date
from decimal import Decimal
from importlib import import_module
from unittest.mock import patch

from django.apps import apps as django_apps
from django.test import TestCase
from django.urls import reverse

from . import tests as base_tests
from . import views_print
from .caja import caja_del_periodo, movimientos_de_dinero
from .models import IngresoEquipo
from .seguimiento_pago import TOTAL, cobros_del_periodo, cobros_detallados
from .views_admin import _ingresos_dinero_mes


def domicilio(valor='5.00', **extra):
    datos = {
        'venta_a_domicilio': 'si',
        'venta_domicilio_valor': valor,
    }
    datos.update(extra)
    return datos


class VentaDomicilioTests(TestCase):
    # Mismo usuario, cliente, producto y POST de venta que VentasTests.
    setUp = base_tests.VentasTests.setUp
    crear_producto_venta = base_tests.VentasTests.crear_producto_venta
    venta_post_data = base_tests.VentasTests.venta_post_data

    def registrar(self, **overrides):
        return self.client.post(reverse('econotec:venta_registrar'), self.venta_post_data(**overrides))

    # ── Formulario ──────────────────────────────────────

    def test_formulario_pregunta_domicilio_con_no_por_defecto(self):
        response = self.client.get(reverse('econotec:venta_registrar'))

        self.assertContains(response, '¿Se hizo a domicilio?')
        self.assertContains(response, 'Valor a domicilio (USD)')
        self.assertNotContains(response, 'Método de pago del valor a domicilio')
        self.assertNotContains(response, 'name="venta_domicilio_metodo"')
        self.assertContains(response, 'El domicilio se paga con el mismo método de pago de la venta')
        self.assertContains(response, '<option value="no" selected>No</option>', html=True)
        self.assertContains(response, 'id="venta-domicilio-total"')
        html = response.content.decode()
        # La pregunta va debajo del valor total y antes del método de pago del producto.
        self.assertLess(html.index('Valor total de la venta (USD)'), html.index('¿Se hizo a domicilio?'))
        self.assertLess(html.index('¿Se hizo a domicilio?'), html.index('Método de pago del valor cobrado'))

    # ── Sin domicilio: igual que antes ──────────────────

    def test_venta_sin_domicilio_queda_igual_que_antes(self):
        for extra in ({}, {'venta_a_domicilio': 'no', 'venta_domicilio_valor': '9.00'}):
            IngresoEquipo.objects.filter(sede='ventas').delete()
            response = self.registrar(**extra)

            self.assertRedirects(response, reverse('econotec:venta_lista'))
            venta = IngresoEquipo.objects.get(sede='ventas')
            self.assertEqual(venta.a_domicilio, 'no')
            self.assertEqual(venta.valor_domicilio, Decimal('0.00'))
            self.assertEqual(venta.domicilio_cobrado, Decimal('0.00'))
            self.assertEqual(venta.valor_acordado, Decimal('25.00'))
            self.assertEqual(venta.abono_anticipo, Decimal('25.00'))
            self.assertEqual(venta.valor_efectivo_a_cobrar, Decimal('25.00'))
            self.assertEqual(venta.total_abonado, Decimal('25.00'))
            self.assertEqual(venta.estado_pago, 'Pagado')
            self.assertNotIn('Domicilio', venta.resumen_metodos_pago)

    # ── Con domicilio ───────────────────────────────────

    def test_venta_con_domicilio_en_efectivo_suma_al_total_y_queda_pagada(self):
        response = self.registrar(**domicilio('5.00'))

        self.assertRedirects(response, reverse('econotec:venta_lista'))
        venta = IngresoEquipo.objects.get(sede='ventas')
        self.assertEqual(venta.a_domicilio, 'si')
        self.assertEqual(venta.valor_acordado, Decimal('25.00'))  # solo el producto
        self.assertEqual(venta.valor_domicilio, Decimal('5.00'))
        self.assertEqual(venta.domicilio_cobrado, Decimal('5.00'))
        self.assertEqual(venta.domicilio_metodo, 'efectivo')
        self.assertEqual(venta.abono_anticipo, Decimal('25.00'))
        self.assertEqual(venta.valor_efectivo_a_cobrar, Decimal('30.00'))
        self.assertEqual(venta.total_abonado, Decimal('30.00'))
        self.assertEqual(venta.diferencia, Decimal('0.00'))
        self.assertEqual(venta.estado_pago, 'Pagado')
        # Mismo método que la venta: no se repite «Domicilio: …».
        self.assertEqual(venta.resumen_metodos_pago, 'Efectivo')

    def test_domicilio_toma_la_transferencia_de_la_venta(self):
        # Aunque llegue un método viejo del domicilio, manda el de la venta.
        response = self.registrar(**{
            'ing-anticipo_metodo': 'transferencia',
            'ing-anticipo_banco': 'pichincha',
            **domicilio('20.00', venta_domicilio_metodo='efectivo'),
        })

        self.assertRedirects(response, reverse('econotec:venta_lista'))
        venta = IngresoEquipo.objects.get(sede='ventas')
        self.assertEqual(venta.domicilio_metodo, 'transferencia')
        self.assertEqual(venta.domicilio_banco, 'pichincha')
        self.assertEqual(venta.total_abonado, Decimal('45.00'))
        self.assertEqual(venta.resumen_metodos_pago, 'Transferencia bancaria (Banco Pichincha)')

        movimientos = [m for m in movimientos_de_dinero() if m['ingreso_id'] == venta.pk]
        self.assertEqual(
            sorted((parte['metodo'], parte['monto']) for m in movimientos for parte in m['partes']),
            [('transferencia', Decimal('20.00')), ('transferencia', Decimal('25.00'))],
        )

    def test_domicilio_toma_la_tarjeta_de_la_venta(self):
        response = self.registrar(**{
            'ing-anticipo_metodo': 'tarjeta',
            'ing-anticipo_tarjeta_app': 'deuna',
            **domicilio('5.00'),
        })

        self.assertRedirects(response, reverse('econotec:venta_lista'))
        venta = IngresoEquipo.objects.get(sede='ventas')
        self.assertEqual(venta.domicilio_metodo, 'tarjeta')
        self.assertEqual(venta.domicilio_tarjeta_app, 'deuna')

    def test_pago_mixto_cubre_producto_mas_domicilio_y_se_reparte(self):
        response = self.registrar(**{
            'ing-anticipo_metodo': 'mixto',
            'ing-anticipo_monto_1': '10.00',
            'ing-anticipo_metodo_1': 'efectivo',
            'ing-anticipo_monto_2': '20.00',
            'ing-anticipo_metodo_2': 'transferencia',
            'ing-anticipo_banco_2': 'pichincha',
            **domicilio('5.00'),
        })

        self.assertRedirects(response, reverse('econotec:venta_lista'))
        venta = IngresoEquipo.objects.get(sede='ventas')
        # Total $30 = producto $25 + domicilio $5, repartido 1/3 y 2/3.
        self.assertEqual(venta.anticipo_metodo, 'mixto')
        self.assertEqual(venta.domicilio_metodo, 'mixto')
        self.assertEqual(venta.domicilio_monto_1, Decimal('1.67'))
        self.assertEqual(venta.domicilio_metodo_1, 'efectivo')
        self.assertEqual(venta.domicilio_monto_2, Decimal('3.33'))
        self.assertEqual(venta.domicilio_metodo_2, 'transferencia')
        self.assertEqual(venta.domicilio_banco_2, 'pichincha')
        self.assertEqual(venta.anticipo_monto_1, Decimal('8.33'))
        self.assertEqual(venta.anticipo_monto_2, Decimal('16.67'))
        self.assertEqual(venta.total_abonado, Decimal('30.00'))
        self.assertEqual(venta.estado_pago, 'Pagado')

        # Caja: por método suma lo que se escribió en cada parte.
        por_metodo = {}
        for m in movimientos_de_dinero():
            if m['ingreso_id'] != venta.pk:
                continue
            for parte in m['partes']:
                por_metodo[parte['metodo']] = por_metodo.get(parte['metodo'], Decimal('0.00')) + parte['monto']
        self.assertEqual(por_metodo, {'efectivo': Decimal('10.00'), 'transferencia': Decimal('20.00')})

        # Al editar, cada parte vuelve a mostrar producto + domicilio.
        self.client.force_login(self.admin)
        response = self.client.get(reverse('econotec:venta_editar', args=[venta.pk]))
        self.assertContains(response, 'name="ing-anticipo_monto_1" value="10.00"')
        self.assertContains(response, 'name="ing-anticipo_monto_2" value="20.00"')

    def test_pago_mixto_que_no_suma_producto_mas_domicilio_no_registra(self):
        response = self.registrar(**{
            'ing-anticipo_metodo': 'mixto',
            'ing-anticipo_monto_1': '20.00',
            'ing-anticipo_metodo_1': 'efectivo',
            'ing-anticipo_monto_2': '5.00',
            'ing-anticipo_metodo_2': 'tarjeta',
            **domicilio('8.00'),
        })

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'La suma del pago mixto debe ser igual al total del abono / anticipo: $33.00.')
        self.assertFalse(IngresoEquipo.objects.filter(sede='ventas').exists())
        # El formulario vuelve con lo que se había escrito.
        self.assertContains(response, '<option value="si" selected>Sí</option>', html=True)

    def test_domicilio_si_exige_valor(self):
        for datos in (domicilio(''), domicilio('0')):
            response = self.registrar(**datos)
            self.assertContains(response, 'Ingresa el valor a domicilio (mayor a $0.00).')
        self.assertFalse(IngresoEquipo.objects.filter(sede='ventas').exists())

    def test_venta_por_abono_cobra_el_domicilio_completo(self):
        response = self.registrar(**{
            'venta_pago_modalidad': 'abono',
            'ing-abono_anticipo': '10.00',
            'ing-anticipo_metodo': 'tarjeta',
            'ing-anticipo_tarjeta_app': 'deuna',
            **domicilio('5.00'),
        })

        self.assertRedirects(response, reverse('econotec:venta_lista_parciales'))
        venta = IngresoEquipo.objects.get(sede='ventas')
        self.assertEqual(venta.abono_anticipo, Decimal('10.00'))
        self.assertEqual(venta.domicilio_cobrado, Decimal('5.00'))
        self.assertEqual(venta.valor_efectivo_a_cobrar, Decimal('30.00'))
        self.assertEqual(venta.total_abonado, Decimal('15.00'))
        self.assertEqual(venta.diferencia, Decimal('15.00'))  # solo el producto queda pendiente
        self.assertEqual(venta.estado_pago, 'Parcial')
        self.assertEqual(venta.domicilio_metodo, 'tarjeta')
        self.assertEqual(venta.domicilio_tarjeta_app, 'deuna')

    def test_editar_venta_muestra_y_conserva_el_domicilio(self):
        pago_tarjeta = {'ing-anticipo_metodo': 'tarjeta', 'ing-anticipo_tarjeta_app': 'payphone'}
        self.registrar(**pago_tarjeta, **domicilio('7.00'))
        venta = IngresoEquipo.objects.get(sede='ventas')
        self.client.force_login(self.admin)

        response = self.client.get(reverse('econotec:venta_editar', args=[venta.pk]))
        self.assertContains(response, '<option value="si" selected>Sí</option>', html=True)
        self.assertContains(response, 'value="7.00"')

        response = self.client.post(
            reverse('econotec:venta_editar', args=[venta.pk]),
            self.venta_post_data(**{
                'ing-valor_acordado': '25.00',
                **pago_tarjeta,
                **domicilio('7.00'),
            }),
        )
        self.assertRedirects(response, reverse('econotec:venta_lista'))
        venta.refresh_from_db()
        self.assertEqual(venta.domicilio_cobrado, Decimal('7.00'))
        self.assertEqual(venta.domicilio_tarjeta_app, 'payphone')
        self.assertEqual(venta.total_abonado, Decimal('32.00'))

    # ── Caja, seguimiento y pagos ───────────────────────

    def test_domicilio_entra_a_ventas_en_caja_y_seguimiento_con_su_metodo(self):
        self.registrar(**{
            'ing-anticipo_metodo': 'mixto',
            'ing-anticipo_monto_1': '14.00',
            'ing-anticipo_metodo_1': 'efectivo',
            'ing-anticipo_monto_2': '21.00',
            'ing-anticipo_metodo_2': 'transferencia',
            'ing-anticipo_banco_2': 'pichincha',
            **domicilio('10.00'),
        })
        venta = IngresoEquipo.objects.get(sede='ventas')

        movimientos = [m for m in movimientos_de_dinero() if m['ingreso_id'] == venta.pk]
        self.assertEqual(sorted(m['monto'] for m in movimientos), [Decimal('10.00'), Decimal('25.00')])
        self.assertTrue(all(m['origen'] == 'venta' for m in movimientos))
        domicilio_mov = next(m for m in movimientos if m['monto'] == Decimal('10.00'))
        self.assertEqual(
            [(parte['metodo'], parte['monto']) for parte in domicilio_mov['partes']],
            [('efectivo', Decimal('4.00')), ('transferencia', Decimal('6.00'))],
        )

        caja = caja_del_periodo('2026-07-01', '2026-07-31')
        self.assertEqual(caja['ventas'], Decimal('35.00'))
        self.assertEqual(_ingresos_dinero_mes(2026, 7)['cobros_ventas'], Decimal('35.00'))

        dia = date(2026, 7, 9)
        self.assertEqual(cobros_del_periodo(dia, dia, tipo=TOTAL)['total'], Decimal('35.00'))
        filas = cobros_detallados(dia, dia, tipo=TOTAL)
        self.assertEqual(
            sorted((fila['concepto'], fila['monto']) for fila in filas),
            [('Domicilio', Decimal('10.00')), ('Pago de venta', Decimal('25.00'))],
        )

    def test_historial_de_pagos_muestra_el_domicilio(self):
        self.registrar(**domicilio('5.00'))
        venta = IngresoEquipo.objects.get(sede='ventas')
        self.client.force_login(self.admin)

        response = self.client.get(reverse('econotec:ingreso_abonos', args=[venta.pk]))

        self.assertContains(response, 'DOMICILIO')
        self.assertContains(response, 'Pago del valor a domicilio')

    def test_lista_de_ventas_muestra_domicilio_y_total(self):
        self.registrar(**domicilio('5.00'))

        response = self.client.get(reverse('econotec:venta_lista'))

        self.assertContains(response, 'domicilio $5,00')
        self.assertContains(response, 'Total $30,00')

    # ── Hoja PDF «Registro de venta» ────────────────────

    def textos_pdf(self, venta):
        with patch('reportlab.pdfgen.canvas.Canvas.drawString') as draw:
            pdf = views_print.generar_ingreso_pdf_bytes(venta)
        self.assertTrue(pdf.startswith(b'%PDF'))
        return [call.args[2] for call in draw.call_args_list]

    def test_pdf_venta_a_domicilio_muestra_valor_metodo_y_total(self):
        self.registrar(**domicilio('20.00'))
        venta = IngresoEquipo.objects.filter(sede='ventas').latest('pk')

        textos = self.textos_pdf(venta)

        self.assertIn('Valor a domicilio:', textos)
        self.assertIn('$ 20.00', textos)
        self.assertIn('Pago domicilio:', textos)
        self.assertIn('Total (producto + domicilio):', textos)
        self.assertIn('$ 45.00', textos)
        # El método del producto ya no arrastra «Domicilio: …» (se cortaba).
        self.assertIn('Efectivo', textos)
        self.assertFalse(any(t.startswith('Domicilio:') for t in textos))

    def test_pdf_venta_sin_domicilio_no_muestra_la_linea(self):
        self.registrar()
        venta = IngresoEquipo.objects.filter(sede='ventas').latest('pk')

        textos = self.textos_pdf(venta)

        self.assertNotIn('Valor a domicilio:', textos)
        self.assertNotIn('Total (producto + domicilio):', textos)

    # ── Migración: ventas viejas ────────────────────────

    def test_migracion_deja_ventas_viejas_sin_domicilio_y_valor_cero(self):
        vieja = IngresoEquipo.objects.create(
            sede='ventas', fecha_ingreso=date(2026, 6, 1), cliente=self.cliente_existente,
            tipo_equipo='otro', marca='N/A', modelo_serie='N/A', problema_reportado='Venta vieja',
            valor_acordado=Decimal('12.00'), abono_anticipo=Decimal('12.00'), estado='entregado',
        )
        reparacion = IngresoEquipo.objects.create(
            sede='guayaquil', fecha_ingreso=date(2026, 6, 1), cliente=self.cliente_existente,
            tipo_equipo='laptop', marca='HP', modelo_serie='X', problema_reportado='No enciende',
            a_domicilio='si', valor_domicilio=Decimal('10.00'),
        )
        self.assertEqual(vieja.valor_domicilio, Decimal('10.00'))  # default del modelo

        migracion = import_module('econotec.migrations.0098_venta_domicilio')
        migracion.ventas_viejas_sin_domicilio(django_apps, None)

        vieja.refresh_from_db()
        reparacion.refresh_from_db()
        self.assertEqual(vieja.a_domicilio, 'no')
        self.assertEqual(vieja.valor_domicilio, Decimal('0.00'))
        self.assertEqual(vieja.domicilio_cobrado, Decimal('0.00'))
        self.assertEqual(vieja.total_abonado, Decimal('12.00'))
        self.assertEqual(vieja.estado_pago, 'Pagado')
        # Las reparaciones a domicilio no se tocan.
        self.assertEqual(reparacion.a_domicilio, 'si')
        self.assertEqual(reparacion.valor_domicilio, Decimal('10.00'))

    def test_migracion_pasa_el_domicilio_al_metodo_de_la_venta(self):
        base = dict(
            sede='ventas', fecha_ingreso=date(2026, 12, 4), cliente=self.cliente_existente,
            tipo_equipo='otro', marca='N/A', modelo_serie='N/A', problema_reportado='Venta',
            valor_acordado=Decimal('10.00'), abono_anticipo=Decimal('10.00'), estado='entregado',
            a_domicilio='si', valor_domicilio=Decimal('20.00'), domicilio_cobrado=Decimal('20.00'),
            domicilio_metodo='efectivo',
        )
        transferencia = IngresoEquipo.objects.create(
            **base, anticipo_metodo='transferencia', anticipo_banco='pichincha',
        )
        mixta = IngresoEquipo.objects.create(
            **base, anticipo_metodo='mixto',
            anticipo_monto_1=Decimal('4.00'), anticipo_metodo_1='efectivo',
            anticipo_monto_2=Decimal('6.00'), anticipo_metodo_2='transferencia', anticipo_banco_2='guayaquil',
        )
        sin_domicilio = IngresoEquipo.objects.create(**{
            **base, 'a_domicilio': 'no', 'valor_domicilio': Decimal('0.00'),
            'domicilio_cobrado': Decimal('0.00'), 'anticipo_metodo': 'tarjeta',
        })

        migracion = import_module('econotec.migrations.0099_domicilio_mismo_metodo_venta')
        migracion.domicilio_con_metodo_de_la_venta(django_apps, None)

        transferencia.refresh_from_db()
        self.assertEqual(transferencia.domicilio_metodo, 'transferencia')
        self.assertEqual(transferencia.domicilio_banco, 'pichincha')
        self.assertEqual(transferencia.total_abonado, Decimal('30.00'))
        self.assertEqual(transferencia.resumen_metodos_pago, 'Transferencia bancaria (Banco Pichincha)')

        mixta.refresh_from_db()
        self.assertEqual(mixta.domicilio_metodo, 'mixto')
        self.assertEqual(
            [(p['monto'], p['detalle']) for p in mixta.domicilio_mixto_partes],
            [(Decimal('8.00'), 'Efectivo'), (Decimal('12.00'), 'Transferencia bancaria - Banco Guayaquil')],
        )
        self.assertEqual(mixta.total_abonado, Decimal('30.00'))

        sin_domicilio.refresh_from_db()
        self.assertEqual(sin_domicilio.domicilio_metodo, 'efectivo')
