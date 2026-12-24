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

    def test_inicio_muestra_el_apartado_abierto_en_hoy(self):
        ingreso = self.crear_ingreso()
        respuesta = self.client.get(reverse('econotec:bienvenida'))
        self.assertContains(respuesta, 'Equipos trabajados hoy y ayer')
        self.assertContains(respuesta, 'id="actividad-dia-cuerpo">')
        # Se ve Hoy; Ayer aparece con su botón.
        self.assertContains(respuesta, 'id="ec-hoy">')
        self.assertContains(respuesta, 'id="ec-ayer" hidden')
        self.assertContains(respuesta, f'datetime="{self.ayer.isoformat()}"')
        self.assertContains(respuesta, ingreso.codigo_equipo)
        contenido = respuesta.content.decode()
        # El saludo y el buscador van primero; el apartado, después.
        self.assertLess(contenido.index('saludo-tiempo'), contenido.index('actividad-dia-btn'))


class AlertasInicioTodosLosRolesTests(ActividadEquiposDiaTests):
    """Las alertas del inicio se pueden ocultar y las ven todos los roles."""

    def crear_usuario(self, nombre, grupo):
        from django.contrib.auth.models import Group
        usuario = get_user_model().objects.create_user(username=nombre)
        usuario.groups.add(Group.objects.get_or_create(name=grupo)[0])
        return usuario

    def test_todos_los_roles_ven_el_aviso_de_inventario_y_repuestos(self):
        for nombre, grupo in (('tec', 'Tecnicos'), ('ase', 'Asesores'), ('caja', 'Asesora - Asistente de caja')):
            with self.subTest(grupo=grupo):
                self.client.force_login(self.crear_usuario(nombre, grupo))
                inicio = self.client.get(reverse('econotec:bienvenida')).content.decode()
                # Debajo del saludo y antes del buscador.
                self.assertLess(inicio.index('id="saludo-tiempo"'), inicio.index('id="inv-rep-abrir"'))
                self.assertLess(inicio.index('id="inv-rep-abrir"'), inicio.index('id="bg-form"'))
                self.assertIn('id="inv-rep-dialogo"', inicio)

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
                self.assertContains(inicio, 'id="ec-ventas-hoy">')
                self.assertContains(inicio, 'id="ec-ventas-ayer" hidden')
                self.assertContains(inicio, 'Total vendido<b>$30,00</b>')
                self.assertContains(inicio, '1 x Cargador')
                self.assertContains(inicio, 'Ventas hoy <b>1 · $30,00</b>')
                self.assertContains(inicio, 'A domicilio <b>1</b>')
                contenido = inicio.content.decode()
                # Va debajo del saludo y de «Equipos trabajados hoy y ayer».
                self.assertLess(contenido.index('saludo-tiempo'), contenido.index('actividad-dia-btn'))
                self.assertLess(contenido.index('actividad-dia-btn'), contenido.index('ventas-dia-btn'))


