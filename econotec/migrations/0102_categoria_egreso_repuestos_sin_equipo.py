"""Nueva categoría de egreso: repuestos que no son de ningún equipo.

«Repuestos» quedó bloqueada en Seguimiento de pago (se registra al finalizar
el equipo). Los insumos sueltos del taller —tinta, almohadillas, etc.— no
tienen equipo, así que van en esta categoría aparte.

Se crea aquí para que aparezca en todas las instalaciones sin volver a correr
`setup_roles`.
"""
from django.db import migrations


NOMBRE = 'Repuestos sin equipo (tinta, almohadillas, etc.)'


def crear_categoria(apps, schema_editor):
    CategoriaEgreso = apps.get_model('econotec', 'CategoriaEgreso')
    CategoriaEgreso.objects.get_or_create(
        nombre=NOMBRE,
        defaults={
            'descripcion': (
                'Repuestos e insumos que no son de ningún equipo en particular: '
                'tinta, almohadillas, etc.'
            ),
            'icono': '🧴', 'color': '#f0ad4e', 'orden': 1, 'activo': True,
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
        ('econotec', '0101_salida_detalle_repuestos'),
    ]

    operations = [
        migrations.RunPython(crear_categoria, borrar_categoria),
    ]
