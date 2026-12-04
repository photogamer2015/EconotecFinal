"""Venta: «¿Aplica dato del cliente?» → «Extraer de un equipo ingresado».

Con la sede y el código de un equipo ingresado (G1024, U1025…) se llenan
los datos de su cliente. La venta se guarda igual que con «Sí».
"""
from datetime import date

from django.test import TestCase
from django.urls import reverse

from . import tests as base_tests
from .models import IngresoEquipo
from .views import _cliente_consumidor_final


class VentaClienteDesdeEquipoTests(TestCase):
    setUp_base = base_tests.VentasTests.setUp
    crear_producto_venta = base_tests.VentasTests.crear_producto_venta
    venta_post_data = base_tests.VentasTests.venta_post_data

    def setUp(self):
        self.setUp_base()
        self.equipo = IngresoEquipo.objects.create(
            sede='guayaquil', numero_equipo=1024, fecha_ingreso=date(2026, 11, 20),
            cliente=self.cliente_existente, tipo_equipo='laptop', marca='HP',
            modelo_serie='Pavilion', problema_reportado='No enciende',
        )
        self.url = reverse('econotec:cliente_buscar_por_equipo')

    def buscar(self, sede, codigo):
        return self.client.get(self.url, {'sede': sede, 'codigo': codigo}).json()

    def test_formulario_ofrece_la_opcion(self):
        response = self.client.get(reverse('econotec:venta_registrar'))
        self.assertContains(response, 'name="venta_aplica_cliente" value="equipo"')
        self.assertContains(response, 'Extraer de un equipo ingresado')
        self.assertContains(response, 'id="venta-equipo-sede"')
        self.assertContains(response, 'id="venta-equipo-codigo"')

    def test_encuentra_cliente_por_sede_y_codigo(self):
        for codigo in ('1024', 'G1024', 'g-1024', ' G 1024 '):
            data = self.buscar('guayaquil', codigo)
            self.assertTrue(data['ok'], codigo)
            self.assertEqual(data['equipo']['codigo'], 'G1024')
            self.assertEqual(data['cliente']['cedula'], '1207342716')
            self.assertEqual(data['cliente']['nombres'], 'Yandri Guevara')
            self.assertEqual(data['cliente']['whatsapp'], '0939746169')
            self.assertEqual(data['cliente']['sector'], 'norte')

    def test_la_sede_importa(self):
        data = self.buscar('quito', '1024')
        self.assertFalse(data['ok'])
        self.assertIn('U1024', data['error'])
        data = self.buscar('quito', 'G1024')
        self.assertFalse(data['ok'])
        self.assertIn('revisa la sede', data['error'])

    def test_errores(self):
        self.assertFalse(self.buscar('', '1024')['ok'])
        self.assertFalse(self.buscar('ventas', '1')['ok'])
        self.assertFalse(self.buscar('guayaquil', 'abc')['ok'])
        self.assertFalse(self.buscar('guayaquil', '9999')['ok'])

    def test_equipo_de_consumidor_final_no_trae_datos(self):
        IngresoEquipo.objects.create(
            sede='quito', numero_equipo=1500, fecha_ingreso=date(2026, 11, 20),
            cliente=_cliente_consumidor_final(), tipo_equipo='laptop', marca='HP',
            modelo_serie='X', problema_reportado='No enciende',
        )
        data = self.buscar('quito', '1500')
        self.assertFalse(data['ok'])
        self.assertIn('Consumidor final', data['error'])

    def test_requiere_sesion(self):
        self.client.logout()
        response = self.client.get(self.url, {'sede': 'guayaquil', 'codigo': '1024'})
        self.assertNotEqual(response.status_code, 200)

    def test_venta_con_la_opcion_se_guarda_con_el_cliente(self):
        antes = IngresoEquipo.objects.filter(sede='ventas').count()
        self.client.post(
            reverse('econotec:venta_registrar'),
            self.venta_post_data(venta_aplica_cliente='equipo'),
        )
        ventas = IngresoEquipo.objects.filter(sede='ventas')
        self.assertEqual(ventas.count(), antes + 1)
        self.assertEqual(ventas.order_by('-pk').first().cliente.cedula, '1207342716')
