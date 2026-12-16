"""Seguimiento de pago, Total de seguimiento: egresos de la semana y total neto
(ingresos − egresos) con los filtros de sede y forma de pago."""
from datetime import date
from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from .models import CategoriaEgreso, Cliente, Egreso, IngresoEquipo
from .seguimiento_pago import egresos_y_neto, monto_egreso_en

# Semana del lunes 30 de noviembre al domingo 6 de diciembre de 2026.
LUNES = date(2026, 11, 30)
MIERCOLES = date(2026, 12, 2)
DOMINGO = date(2026, 12, 6)


class TotalNetoTests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.admin = User.objects.create_superuser(username='RootAdmin', email='admin@example.com', password='x')
        self.client.force_login(self.admin)
        self.categoria, _ = CategoriaEgreso.objects.get_or_create(nombre='Otros')
        self.cliente = Cliente.objects.create(cedula='0912345678', nombres='María Loor')

        # Ingresos: Guayaquil 312 en efectivo + 100 por transferencia; Quito 50 en efectivo.
        self.anticipo('guayaquil', '312.00', 'efectivo')
        self.anticipo('guayaquil', '100.00', 'transferencia', anticipo_banco='pichincha')
        self.anticipo('quito', '50.00', 'efectivo')

        # Egresos de la semana.
        self.egreso('guayaquil', '50.00', 'efectivo')
        self.egreso(
            'guayaquil', '28.95', 'mixto',
            monto_1=Decimal('18.95'), metodo_1='efectivo', monto_2=Decimal('10.00'), metodo_2='transferencia',
        )
        self.egreso('guayaquil', '20.00', 'transferencia', banco='pichincha')
        self.egreso('guayaquil', '5.00', 'tarjeta', tarjeta_app='payphone')
        self.egreso('quito', '7.00', 'efectivo')
        self.egreso('general', '100.00', 'efectivo')
        self.egreso('', '3.00', 'efectivo')  # egreso viejo sin oficina
        # Fuera de la semana: no cuenta.
        self.egreso('guayaquil', '999.00', 'efectivo', fecha=date(2026, 12, 7))

    def anticipo(self, sede, monto, metodo, **extra):
        return IngresoEquipo.objects.create(
            sede=sede, fecha_ingreso=MIERCOLES, cliente=self.cliente, tipo_equipo='laptop', marca='HP',
            modelo_serie='Pavilion', problema_reportado='No enciende', valor_acordado=Decimal(monto),
            abono_anticipo=Decimal(monto), anticipo_metodo=metodo,
            estado='en_reparacion', subestado_reparacion='en_reparacion', **extra,
        )

    def egreso(self, sede, monto, metodo, fecha=DOMINGO, **extra):
        return Egreso.objects.create(
            fecha=fecha, sede=sede, categoria=self.categoria, concepto='Gasto',
            monto=Decimal(monto), metodo=metodo, **extra,
        )

    def ver(self, **params):
        with patch('econotec.views_pagos.timezone.localdate', return_value=MIERCOLES):
            return self.client.get(reverse('econotec:seguimiento_pago'), {'semana': LUNES.isoformat(), **params})

    def test_ejemplo_guayaquil_efectivo(self):
        respuesta = self.ver(tipo='total', sede='guayaquil', forma_pago='efectivo')

        neto = respuesta.context['neto']
        self.assertEqual(neto['ingresos'], Decimal('312.00'))
        self.assertEqual(neto['egresos'], Decimal('68.95'))  # 50 + la parte en efectivo del mixto
        self.assertEqual(neto['neto'], Decimal('243.05'))
        self.assertEqual(neto['cantidad'], 2)
        self.assertContains(respuesta, 'Egresos · Efectivo')
        self.assertContains(respuesta, '−$68,95')
        self.assertContains(respuesta, 'Total neto · Efectivo')
        self.assertContains(respuesta, '$243,05')

    def test_cada_forma_de_pago_con_sede(self):
        casos = {
            # forma de pago: (ingresos, egresos, neto)
            '': ('412.00', '103.95', '308.05'),
            'efectivo': ('312.00', '68.95', '243.05'),
            'transferencia': ('100.00', '30.00', '70.00'),
            'tarjeta': ('0.00', '5.00', '-5.00'),
        }
        for forma_pago, (ingresos, egresos, neto) in casos.items():
            with self.subTest(forma_pago=forma_pago):
                datos = self.ver(tipo='total', sede='guayaquil', forma_pago=forma_pago).context['neto']
                self.assertEqual(
                    (datos['ingresos'], datos['egresos'], datos['neto']),
                    (Decimal(ingresos), Decimal(egresos), Decimal(neto)),
                )

    def test_neto_negativo_se_muestra_en_rojo(self):
        respuesta = self.ver(tipo='total', sede='guayaquil', forma_pago='tarjeta')

        self.assertContains(respuesta, 'sp-card is-neto is-negativo')
        self.assertContains(respuesta, '−$5,00')

    def test_todas_las_sedes_incluye_general_y_sin_oficina(self):
        datos = self.ver(tipo='total').context['neto']
        self.assertEqual(datos['ingresos'], Decimal('462.00'))
        self.assertEqual(datos['egresos'], Decimal('213.95'))
        self.assertEqual(datos['neto'], Decimal('248.05'))

        datos = self.ver(tipo='total', forma_pago='efectivo').context['neto']
        self.assertEqual(datos['egresos'], Decimal('178.95'))
        self.assertEqual(datos['neto'], Decimal('183.05'))

    def test_quito_solo_sus_egresos(self):
        datos = self.ver(tipo='total', sede='quito', forma_pago='efectivo').context['neto']
        self.assertEqual((datos['ingresos'], datos['egresos'], datos['neto']),
                         (Decimal('50.00'), Decimal('7.00'), Decimal('43.00')))

    def test_solo_en_total_de_seguimiento(self):
        for tipo in ('equipo', 'producto'):
            with self.subTest(tipo=tipo):
                respuesta = self.ver(tipo=tipo, sede='guayaquil', forma_pago='efectivo')
                self.assertIsNone(respuesta.context['neto'])
                self.assertNotContains(respuesta, 'sp-card is-egresos')
                self.assertNotContains(respuesta, 'Total neto')

    def test_semana_sin_egresos(self):
        datos = egresos_y_neto(date(2026, 11, 23), Decimal('10.00'), 'guayaquil', 'efectivo')
        self.assertEqual((datos['egresos'], datos['neto'], datos['cantidad']), (Decimal('0.00'), Decimal('10.00'), 0))

    def test_monto_egreso_en_mixto(self):
        mixto = Egreso(monto=Decimal('50.00'), metodo='mixto', monto_1=Decimal('30.00'), metodo_1='efectivo',
                       monto_2=Decimal('20.00'), metodo_2='transferencia')
        self.assertEqual(monto_egreso_en(mixto), Decimal('50.00'))
        self.assertEqual(monto_egreso_en(mixto, 'efectivo'), Decimal('30.00'))
        self.assertEqual(monto_egreso_en(mixto, 'transferencia'), Decimal('20.00'))
        self.assertEqual(monto_egreso_en(mixto, 'tarjeta'), Decimal('0.00'))


