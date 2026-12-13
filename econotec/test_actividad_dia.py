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
        # El saludo y el buscador van primero; el apartado plegable, después.
        self.assertLess(contenido.index('saludo-tiempo'), contenido.index('actividad-dia-btn'))


class AlertasInicioTodosLosRolesTests(ActividadEquiposDiaTests):
    """Las alertas del inicio se pueden ocultar y las ven todos los roles."""

    def crear_usuario(self, nombre, grupo):
        from django.contrib.auth.models import Group
        usuario = get_user_model().objects.create_user(username=nombre)
        usuario.groups.add(Group.objects.get_or_create(name=grupo)[0])
        return usuario

    def test_todos_los_roles_ven_las_alertas_y_hoy_ayer_con_boton_ocultar(self):
        from .permisos import GRUPO_ASISTENTE_CAJA

        demorado = self.crear_ingreso(fecha_ingreso=self.hoy - timedelta(days=9))
        reparacion = self.crear_ingreso(
            fecha_ingreso=self.hoy - timedelta(days=20),
            estado='en_reparacion', subestado_reparacion='espera_repuesto',
        )
        IngresoEquipo.objects.filter(pk=reparacion.pk).update(
            fecha_alerta_reparacion=self.hoy - timedelta(days=12),
        )
        bodegaje = self.crear_ingreso(fecha_ingreso=self.hoy - timedelta(days=30))
        self.crear_salida(bodegaje, fecha_salida=self.hoy - timedelta(days=15))

        usuarios = [
            self.admin,
            self.crear_usuario('tecnico', 'Tecnicos'),
            self.crear_usuario('asesora', 'Asesores'),
            self.crear_usuario('caja', GRUPO_ASISTENTE_CAJA),
        ]
        for usuario in usuarios:
            with self.subTest(usuario=usuario.username):
                self.client.force_login(usuario)
                inicio = self.client.get(reverse('econotec:bienvenida'))
                self.assertEqual(inicio.status_code, 200)
                self.assertContains(inicio, 'Equipos trabajados hoy y ayer')
                for codigo in (demorado.codigo_equipo, reparacion.codigo_equipo, bodegaje.codigo_equipo):
                    self.assertContains(inicio, codigo)
                # Las alertas salen ocultas: solo el título y «Ver equipos».
                self.assertContains(inicio, 'id="alerta-demora-body" hidden')
                self.assertContains(inicio, 'id="alerta-reparacion-admin-body" hidden')
                self.assertContains(inicio, 'id="alerta-bodegaje-body" style="display: none"')
                self.assertContains(inicio, '<span class="toggle-label">Ver equipos</span>', count=3)

    def test_hoy_y_ayer_se_reinician_solos_al_pasar_los_dias(self):
        import datetime
        from unittest import mock

        ingresado_hoy = self.crear_ingreso()
        finalizado_hoy = self.crear_ingreso(fecha_ingreso=self.hoy - timedelta(days=3))
        self.crear_salida(finalizado_hoy)

        def inicio_el_dia(dia):
            class Fecha(datetime.date):
                @classmethod
                def today(cls):
                    return dia
            with mock.patch('econotec.views.date', Fecha):
                return self.client.get(reverse('econotec:bienvenida')).context

        hoy = inicio_el_dia(self.hoy)
        self.assertEqual([i.pk for i in hoy['actividad_hoy']['ingresados']], [ingresado_hoy.pk])
        self.assertEqual([s.ingreso_id for s in hoy['actividad_hoy']['finalizados']], [finalizado_hoy.pk])

        # Mañana: lo de hoy pasa a «Ayer» y «Hoy» empieza en cero.
        manana = inicio_el_dia(self.hoy + timedelta(days=1))
        self.assertEqual(manana['actividad_hoy']['total'], 0)
        self.assertEqual(manana['actividad_ayer']['fecha'], self.hoy)
        self.assertEqual([i.pk for i in manana['actividad_ayer']['ingresados']], [ingresado_hoy.pk])
        self.assertEqual([s.ingreso_id for s in manana['actividad_ayer']['finalizados']], [finalizado_hoy.pk])

        # Pasado mañana ya no aparece en ninguno de los dos días.
        pasado = inicio_el_dia(self.hoy + timedelta(days=2))
        self.assertEqual(pasado['actividad_hoy']['total'], 0)
        self.assertEqual(pasado['actividad_ayer']['total'], 0)


