"""Buscador global del inicio.

Busca por cédula, nombre, teléfono o código de equipo. El técnico ve todo el
proceso (pagos, finalizar, cambiar estado, editar); la asesora solo la salida
de la oficina, con la misma lógica de la ficha: si el equipo no está finalizado
se le avisa, y con saldo pendiente no se puede sacar.
"""
from datetime import date
from decimal import Decimal

from django.urls import reverse

from .models import IngresoEquipo
from .test_salida_retiro import BaseSalidaRetiro
from .views_busqueda import buscar_clientes


class BusquedaGlobalTests(BaseSalidaRetiro):

    def crear_ingreso(self, **extra):
        datos = dict(
            sede='guayaquil', asesor_comercial='Kimberly', fecha_ingreso=date.today(),
            cliente=self.cliente, tipo_equipo='laptop', marca='HP', modelo_serie='Elitebook',
            problema_reportado='No enciende', valor_acordado=Decimal('0.00'),
            tecnico_encargado=self.tecnico, estado='ingresado', registrado_por=self.tecnico,
        )
        datos.update(extra)
        return IngresoEquipo.objects.create(**datos)

    def buscar(self, usuario, q):
        self.client.force_login(usuario)
        respuesta = self.client.get(reverse('econotec:busqueda_global'), {'q': q})
        self.assertEqual(respuesta.status_code, 200)
        return respuesta.content.decode()

    # ── Búsqueda ─────────────────────────────────────────────────────
    def test_busca_por_cedula_telefono_nombre_y_codigo(self):
        ingreso = self.crear_ingreso()
        for q in ('1207342716', '120734', '0939746169', '+593 93 974 6169', 'cliente prueba',
                  'Prueva', ingreso.codigo_equipo, str(ingreso.numero_equipo)):
            with self.subTest(q=q):
                resultados = buscar_clientes(q)
                self.assertEqual([r['cliente'] for r in resultados], [self.cliente])

    def test_nombre_con_error_se_marca_como_parecido(self):
        resultados = buscar_clientes('Prueva')
        self.assertTrue(resultados[0]['parecido'])
        self.assertFalse(buscar_clientes('Prueba')[0]['parecido'])

    def test_sin_resultados(self):
        self.assertEqual(buscar_clientes('zzqqxx'), [])
        self.assertEqual(buscar_clientes('a'), [])

    def test_inicio_muestra_saludo_y_luego_buscador(self):
        self.client.force_login(self.asesora)
        html = self.client.get(reverse('econotec:bienvenida')).content.decode()
        self.assertLess(html.index('id="saludo-tiempo"'), html.index('id="bg-form"'))
        self.assertLess(html.index('id="bg-form"'), html.index('id="actividad-dia-btn"'))

    # ── Acciones por rol ─────────────────────────────────────────────
    def test_tecnico_ve_todo_el_proceso_y_no_la_salida(self):
        salida = self.crear_salida()
        html = self.buscar(self.tecnico, salida.ingreso.codigo_equipo)
        self.assertIn(reverse('econotec:abono_crear', kwargs={'ingreso_pk': salida.ingreso.pk}), html)
        self.assertIn(reverse('econotec:ingreso_abonos', kwargs={'pk': salida.ingreso.pk}), html)
        self.assertIn(reverse('econotec:salida_editar', kwargs={'pk': salida.pk}), html)
        self.assertIn('Cambiar estado', html)
        self.assertNotIn(reverse('econotec:salida_marcar_retirada', kwargs={'pk': salida.pk}), html)
        self.assertNotIn('Salida del equipo', html)

    def test_tecnico_puede_finalizar_equipo_sin_salida(self):
        ingreso = self.crear_ingreso()
        html = self.buscar(self.tecnico, ingreso.codigo_equipo)
        self.assertIn(reverse('econotec:salida_registrar', kwargs={'ingreso_pk': ingreso.pk}), html)

    def test_asesora_solo_ve_la_salida(self):
        salida = self.crear_salida()
        html = self.buscar(self.asesora, salida.ingreso.codigo_equipo)
        self.assertIn(reverse('econotec:salida_marcar_retirada', kwargs={'pk': salida.pk}), html)
        self.assertNotIn(reverse('econotec:abono_crear', kwargs={'ingreso_pk': salida.ingreso.pk}), html)
        self.assertNotIn(reverse('econotec:salida_editar', kwargs={'pk': salida.pk}), html)
        self.assertNotIn('Cambiar estado', html)

    def test_asesora_equipo_sin_finalizar_recibe_aviso(self):
        ingreso = self.crear_ingreso()
        html = self.buscar(self.asesora, ingreso.codigo_equipo)
        self.assertIn('bgAlertaSinFinalizar', html)
        self.assertNotIn('salida_marcar_retirada', html)

    def test_asesora_con_saldo_pendiente_no_tiene_formulario_de_salida(self):
        salida = self.crear_salida(valor=Decimal('25.00'))
        html = self.buscar(self.asesora, salida.ingreso.codigo_equipo)
        self.assertIn('alertaSaldoPendienteSalida', html)
        self.assertNotIn(reverse('econotec:salida_marcar_retirada', kwargs={'pk': salida.pk}), html)

    def test_salida_desde_buscador_vuelve_a_la_busqueda(self):
        salida = self.crear_salida()
        self.client.force_login(self.asesora)
        volver = reverse('econotec:bienvenida') + '?q=' + salida.ingreso.codigo_equipo
        respuesta = self.client.post(
            reverse('econotec:salida_marcar_retirada', kwargs={'pk': salida.pk}),
            {'aplicar_bodegaje': '', 'next': volver},
        )
        self.assertRedirects(respuesta, volver, fetch_redirect_response=False)
        salida.refresh_from_db()
        self.assertIsNotNone(salida.fecha_retiro_real)
        self.assertEqual(salida.retiro_confirmado_por, self.asesora)
