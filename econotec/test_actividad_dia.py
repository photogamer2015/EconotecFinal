"""Apartado «Equipos trabajados hoy y ayer» del inicio."""
from datetime import date, timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from .models import Cliente, IngresoEquipo, SalidaEquipo
from .views import actividad_equipos_del_dia


class ActividadEquiposDiaTests(TestCase):
    def setUp(self):
        self.admin = get_user_model().objects.create_superuser(
            username='RootAdmin', email='admin@example.com', password='adminpass123',
        )
        self.cliente = Cliente.objects.create(cedula='0912345678', nombres='María Loor')
        self.hoy = date.today()
        self.ayer = self.hoy - timedelta(days=1)
        self.client.force_login(self.admin)

    def crear_ingreso(self, **extra):
        datos = {
            'sede': 'guayaquil', 'fecha_ingreso': self.hoy, 'cliente': self.cliente,
            'tipo_equipo': 'laptop', 'marca': 'HP', 'modelo_serie': 'Pavilion',
            'problema_reportado': 'No enciende', 'valor_acordado': Decimal('50.00'),
        }
        datos.update(extra)
        return IngresoEquipo.objects.create(**datos)

    def crear_salida(self, ingreso, **extra):
        datos = {
            'ingreso': ingreso, 'fecha_salida': self.hoy, 'estado_reparacion': 'pendiente_retiro',
            'valor_final_cobrado': Decimal('0.00'), 'metodo_pago_final': 'sin_pago',
            'registrado_por': self.admin,
        }
        datos.update(extra)
        return SalidaEquipo.objects.create(**datos)

    def test_separa_hoy_y_ayer_por_tipo_de_movimiento(self):
        ingresado_hoy = self.crear_ingreso()
        ingresado_ayer = self.crear_ingreso(fecha_ingreso=self.ayer)
        repuesto = self.crear_ingreso(
            fecha_ingreso=self.hoy - timedelta(days=9),
            estado='en_reparacion', subestado_reparacion='espera_repuesto',
        )
        cambio_ayer = self.crear_ingreso(
            fecha_ingreso=self.hoy - timedelta(days=9),
            estado='en_reparacion', subestado_reparacion='espera_cliente',
        )
        IngresoEquipo.objects.filter(pk=cambio_ayer.pk).update(fecha_alerta_reparacion=self.ayer)
        finalizado = self.crear_ingreso(fecha_ingreso=self.hoy - timedelta(days=5))
        self.crear_salida(finalizado)
        retirado = self.crear_ingreso(fecha_ingreso=self.hoy - timedelta(days=8))
        self.crear_salida(retirado, fecha_salida=self.hoy - timedelta(days=3), fecha_retiro_real=self.hoy)
        donado = self.crear_ingreso(estado='donado')

        hoy = actividad_equipos_del_dia(self.hoy)
        ayer = actividad_equipos_del_dia(self.ayer)

        self.assertEqual([i.pk for i in hoy['ingresados']], [ingresado_hoy.pk])
        self.assertNotIn(donado.pk, [i.pk for i in hoy['ingresados']])
        self.assertEqual([i.pk for i in hoy['actualizados']], [repuesto.pk])
        self.assertEqual([s.ingreso_id for s in hoy['finalizados']], [finalizado.pk])
        self.assertEqual([s.ingreso_id for s in hoy['fuera_oficina']], [retirado.pk])

        self.assertEqual([i.pk for i in ayer['ingresados']], [ingresado_ayer.pk])
        self.assertEqual([i.pk for i in ayer['actualizados']], [cambio_ayer.pk])
        self.assertEqual(ayer['finalizados'], [])
        self.assertEqual(ayer['fuera_oficina'], [])

    def test_inicio_muestra_el_apartado_plegado(self):
        ingreso = self.crear_ingreso()
        respuesta = self.client.get(reverse('econotec:bienvenida'))
        self.assertContains(respuesta, 'Equipos trabajados hoy y ayer')
        self.assertContains(respuesta, 'id="actividad-dia-cuerpo" hidden')
        self.assertContains(respuesta, self.ayer.strftime('%d/%m/%Y'))
        self.assertContains(respuesta, ingreso.codigo_equipo)
        contenido = respuesta.content.decode()
        self.assertLess(contenido.index('actividad-dia-btn'), contenido.index('saludo-tiempo'))
