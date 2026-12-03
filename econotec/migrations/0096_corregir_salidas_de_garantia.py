from django.db import migrations
from django.db.models import Q


def corregir_salidas_de_garantia(apps, schema_editor):
    """Equipos de garantía cuya salida quedó como reparado (pendiente de
    retiro o retirado) por la hoja del técnico, la salida automática al editar
    el ingreso o la confirmación desde un abono: pasan a «Garantía finalizada»,
    como si se hubieran registrado desde Salidas. No cambia dinero ni fechas."""
    SalidaEquipo = apps.get_model('econotec', 'SalidaEquipo')
    IngresoEquipo = apps.get_model('econotec', 'IngresoEquipo')
    es_garantia = (
        Q(ingreso__equipo_garantia__isnull=False)
        | (Q(ingreso__equipo_garantia_manual__isnull=False) & ~Q(ingreso__equipo_garantia_manual__regex=r'^\s*$'))
    )
    salidas = SalidaEquipo.objects.filter(
        es_garantia,
        estado_reparacion__in=('pendiente_retiro', 'retirado'),
    )
    ingresos_ids = list(salidas.values_list('ingreso_id', flat=True))
    salidas.update(estado_reparacion='garantia')
    IngresoEquipo.objects.filter(pk__in=ingresos_ids).update(estado='garantia')


class Migration(migrations.Migration):

    dependencies = [
        ('econotec', '0095_subestado_revision_sin_repuesto'),
    ]

    operations = [
        migrations.RunPython(
            corregir_salidas_de_garantia,
            reverse_code=migrations.RunPython.noop,
        ),
    ]