class VentasProductoDiaTests(ActividadEquiposDiaTests):
    """Apartado «Ventas de producto hoy y ayer» del inicio."""

    def crear_venta(self, linea='producto', **extra):
        from .models import InventarioItem, VentaInventarioItem
        datos = {
            'sede': 'ventas', 'fecha_ingreso': self.hoy, 'cliente': self.cliente,
            'tipo_equipo': 'otro', 'marca': 'N/A', 'modelo_serie': 'N/A',
            'problema_reportado': '', 'valor_acordado': Decimal('10.00'),
            'abono_anticipo': Decimal('10.00'), 'estado': 'entregado', 'a_domicilio': 'no',
            'valor_domicilio': Decimal('0.00'),
        }
        datos.update(extra)
        venta = IngresoEquipo.objects.create(**datos)
        item = InventarioItem.objects.create(
            sede='guayaquil', categoria='otros', tipo='otro', linea=linea,
            producto=f'Cargador {venta.pk}', marca='HP', modelo='Azul',
            cantidad=5, costo=Decimal('10.00'), ubicacion='guayaquil_norte',
        )
        VentaInventarioItem.objects.create(venta=venta, inventario_item=item, cantidad=1)
        return venta

    def test_separa_hoy_ayer_completas_parciales_y_domicilio(self):
        from .views import actividad_ventas_del_dia

        completa = self.crear_venta()
        parcial = self.crear_venta(abono_anticipo=Decimal('4.00'))
        domicilio = self.crear_venta(
            a_domicilio='si', valor_domicilio=Decimal('20.00'), domicilio_cobrado=Decimal('20.00'),
        )
        de_ayer = self.crear_venta(fecha_ingreso=self.ayer)
        reacondicionado = self.crear_venta(linea='reacondicionado')
        reparacion = self.crear_ingreso()

        hoy = actividad_ventas_del_dia(self.hoy)
        ayer = actividad_ventas_del_dia(self.ayer)

        pks = lambda lista: sorted(v.pk for v in lista)
        self.assertEqual(pks(hoy['ventas']), sorted([completa.pk, parcial.pk, domicilio.pk]))
        self.assertNotIn(reacondicionado.pk, pks(hoy['ventas']))
        self.assertNotIn(reparacion.pk, pks(hoy['ventas']))
        self.assertEqual(pks(hoy['completas']), sorted([completa.pk, domicilio.pk]))
        self.assertEqual(pks(hoy['parciales']), [parcial.pk])
        self.assertEqual(pks(hoy['a_domicilio']), [domicilio.pk])
        self.assertEqual(hoy['valor_total'], Decimal('50.00'))
        self.assertEqual(pks(ayer['ventas']), [de_ayer.pk])

    def test_todos_los_roles_ven_el_apartado_plegado(self):
        from .permisos import GRUPO_ASISTENTE_CAJA

        venta = self.crear_venta(
            a_domicilio='si', valor_domicilio=Decimal('20.00'), domicilio_cobrado=Decimal('20.00'),
        )
        usuarios = [
            self.admin,
            AlertasInicioTodosLosRolesTests.crear_usuario(self, 'tecnico', 'Tecnicos'),
            AlertasInicioTodosLosRolesTests.crear_usuario(self, 'asesora', 'Asesores'),
            AlertasInicioTodosLosRolesTests.crear_usuario(self, 'caja', GRUPO_ASISTENTE_CAJA),
        ]
        for usuario in usuarios:
            with self.subTest(usuario=usuario.username):
                self.client.force_login(usuario)
                inicio = self.client.get(reverse('econotec:bienvenida'))
                self.assertEqual(inicio.status_code, 200)
                self.assertContains(inicio, 'Ventas de producto hoy y ayer')
                self.assertContains(inicio, 'id="ventas-dia-cuerpo" hidden')
                self.assertContains(inicio, venta.codigo_equipo)
                self.assertContains(inicio, '1 x Cargador')
                self.assertContains(inicio, 'Ventas hoy <b>1</b>')
                self.assertContains(inicio, 'A domicilio <b>1</b>')
                contenido = inicio.content.decode()
                # Va debajo del saludo y de «Equipos trabajados hoy y ayer».
                self.assertLess(contenido.index('saludo-tiempo'), contenido.index('actividad-dia-btn'))
                self.assertLess(contenido.index('actividad-dia-btn'), contenido.index('ventas-dia-btn'))
