"""Chatarrizar desde Editar equipo, sin esperar el bodegaje."""
from datetime import date, timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import TestCase
from django.urls import reverse

from .models import Abono, BitacoraTecnico, Cliente, IngresoEquipo, SalidaEquipo
from .permisos import GRUPO_ASISTENTE_CAJA
from .reacondicionado import equipos_en_chatarrizacion


class ChatarrizarDirectoTests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.admin = User.objects.create_superuser(username='RootAdmin', email='a@example.com', password='x')
        self.tecnico = self.usuario('tecnico', 'Tecnicos')
        self.asistente = self.usuario('caja', GRUPO_ASISTENTE_CAJA)
        self.asesora = self.usuario('asesora', 'Asesores')
        self.cliente = Cliente.objects.create(cedula='0912345678', nombres='María Loor')
        self.client.force_login(self.admin)

    def usuario(self, nombre, grupo):
        usuario = get_user_model().objects.create_user(username=nombre)
        usuario.groups.add(Group.objects.get_or_create(name=grupo)[0])
        return usuario

    def ingreso(self, **extra):
        datos = {
            'sede': 'guayaquil', 'fecha_ingreso': date.today(), 'cliente': self.cliente,
            'tipo_equipo': 'laptop', 'marca': 'HP', 'modelo_serie': 'Pavilion',
            'problema_reportado': 'No enciende', 'valor_acordado': Decimal('20.00'),
        }
        datos.update(extra)
        return IngresoEquipo.objects.create(**datos)

    def finalizar(self, ingreso, estado='pendiente_retiro', **extra):
        return SalidaEquipo.objects.create(
            ingreso=ingreso, fecha_salida=date.today(), estado_reparacion=estado,
            metodo_pago_final='sin_pago', registrado_por=self.admin, **extra,
        )

    def chatarrizar(self, ingreso):
        return self.client.post(reverse('econotec:ingreso_chatarrizar_directo', args=[ingreso.pk]))

    def comprobar(self, ingreso, diferencia):
        ingreso = IngresoEquipo.objects.get(pk=ingreso.pk)
        self.assertEqual(ingreso.salida.estado_reparacion, 'chatarrerizacion')
        self.assertEqual(ingreso.salida.fecha_retiro_real, date.today())
        self.assertEqual(ingreso.diferencia, Decimal(diferencia))
        self.assertEqual(ingreso.bodegaje_pendiente, Decimal('0.00'))
        self.assertIn(ingreso.pk, [f['ingreso'].pk for f in equipos_en_chatarrizacion()])
        return ingreso

    def test_solo_admin_tecnico_y_asistente_de_caja(self):
        for usuario, puede in (
            (self.admin, True), (self.tecnico, True), (self.asistente, True), (self.asesora, False),
        ):
            with self.subTest(usuario=usuario.username):
                ingreso = self.ingreso()
                self.client.force_login(usuario)
                editar = self.client.get(reverse('econotec:ingreso_editar', args=[ingreso.pk]))
                self.assertEqual('id="chatarrizar-form"' in editar.content.decode(), puede)
                self.chatarrizar(ingreso)
                self.assertEqual(SalidaEquipo.objects.filter(ingreso=ingreso).exists(), puede)

    def test_no_acepta_get(self):
        ingreso = self.ingreso()
        url = reverse('econotec:ingreso_chatarrizar_directo', args=[ingreso.pk])
        self.assertEqual(self.client.get(url).status_code, 405)
        self.assertFalse(SalidaEquipo.objects.exists())

    def test_sin_finalizar_queda_en_cero_en_cualquier_estado(self):
        for estado in ('ingresado', 'en_reparacion', 'garantia', 'cortesia'):
            with self.subTest(estado=estado):
                ingreso = self.ingreso(estado=estado)
                self.chatarrizar(ingreso)
                self.comprobar(ingreso, '0.00')
        self.assertEqual(BitacoraTecnico.objects.filter(texto__contains='chatarrización').count(), 4)

    def test_anticipo_a_favor_y_domicilio_se_cobra(self):
        con_anticipo = self.ingreso(abono_anticipo=Decimal('5.00'), anticipo_metodo='efectivo')
        self.chatarrizar(con_anticipo)
        self.comprobar(con_anticipo, '-5.00')
        a_domicilio = self.ingreso(a_domicilio='si', valor_domicilio=Decimal('10.00'))
        self.chatarrizar(a_domicilio)
        self.comprobar(a_domicilio, '10.00')

    def test_finalizado_sin_bodegaje_con_deuda_queda_en_cero(self):
        ingreso = self.ingreso()
        self.finalizar(
            ingreso, aplica_valor_acordado_adicional='si', valor_acordado_adicional=Decimal('5.00'),
        )
        editar = self.client.get(reverse('econotec:ingreso_editar', args=[ingreso.pk]))
        self.assertContains(editar, 'id="btn-chatarrizar"')
        self.chatarrizar(ingreso)
        self.comprobar(ingreso, '0.00')

    def test_finalizado_y_pagado_conserva_su_cobro(self):
        ingreso = self.ingreso()
        self.finalizar(ingreso)
        Abono.objects.create(ingreso=ingreso, monto=Decimal('20.00'), metodo='efectivo', fecha=date.today())
        self.chatarrizar(ingreso)
        ingreso = self.comprobar(ingreso, '0.00')
        self.assertEqual(ingreso.valor_acordado, Decimal('20.00'))

    def test_finalizado_sin_reparar_no_revive_el_valor_acordado(self):
        for estado in ('no_reparable', 'cliente_no_acepta'):
            with self.subTest(estado=estado):
                ingreso = self.ingreso()
                self.finalizar(ingreso, estado)
                self.chatarrizar(ingreso)
                self.comprobar(ingreso, '0.00')

    def test_donado_y_comprado_conservan_estado_y_valor(self):
        for estado in ('donado', 'equipo_a_comprar'):
            with self.subTest(estado=estado):
                ingreso = self.ingreso(estado=estado)
                valor = ingreso.valor_acordado
                self.chatarrizar(ingreso)
                ingreso.refresh_from_db()
                self.assertEqual((ingreso.estado, ingreso.valor_acordado), (estado, valor))
                self.assertEqual(ingreso.fecha_chatarrizacion, date.today())
                self.assertFalse(SalidaEquipo.objects.filter(ingreso=ingreso).exists())

    def test_no_se_chatarriza_lo_que_ya_salio(self):
        ingreso = self.ingreso()
        ayer = date.today() - timedelta(days=1)
        self.finalizar(ingreso, 'retirado', fecha_retiro_real=ayer)
        self.chatarrizar(ingreso)
        salida = SalidaEquipo.objects.get(ingreso=ingreso)
        self.assertEqual((salida.estado_reparacion, salida.fecha_retiro_real), ('retirado', ayer))

    def test_la_hoja_dice_chatarrizado(self):
        ingreso = self.ingreso()
        self.chatarrizar(ingreso)
        hoja = self.client.get(reverse('econotec:ingreso_detalle', args=[ingreso.pk]))
        self.assertContains(hoja, '<strong>Equipo chatarrizado</strong>', html=True)
        self.assertContains(hoja, '<div class="estado-equipo-valor">Chatarrizado</div>', html=True)
        self.assertNotContains(hoja, 'retirado por el cliente')
        self.assertNotContains(hoja, 'Salió de la oficina')
        editar = self.client.get(reverse('econotec:ingreso_editar', args=[ingreso.pk]), follow=True)
        self.assertContains(editar, 'Este equipo fue chatarrizado. La hoja de ingreso')

        # El que sí retiró el cliente sigue igual.
        retirado = self.ingreso()
        self.finalizar(retirado, 'retirado', fecha_retiro_real=date.today())
        hoja = self.client.get(reverse('econotec:ingreso_detalle', args=[retirado.pk]))
        self.assertContains(hoja, '<strong>Equipo retirado por el cliente</strong>', html=True)
        self.assertContains(hoja, 'Salió de la oficina')
        self.assertNotContains(hoja, 'hatarrizado')
