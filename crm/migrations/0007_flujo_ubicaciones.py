"""Flujo de ejemplo «Ubicaciones» (borrador): si dice la ciudad manda esa ubicación; si no, pregunta."""
from django.db import migrations


def crear(apps, schema_editor):
    from crm import flujo_ejemplo

    Flujo = apps.get_model("crm", "Flujo")
    if not Flujo.objects.filter(nombre=flujo_ejemplo.NOMBRE_UBICACIONES).exists():
        Flujo.objects.create(
            nombre=flujo_ejemplo.NOMBRE_UBICACIONES, activo=False, orden=2, datos=flujo_ejemplo.datos_ubicaciones(),
            descripcion="Si el cliente pregunta dónde están: manda la ubicación de Quito o Guayaquil según la ciudad.",
        )


class Migration(migrations.Migration):
    dependencies = [("crm", "0006_flujos_ia_estadisticas")]
    operations = [migrations.RunPython(crear, migrations.RunPython.noop)]
