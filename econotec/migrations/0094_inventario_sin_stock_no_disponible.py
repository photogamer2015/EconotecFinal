from django.db import migrations


def marcar_sin_stock_no_disponible(apps, schema_editor):
    """Los productos que ya estaban en 0 unidades pasan a «No disponible»
    (causa Agotado), igual que hace ahora el modelo al guardar."""
    InventarioItem = apps.get_model('econotec', 'InventarioItem')
    InventarioItem.objects.filter(cantidad=0, estado='disponible').update(
        estado='no_disponible',
        causa_no_disponible='agotado',
    )
    InventarioItem.objects.filter(cantidad=0, estado='no_disponible', causa_no_disponible='').update(
        causa_no_disponible='agotado',
    )


class Migration(migrations.Migration):

    dependencies = [
        ('econotec', '0093_egreso_oficina'),
    ]

    operations = [
        migrations.RunPython(marcar_sin_stock_no_disponible, migrations.RunPython.noop),
    ]