class EquiposEnOficinaSemanaTests(ActividadEquiposDiaTests):
    """Contador «Equipos en oficina esta semana» del inicio."""

    def crear_semana(self):
        self.lunes = self.hoy - timedelta(days=self.hoy.weekday())
        self.semana_pasada = self.lunes - timedelta(days=1)
        # Entra esta semana y sigue en la oficina.
        self.entro = self.crear_ingreso(fecha_ingreso=self.lunes)
        # A domicilio: no entra a la oficina.
        self.crear_ingreso(fecha_ingreso=self.hoy, a_domicilio='si')
        # De la semana pasada, sigue en la oficina.
        self.crear_ingreso(fecha_ingreso=self.semana_pasada)
        # De la semana pasada, salió hoy de la oficina.
        salio = self.crear_ingreso(fecha_ingreso=self.semana_pasada)
        self.crear_salida(
            salio, fecha_salida=self.semana_pasada, fecha_retiro_real=self.hoy,
            estado_reparacion='retirado',
        )
        # Salió la semana pasada: no cuenta esta semana.
        antes = self.crear_ingreso(fecha_ingreso=self.semana_pasada - timedelta(days=3))
        self.crear_salida(
            antes, fecha_salida=self.semana_pasada, fecha_retiro_real=self.semana_pasada,
            estado_reparacion='retirado',
        )
        # Finalizado en casa del cliente: no salió de la oficina.
        en_casa = self.crear_ingreso(fecha_ingreso=self.semana_pasada, a_domicilio='si')
        self.crear_salida(
            en_casa, fecha_retiro_real=self.hoy, estado_reparacion='retirado',
            finalizado_a_domicilio=True,
        )
        # Quito: entra esta semana y sigue en la oficina.
        self.crear_ingreso(fecha_ingreso=self.hoy, sede='quito')

    def test_cuenta_entraron_salieron_y_en_oficina_por_sede(self):
        from .views import movimiento_semana_oficina

        self.crear_semana()
        gye = movimiento_semana_oficina(self.hoy, ('guayaquil',))
        self.assertEqual((gye['entraron'], gye['salieron'], gye['en_oficina']), (1, 1, 2))
        self.assertEqual(gye['lunes'], self.lunes)
        self.assertEqual(len(gye['dias']), 7)
        self.assertEqual(gye['dias'][0]['entraron'], 1)
        self.assertEqual(gye['dias'][self.hoy.weekday()]['salieron'], 1)
        self.assertTrue(gye['dias'][self.hoy.weekday()]['es_hoy'])

        uio = movimiento_semana_oficina(self.hoy, ('quito',))
        self.assertEqual((uio['entraron'], uio['salieron'], uio['en_oficina']), (1, 0, 1))

        # «En oficina» es el mismo número de la pestaña «Equipos en oficina».
        lista = self.client.get(
            reverse('econotec:ingreso_lista'), {'sede': 'guayaquil', 'alcance': 'oficina'},
        )
        self.assertEqual(lista.context['total'], gye['en_oficina'])

    def test_se_reinicia_cada_lunes(self):
        from .views import movimiento_semana_oficina

        self.crear_semana()
        proxima = movimiento_semana_oficina(self.lunes + timedelta(days=7), ('guayaquil',))
        self.assertEqual((proxima['entraron'], proxima['salieron']), (0, 0))
        self.assertEqual(proxima['en_oficina'], 2)

    def test_admin_ve_ambas_sedes_y_los_demas_solo_la_suya(self):
        self.crear_semana()
        inicio = self.client.get(reverse('econotec:bienvenida'))
        self.assertContains(inicio, 'Equipos en oficina esta semana')
        self.assertContains(inicio, 'id="semana-oficina-cuerpo">')
        self.assertContains(inicio, 'Guayaquil y Quito')
        self.assertContains(inicio, 'Entraron <b>2</b>')
        self.assertContains(inicio, 'En oficina <b>3</b>')
        self.assertContains(inicio, '<strong>Quito:</strong> entraron 1 · salieron 0 · en oficina 1', html=True)
        contenido = inicio.content.decode()
        # Va debajo de «Ventas de producto hoy y ayer».
        self.assertLess(contenido.index('ventas-dia-btn'), contenido.index('semana-oficina-btn'))

        asesora = AlertasInicioTodosLosRolesTests.crear_usuario(self, 'asesora', 'Asesores')
        self.client.force_login(asesora)
        sesion = self.client.session
        sesion['sede_actual'] = 'quito'
        sesion.save()
        inicio = self.client.get(reverse('econotec:bienvenida'))
        self.assertEqual(inicio.status_code, 200)
        self.assertContains(inicio, 'Entraron <b>1</b>')
        self.assertContains(inicio, 'Salieron <b>0</b>')
        self.assertContains(inicio, 'En oficina <b>1</b>')
        self.assertNotContains(inicio, 'Guayaquil y Quito')
        self.assertNotContains(inicio, '<strong>Quito:</strong>')

    def test_asistente_de_caja_ve_ambas_sedes(self):
        from .permisos import GRUPO_ASISTENTE_CAJA

        self.crear_semana()
        caja = AlertasInicioTodosLosRolesTests.crear_usuario(self, 'caja', GRUPO_ASISTENTE_CAJA)
        self.client.force_login(caja)
        sesion = self.client.session
        sesion['sede_actual'] = 'quito'
        sesion.save()
        for ruta in ('econotec:bienvenida', 'econotec:semana_oficina'):
            with self.subTest(ruta=ruta):
                pagina = self.client.get(reverse(ruta))
                self.assertContains(pagina, 'Guayaquil y Quito')
                self.assertContains(pagina, 'Entraron <b>2</b>')
                self.assertContains(pagina, '<strong>Guayaquil:</strong>')
                self.assertContains(pagina, '<strong>Quito:</strong>')

    def test_cada_dia_trae_la_lista_que_cuadra_con_su_numero(self):
        from .views import movimiento_semana_oficina

        self.crear_semana()
        uio_hoy = IngresoEquipo.objects.get(sede='quito')
        salio = SalidaEquipo.objects.get(fecha_retiro_real=self.hoy, finalizado_a_domicilio=False).ingreso
        semana = movimiento_semana_oficina(self.hoy, ('guayaquil', 'quito'))
        for dia in semana['dias']:
            with self.subTest(dia=dia['fecha']):
                self.assertEqual(dia['entraron'], len(dia['lista_entraron']))
                self.assertEqual(dia['salieron'], len(dia['lista_salieron']))
        self.assertEqual(semana['entraron'], sum(len(d['lista_entraron']) for d in semana['dias']))
        self.assertEqual(semana['salieron'], sum(len(d['lista_salieron']) for d in semana['dias']))

        lunes = semana['dias'][0]
        self.assertIn(self.entro.pk, [i.pk for i in lunes['lista_entraron']])
        hoy = semana['dias'][self.hoy.weekday()]
        self.assertIn(uio_hoy.pk, [i.pk for i in hoy['lista_entraron']])
        # El a domicilio y el finalizado en casa del cliente no salen en la lista.
        self.assertNotIn('si', [i.a_domicilio for i in hoy['lista_entraron']])
        self.assertEqual([i.pk for i in hoy['lista_salieron']], [salio.pk])

    def test_solo_se_tocan_los_dias_vividos_con_movimiento(self):
        from .views import movimiento_semana_oficina

        self.crear_semana()
        # Un ingreso con fecha futura no hace tocable ese día.
        futuro = self.lunes + timedelta(days=6)
        if futuro > self.hoy:
            self.crear_ingreso(fecha_ingreso=futuro)
        semana = movimiento_semana_oficina(self.hoy, ('guayaquil', 'quito'))
        for dia in semana['dias']:
            with self.subTest(dia=dia['fecha']):
                con_movimiento = bool(dia['entraron'] or dia['salieron'])
                self.assertEqual(dia['tocable'], dia['fecha'] <= self.hoy and con_movimiento)
        self.assertTrue(semana['dias'][self.hoy.weekday()]['tocable'])

    def test_inicio_muestra_los_equipos_del_dia_al_tocarlo(self):
        self.crear_semana()
        salio = SalidaEquipo.objects.get(fecha_retiro_real=self.hoy, finalizado_a_domicilio=False).ingreso
        inicio = self.client.get(reverse('econotec:bienvenida'))
        n_hoy = self.hoy.weekday() + 1
        panel = f'id="sem-dia-panel-{n_hoy}" hidden'
        self.assertContains(inicio, panel)
        self.assertContains(inicio, f'data-sem-panel="sem-dia-panel-{n_hoy}"')
        contenido = inicio.content.decode()
        inicio_panel = contenido.index(panel)
        fin_panel = contenido.index('class="sem-pie"')
        trozo = contenido[inicio_panel:fin_panel]
        self.assertIn(salio.codigo_equipo, trozo)
        self.assertIn(reverse('econotec:ingreso_detalle', kwargs={'pk': salio.pk}), trozo)
        self.assertIn('María Loor', trozo)
        self.assertIn('Guayaquil', trozo)
        self.assertIn('Quito', trozo)
        # Los días sin movimiento no tienen panel ni se pueden tocar.
        for i, dia in enumerate(inicio.context['semana_oficina']['dias'], start=1):
            if not dia['tocable']:
                self.assertNotIn(f'id="sem-dia-panel-{i}"', contenido)

    def test_lunes_de_semana_elige_la_semana_pedida(self):
        from .views import lunes_de_semana

        lunes = self.hoy - timedelta(days=self.hoy.weekday())
        self.assertEqual(lunes_de_semana(self.hoy, ''), lunes)
        self.assertEqual(lunes_de_semana(self.hoy, 'basura'), lunes)
        # Cualquier día de la semana lleva a su lunes.
        miercoles_pasado = lunes - timedelta(days=5)
        self.assertEqual(lunes_de_semana(self.hoy, miercoles_pasado.isoformat()), lunes - timedelta(days=7))
        # Nunca pasa de la semana actual.
        self.assertEqual(lunes_de_semana(self.hoy, (lunes + timedelta(days=21)).isoformat()), lunes)

    def test_semana_pasada_cuenta_su_movimiento_y_en_oficina_es_el_de_hoy(self):
        from .views import movimiento_semana_oficina

        self.crear_semana()
        lunes_pasado = self.lunes - timedelta(days=7)
        pasada = movimiento_semana_oficina(self.hoy, ('guayaquil',), lunes_pasado)
        # Entraron la semana pasada: 3 (el a domicilio no cuenta). Salió 1.
        self.assertEqual((pasada['entraron'], pasada['salieron']), (3, 1))
        self.assertEqual(pasada['en_oficina'], 2)
        self.assertEqual(pasada['lunes'], lunes_pasado)
        self.assertFalse(pasada['es_actual'])
        self.assertTrue(pasada['es_pasada'])
        self.assertEqual(pasada['anterior'], lunes_pasado - timedelta(days=7))
        self.assertEqual(pasada['siguiente'], self.lunes)
        self.assertFalse(any(d['es_hoy'] or d['futuro'] for d in pasada['dias']))
        actual = movimiento_semana_oficina(self.hoy, ('guayaquil',))
        self.assertTrue(actual['es_actual'])
        self.assertIsNone(actual['siguiente'])

    def test_flechas_cambian_de_semana(self):
        self.crear_semana()
        lunes_pasado = self.lunes - timedelta(days=7)
        inicio = self.client.get(reverse('econotec:bienvenida'))
        self.assertContains(inicio, f'data-sem-semana="{lunes_pasado.isoformat()}"')
        self.assertContains(inicio, 'aria-disabled="true" title="Ya estás en la semana actual"')

        # La vista parcial devuelve solo el apartado, ya abierto.
        parcial = self.client.get(reverse('econotec:semana_oficina'), {'semana': lunes_pasado.isoformat()})
        self.assertEqual(parcial.status_code, 200)
        self.assertContains(parcial, 'id="semana-oficina"')
        self.assertNotContains(parcial, '<html')
        self.assertContains(parcial, 'Equipos en oficina · semana pasada')
        self.assertContains(parcial, 'id="semana-oficina-cuerpo">')
        self.assertContains(parcial, 'En oficina hoy <b>3</b>')
        self.assertContains(parcial, 'Volver a esta semana')
        self.assertContains(parcial, f'data-sem-semana="{self.lunes.isoformat()}"')

        # El enlace normal (sin JavaScript) abre el inicio en esa semana.
        inicio = self.client.get(reverse('econotec:bienvenida'), {'semana': lunes_pasado.isoformat()})
        self.assertEqual(inicio.context['semana_oficina']['lunes'], lunes_pasado)
        self.assertContains(inicio, 'id="semana-oficina-cuerpo">')

    def test_semana_oficina_pide_iniciar_sesion(self):
        self.client.logout()
        respuesta = self.client.get(reverse('econotec:semana_oficina'))
        self.assertEqual(respuesta.status_code, 302)

    def test_rango_de_fechas_ordena_y_recorta(self):
        from .views import MAX_DIAS_RANGO_OFICINA, rango_de_fechas

        hoy = self.hoy
        self.assertIsNone(rango_de_fechas(hoy, '', hoy.isoformat()))
        self.assertIsNone(rango_de_fechas(hoy, 'basura', hoy.isoformat()))
        diez = hoy - timedelta(days=10)
        self.assertEqual(rango_de_fechas(hoy, diez.isoformat(), hoy.isoformat()), (diez, hoy, False))
        # Al revés se ordena; el futuro no pasa de hoy.
        self.assertEqual(rango_de_fechas(hoy, hoy.isoformat(), diez.isoformat()), (diez, hoy, False))
        manana = hoy + timedelta(days=5)
        self.assertEqual(rango_de_fechas(hoy, diez.isoformat(), manana.isoformat()), (diez, hoy, False))
        # Un rango muy largo se queda con los últimos días.
        lejos = hoy - timedelta(days=400)
        desde, hasta, recortado = rango_de_fechas(hoy, lejos.isoformat(), hoy.isoformat())
        self.assertTrue(recortado)
        self.assertEqual(hasta, hoy)
        self.assertEqual((hasta - desde).days + 1, MAX_DIAS_RANGO_OFICINA)

    def test_rango_cuenta_todos_sus_dias(self):
        from .views import movimiento_semana_oficina

        self.crear_semana()
        # De hace 10 días hasta hoy: incluye la semana pasada y esta.
        desde = self.hoy - timedelta(days=10)
        rango = movimiento_semana_oficina(self.hoy, ('guayaquil',), rango=(desde, self.hoy, False))
        self.assertTrue(rango['es_rango'])
        self.assertFalse(rango['es_actual'])
        self.assertEqual(len(rango['dias']), 11)
        self.assertEqual(rango['dias'][0]['fecha'], desde)
        self.assertEqual(rango['dias'][-1]['fecha'], self.hoy)
        # Esta semana (1 entró, 1 salió) más la semana pasada dentro del rango.
        pasada = movimiento_semana_oficina(self.hoy, ('guayaquil',), self.lunes - timedelta(days=7))
        actual = movimiento_semana_oficina(self.hoy, ('guayaquil',))
        esperado_entraron = sum(
            d['entraron'] for d in pasada['dias'] + actual['dias'] if desde <= d['fecha'] <= self.hoy
        )
        self.assertEqual(rango['entraron'], esperado_entraron)
        self.assertEqual(rango['entraron'], sum(d['entraron'] for d in rango['dias']))
        self.assertEqual(rango['en_oficina'], actual['en_oficina'])

    def test_calendario_en_el_inicio_y_en_la_vista_parcial(self):
        self.crear_semana()
        inicio = self.client.get(reverse('econotec:bienvenida'))
        self.assertContains(inicio, 'data-sem-rango')
        self.assertContains(inicio, f'name="hasta" value="{self.hoy.isoformat()}" max="{self.hoy.isoformat()}"')

        desde = self.hoy - timedelta(days=10)
        parcial = self.client.get(
            reverse('econotec:semana_oficina'),
            {'desde': desde.isoformat(), 'hasta': self.hoy.isoformat()},
        )
        self.assertEqual(parcial.status_code, 200)
        self.assertContains(parcial, f'Equipos en oficina · del {desde:%d/%m} al {self.hoy:%d/%m}')
        self.assertContains(parcial, '(11 días)')
        self.assertContains(parcial, 'Ingresados en esas fechas')
        self.assertContains(parcial, 'Volver a esta semana')
        self.assertNotContains(parcial, 'Semana anterior')
        self.assertContains(parcial, f'name="desde" value="{desde.isoformat()}"')

        # Sin JavaScript, el formulario abre el inicio con el rango.
        inicio = self.client.get(
            reverse('econotec:bienvenida'), {'desde': desde.isoformat(), 'hasta': self.hoy.isoformat()},
        )
        self.assertTrue(inicio.context['semana_oficina']['es_rango'])
        self.assertContains(inicio, 'id="semana-oficina-cuerpo">')
