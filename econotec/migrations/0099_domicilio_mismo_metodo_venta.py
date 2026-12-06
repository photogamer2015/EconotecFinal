from decimal import Decimal, ROUND_HALF_UP

from django.db import migrations


def domicilio_con_metodo_de_la_venta(apps, schema_editor):
    """Las ventas a domicilio ya guardadas pasan el domicilio al método de la venta.

    El total cobrado no cambia: solo el método (y banco, app o partes) con que
    figura el domicilio. Si la venta es mixta, el domicilio se reparte entre las
    dos partes en proporción a lo que pagó cada una.
    """
    IngresoEquipo = apps.get_model('econotec', 'IngresoEquipo')
    ventas = IngresoEquipo.objects.filter(sede='ventas', domicilio_cobrado__gt=0)
    for venta in ventas.iterator():
        valor = venta.domicilio_cobrado
        metodo = venta.anticipo_metodo or 'efectivo'
        venta.domicilio_metodo = metodo
        venta.domicilio_banco = ''
        venta.domicilio_banco_otro = ''
        venta.domicilio_tarjeta_app = ''
        venta.domicilio_comprobante_url = ''
        venta.domicilio_monto_1 = None
        venta.domicilio_metodo_1 = ''
        venta.domicilio_banco_1 = ''
        venta.domicilio_monto_2 = None
        venta.domicilio_metodo_2 = ''
        venta.domicilio_banco_2 = ''
        if metodo == 'mixto':
            parte_1 = venta.anticipo_monto_1 or Decimal('0.00')
            parte_2 = venta.anticipo_monto_2 or Decimal('0.00')
            total = parte_1 + parte_2
            domicilio_1 = (
                (valor * parte_1 / total).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
                if total else valor
            )
            venta.domicilio_monto_1 = domicilio_1
            venta.domicilio_metodo_1 = venta.anticipo_metodo_1 or ''
            venta.domicilio_banco_1 = venta.anticipo_banco_1 or ''
            venta.domicilio_monto_2 = valor - domicilio_1
            venta.domicilio_metodo_2 = venta.anticipo_metodo_2 or ''
            venta.domicilio_banco_2 = venta.anticipo_banco_2 or ''
        else:
            venta.domicilio_banco = venta.anticipo_banco or ''
            venta.domicilio_banco_otro = venta.anticipo_banco_otro or ''
            venta.domicilio_tarjeta_app = venta.anticipo_tarjeta_app or ''
            venta.domicilio_comprobante_url = venta.anticipo_comprobante_url or ''
        venta.save(update_fields=[
            'domicilio_metodo', 'domicilio_banco', 'domicilio_banco_otro',
            'domicilio_tarjeta_app', 'domicilio_comprobante_url',
            'domicilio_monto_1', 'domicilio_metodo_1', 'domicilio_banco_1',
            'domicilio_monto_2', 'domicilio_metodo_2', 'domicilio_banco_2',
        ])


class Migration(migrations.Migration):

    dependencies = [
        ('econotec', '0098_venta_domicilio'),
    ]

    operations = [
        migrations.RunPython(domicilio_con_metodo_de_la_venta, migrations.RunPython.noop),
    ]
