"""Venta de producto «¿Se hizo a domicilio?».

- Por defecto No: la venta funciona exactamente igual que antes.
- Con Sí: «Valor a domicilio (USD)» con su propio método de pago (también
  mixto). «Valor total de la venta» sigue siendo solo el producto; el total
  a cobrar es producto + domicilio.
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


def domicilio(valor='5.00', metodo='efectivo', **extra):
    datos = {
        'venta_a_domicilio': 'si',
        'venta_domicilio_valor': valor,
        'venta_domicilio_metodo': metodo,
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
        self.assertContains(response, 'Método de pago del valor a domicilio')
        self.assertContains(response, 'Pago Mixto (Dividir el valor a domicilio en dos)')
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
        self.assertIn('Domicilio: Efectivo', venta.resumen_metodos_pago)

    def test_domicilio_con_transferencia_y_producto_con_pago_mixto(self):
        response = self.registrar(**{
            'ing-anticipo_metodo': 'mixto',
            'ing-anticipo_monto_1': '20.00',
            'ing-anticipo_metodo_1': 'efectivo',
            'ing-anticipo_monto_2': '5.00',
            'ing-anticipo_metodo_2': 'tarjeta',
            **domicilio('8.00', 'transferencia', venta_domicilio_banco='otro',
                        venta_domicilio_banco_otro='Banco Bolivariano'),
        })

        self.assertRedirects(response, reverse('econotec:venta_lista'))
        venta = IngresoEquipo.objects.get(sede='ventas')
        self.assertEqual(venta.anticipo_metodo, 'mixto')
        self.assertEqual(venta.domicilio_metodo, 'transferencia')
        self.assertEqual(venta.domicilio_banco, 'otro')
        self.assertEqual(venta.domicilio_banco_otro, 'Banco Bolivariano')
        self.assertEqual(venta.total_abonado, Decimal('33.00'))
        self.assertIn('Domicilio: Transferencia bancaria (Banco Bolivariano)', venta.resumen_metodos_pago)

    def test_domicilio_con_pago_mixto_guarda_sus_dos_partes(self):
        response = self.registrar(**domicilio(
            '10.00', 'mixto',
            venta_domicilio_monto_1='4.00', venta_domicilio_metodo_1='efectivo',
            venta_domicilio_monto_2='6.00', venta_domicilio_metodo_2='transferencia',
            venta_domicilio_banco_2='pichincha',
        ))

        self.assertRedirects(response, reverse('econotec:venta_lista'))
        venta = IngresoEquipo.objects.get(sede='ventas')
        self.assertEqual(venta.domicilio_metodo, 'mixto')
        self.assertEqual(venta.domicilio_monto_1, Decimal('4.00'))
        self.assertEqual(venta.domicilio_metodo_1, 'efectivo')
        self.assertEqual(venta.domicilio_banco_1, '')
        self.assertEqual(venta.domicilio_monto_2, Decimal('6.00'))
        self.assertEqual(venta.domicilio_metodo_2, 'transferencia')
        self.assertEqual(venta.domicilio_banco_2, 'pichincha')
        self.assertEqual(
            [parte['detalle'] for parte in venta.domicilio_mixto_partes],
            ['Efectivo', 'Transferencia bancaria - Banco Pichincha'],
        )
        self.assertEqual(venta.total_abonado, Decimal('35.00'))
        self.assertEqual(venta.estado_pago, 'Pagado')

    def test_domicilio_mixto_que_no_suma_el_valor_no_registra(self):
        response = self.registrar(**domicilio(
            '10.00', 'mixto',
            venta_domicilio_monto_1='4.00', venta_domicilio_metodo_1='efectivo',
            venta_domicilio_monto_2='5.00', venta_domicilio_metodo_2='tarjeta',
        ))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'La suma del pago mixto del domicilio debe ser igual al valor a domicilio: $10.00.')
        self.assertFalse(IngresoEquipo.objects.filter(sede='ventas').exists())
        # El formulario vuelve con lo que se había escrito.
        self.assertContains(response, '<option value="si" selected>Sí</option>', html=True)

    def test_domicilio_si_exige_valor_y_datos_de_su_metodo(self):
        casos = [
            (domicilio(''), 'Ingresa el valor a domicilio (mayor a $0.00).'),
            (domicilio('0'), 'Ingresa el valor a domicilio (mayor a $0.00).'),
            (domicilio('5.00', 'transferencia'), 'Indica el banco usado para la transferencia del domicilio.'),
            (domicilio('5.00', 'tarjeta'), 'Selecciona la aplicación o tarjeta usada para pagar el domicilio.'),
            (domicilio('5.00', 'cheque'), 'Selecciona el método de pago del valor a domicilio.'),
        ]
        for datos, error in casos:
            response = self.registrar(**datos)
            self.assertContains(response, error)
        self.assertFalse(IngresoEquipo.objects.filter(sede='ventas').exists())

    def test_venta_por_abono_cobra_el_domicilio_completo(self):
        response = self.registrar(**{
            'venta_pago_modalidad': 'abono',
            'ing-abono_anticipo': '10.00',
            **domicilio('5.00', 'tarjeta', venta_domicilio_tarjeta_app='deuna'),
        })

        self.assertRedirects(response, reverse('econotec:venta_lista_parciales'))
        venta = IngresoEquipo.objects.get(sede='ventas')
        self.assertEqual(venta.abono_anticipo, Decimal('10.00'))
        self.assertEqual(venta.domicilio_cobrado, Decimal('5.00'))
        self.assertEqual(venta.valor_efectivo_a_cobrar, Decimal('30.00'))
        self.assertEqual(venta.total_abonado, Decimal('15.00'))
        self.assertEqual(venta.diferencia, Decimal('15.00'))  # solo el producto queda pendiente
        self.assertEqual(venta.estado_pago, 'Parcial')

    def test_editar_venta_muestra_y_conserva_el_domicilio(self):
        self.registrar(**domicilio('7.00', 'tarjeta', venta_domicilio_tarjeta_app='payphone'))
        venta = IngresoEquipo.objects.get(sede='ventas')
        self.client.force_login(self.admin)

        response = self.client.get(reverse('econotec:venta_editar', args=[venta.pk]))
        self.assertContains(response, '<option value="si" selected>Sí</option>', html=True)
        self.assertContains(response, 'value="7.00"')

        response = self.client.post(
            reverse('econotec:venta_editar', args=[venta.pk]),
            self.venta_post_data(**{
                'ing-valor_acordado': '25.00',
                **domicilio('7.00', 'tarjeta', venta_domicilio_tarjeta_app='payphone'),
            }),
        )
        self.assertRedirects(response, reverse('econotec:venta_lista'))
        venta.refresh_from_db()
        self.assertEqual(venta.domicilio_cobrado, Decimal('7.00'))
        self.assertEqual(venta.domicilio_tarjeta_app, 'payphone')
        self.assertEqual(venta.total_abonado, Decimal('32.00'))

    # ── Caja, seguimiento y pagos ───────────────────────

    def test_domicilio_entra_a_ventas_en_caja_y_seguimiento_con_su_metodo(self):
        self.registrar(**domicilio(
            '10.00', 'mixto',
            venta_domicilio_monto_1='4.00', venta_domicilio_metodo_1='efectivo',
            venta_domicilio_monto_2='6.00', venta_domicilio_metodo_2='transferencia',
            venta_domicilio_banco_2='pichincha',
        ))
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
        self.registrar(**domicilio('20.00', 'efectivo'))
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