class ResumenDeTarjetasTests(TotalNetoTests):
    """Al tocar cada tarjeta se abre una ventana que explica de dónde sale su valor."""

    def test_cada_tarjeta_abre_su_resumen(self):
        respuesta = self.ver(tipo='total')
        for dialogo in ('sp-res-total', 'sp-res-egresos', 'sp-res-neto', 'sp-res-metodo-efectivo',
                        'sp-res-metodo-transferencia', 'sp-res-metodo-tarjeta', 'sp-res-saldo',
                        'sp-res-hoy-total', 'sp-res-hoy-efectivo'):
            self.assertContains(respuesta, f'data-resumen="{dialogo}"', count=1)
            self.assertContains(respuesta, f'id="{dialogo}"', count=1)

    def test_resumen_del_total_neto_por_forma_de_pago(self):
        respuesta = self.ver(tipo='total', sede='guayaquil')
        filas = {f['nombre']: (f['ingresos'], f['egresos'], f['neto']) for f in respuesta.context['neto']['por_metodo']}
        # Efectivo: 312 − (50 + 18,95); transferencia: 100 − (10 + 20); tarjeta: 0 − 5.
        self.assertEqual(filas['Efectivo'], (Decimal('312.00'), Decimal('68.95'), Decimal('243.05')))
        self.assertEqual(filas['Transferencia bancaria'], (Decimal('100.00'), Decimal('30.00'), Decimal('70.00')))
        self.assertEqual(filas['Tarjeta de crédito / Payphone'], (Decimal('0.00'), Decimal('5.00'), Decimal('-5.00')))
        neto = respuesta.context['neto']
        self.assertEqual(sum(f[2] for f in filas.values()), neto['neto'])

    def test_resumen_de_egresos_por_categoria_y_cada_egreso(self):
        respuesta = self.ver(tipo='total')
        neto = respuesta.context['neto']
        self.assertEqual(neto['por_categoria'], [
            {'nombre': 'Otros', 'icono': self.categoria.icono, 'monto': Decimal('213.95'), 'cantidad': 7},
        ])
        self.assertEqual(sum(i['monto'] for i in neto['lista']), neto['egresos'])

    def test_resumen_de_un_metodo_lista_cada_pago(self):
        respuesta = self.ver(tipo='total')
        efectivo = next(m for m in respuesta.context['metodos'] if m['clave'] == 'efectivo')
        self.assertEqual([p['monto'] for p in efectivo['lista']], [Decimal('312.00'), Decimal('50.00')])
        self.assertEqual(sum(p['monto'] for p in efectivo['lista']), efectivo['monto'])
        self.assertEqual(respuesta.context['por_dia'][0]['monto'], Decimal('462.00'))
