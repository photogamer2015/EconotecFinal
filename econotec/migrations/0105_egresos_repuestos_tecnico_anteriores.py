"""Pasa a caja los repuestos que los técnicos ya habían declarado al finalizar.

Desde 0104 cada repuesto del técnico genera solo su egreso «Repuestos». Aquí se
crean los de las finalizaciones anteriores, con la misma regla que
repuestos_equipo.sincronizar_egreso_tecnico.
"""
from decimal import Decimal

from django.db import migrations

SEDES_EQUIPOS = ('guayaquil', 'quito')
NOTA = 'Egreso generado automáticamente: repuesto que declaró el técnico al finalizar el equipo.'


def crear(apps, schema_editor):
    SalidaEquipo = apps.get_model('econotec', 'SalidaEquipo')
    Egreso = apps.get_model('econotec', 'Egreso')
    CategoriaEgreso = apps.get_model('econotec', 'CategoriaEgreso')

    salidas = (
        SalidaEquipo.objects.filter(uso_repuestos='si', costo_repuestos__gt=Decimal('0.00'))
        # Sin las que ya tienen su egreso (igual con el campo uno a uno de 0104 que con el de 0107).
        .exclude(pk__in=Egreso.objects.filter(salida_repuesto__isnull=False).values('salida_repuesto_id'))
        .select_related('ingreso')
    )
    if not salidas.exists():
        return
    categoria = CategoriaEgreso.objects.filter(nombre__iexact='repuestos').first()
    if categoria is None:
        categoria = CategoriaEgreso.objects.create(nombre='Repuestos', icono='🔧', color='#f0ad4e', orden=1)
    for salida in salidas:
        ingreso = salida.ingreso
        Egreso.objects.create(
            salida_repuesto=salida,
            fecha=salida.fecha_salida,
            sede=ingreso.sede if ingreso.sede in SEDES_EQUIPOS else 'general',
            categoria=categoria,
            concepto=(salida.detalle_repuestos or 'Repuesto')[:200],
            monto=salida.costo_repuestos,
            metodo=salida.forma_pago_repuestos or 'efectivo',
            ingreso_repuesto=ingreso,
            registrado_por_id=salida.tecnico_reparo_id,
            notas=NOTA,
        )


def quitar(apps, schema_editor):
    Egreso = apps.get_model('econotec', 'Egreso')
    Egreso.objects.filter(salida_repuesto__isnull=False).delete()


class Migration(migrations.Migration):

    dependencies = [
        ('econotec', '0104_egreso_salida_repuesto'),
    ]

    operations = [
        migrations.RunPython(crear, quitar),
    ]
