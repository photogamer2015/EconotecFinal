"""
Flujos automáticos que dependen del tiempo: esperas vencidas y «cliente sin responder X tiempo».
Cron cada minuto (scripts/aws_update.sh lo instala):
    * * * * * cd /ruta/econotec && .venv/bin/python manage.py procesar_flujos
"""
from django.core.management.base import BaseCommand

from crm.flujos import procesar_pendientes


class Command(BaseCommand):
    help = "Continúa esperas de flujos y corre el disparador «cliente sin responder»."

    def handle(self, *a, **o):
        self.stdout.write(f"Flujos procesados: {procesar_pendientes()}")
