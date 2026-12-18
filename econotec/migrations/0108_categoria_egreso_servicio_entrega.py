"""Nueva categoría de egreso: «Servicio de entrega».

Para registrar en Seguimiento de pago lo que se paga por envíos y entregas
de equipos. Se crea aquí para que aparezca en todas las instalaciones sin
volver a correr `setup_roles`. Va justo antes de «Otros».
"""
from django.db import migrations


NOMBRE = 'Servicio de entrega'


def crear_categoria(apps, schema_editor):
    CategoriaEgreso = apps.get_model('econotec', 'CategoriaEgreso')
    CategoriaEgreso.objects.get_or_create(
        nombre=NOMBRE,
        defaults={
            'descripcion': 'Pagos por envíos y entregas de equipos.',
            'icono': '🚚', 'color': '#2e7d32', 'orden': 8, 'activo': True,
        },
    )


def borrar_categoria(apps, schema_editor):
    CategoriaEgreso = apps.get_model('econotec', 'CategoriaEgreso')
    # Solo se elimina si nadie la usó: los egresos registrados mandan.
    categoria = CategoriaEgreso.objects.filter(nombre=NOMBRE).first()
    if categoria and not categoria.egresos.exists():
        categoria.delete()


class Migration(migrations.Migration):

    dependencies = [
        ('econotec', '0107_repuestos_tecnico_adicionales'),
    ]

    operations = [
        migrations.RunPython(crear_categoria, borrar_categoria),
    ]
