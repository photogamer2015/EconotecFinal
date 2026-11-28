"""Crea el flujo de ejemplo (apagado, como borrador) para probarlo en el editor."""
from django.db import migrations


def crear(apps, schema_editor):
    from crm import flujo_ejemplo

    Flujo = apps.get_model("crm", "Flujo")
    if not Flujo.objects.filter(nombre=flujo_ejemplo.NOMBRE).exists():
        Flujo.objects.create(
            nombre=flujo_ejemplo.NOMBRE, activo=False, orden=1, datos=flujo_ejemplo.datos(),
            descripcion="Saludo y menú: Reparación, Cotización u Hablar con asesora.",
        )


class Migration(migrations.Migration):
    dependencies = [("crm", "0004_flujos")]
    operations = [migrations.RunPython(crear, migrations.RunPython.noop)]
