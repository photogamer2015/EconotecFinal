"""Señales del sistema.

- Al crearse un aviso de campanita, se envía también como notificación push.
- Al guardar una finalización, el repuesto que declaró el técnico genera (o
  actualiza o quita) su egreso en caja, venga de la web o de EconoBot.
- Cuando un equipo pasa de diagnóstico («Ingresado») a «En reparación», se
  avisa al cliente por correo, venga el cambio de donde venga.
"""
from django.conf import settings
from django.contrib.auth.signals import user_logged_out
from django.db import transaction
from django.db.models.signals import post_save, pre_save
from django.dispatch import receiver

from . import push
from .models import (
    SEDES_EQUIPOS,
    IngresoEquipo,
    NotificacionAsesora,
    NotificacionCambioAdmin,
    NotificacionInventarioAdmin,
    NotificacionRevisionAdmin,
    NotificacionTecnico,
    SalidaEquipo,
)


@receiver(post_save, sender=NotificacionCambioAdmin)
def _push_cambio(sender, instance, created, raw=False, **kwargs):
    if created and not raw:
        push.push_cambio_admin(instance)


@receiver(post_save, sender=NotificacionRevisionAdmin)
def _push_revision(sender, instance, created, raw=False, **kwargs):
    if created and not raw:
        push.push_revision_admin(instance)


@receiver(post_save, sender=NotificacionInventarioAdmin)
def _push_inventario(sender, instance, created, raw=False, **kwargs):
    if created and not raw:
        push.push_inventario_admin(instance)


@receiver(post_save, sender=NotificacionTecnico)
def _push_tecnico(sender, instance, created, raw=False, **kwargs):
    if created and not raw:
        push.push_tecnico(instance)


@receiver(pre_save, sender=NotificacionAsesora)
def _asesora_antes(sender, instance, raw=False, **kwargs):
    instance._push_antes = None
    if instance.pk and not raw:
        instance._push_antes = (
            sender.objects.filter(pk=instance.pk).values('leida', 'asesora_id').first()
        )


@receiver(post_save, sender=NotificacionAsesora)
def _push_asesora(sender, instance, created, raw=False, **kwargs):
    # Al editar la salida el aviso se vuelve a guardar: solo se avisa si es
    # nuevo, si ya se había visto y vuelve a quedar pendiente, o si cambió de asesora.
    if raw or instance.leida:
        return
    antes = getattr(instance, '_push_antes', None)
    if created or antes is None or antes['leida'] or antes['asesora_id'] != instance.asesora_id:
        push.push_asesora(instance)


@receiver(user_logged_out)
def _quitar_push_al_salir(sender, request, user, **kwargs):
    # Si cierra sesión, este dispositivo deja de recibir sus avisos.
    endpoint = request.session.get('push_endpoint') if request is not None else None
    if endpoint and user is not None:
        from .models import SuscripcionPush
        SuscripcionPush.objects.filter(endpoint=endpoint, usuario=user).delete()


# ── Correo al cliente: el equipo pasó a «En reparación» ───────────────

@receiver(pre_save, sender=IngresoEquipo)
def _ingreso_estado_antes(sender, instance, raw=False, update_fields=None, **kwargs):
    instance._estado_anterior = None
    if raw or not instance.pk or (update_fields is not None and 'estado' not in update_fields):
        return
    instance._estado_anterior = (
        IngresoEquipo.objects.filter(pk=instance.pk).values_list('estado', flat=True).first()
    )


@receiver(post_save, sender=IngresoEquipo)
def _correo_en_reparacion(sender, instance, created, raw=False, **kwargs):
    # Solo de diagnóstico a reparación: volver a «En reparación» al eliminar una
    # finalización, o cambiar el detalle dentro de reparación, no avisa.
    if raw or created or getattr(instance, '_estado_anterior', None) != 'ingresado':
        return
    if instance.estado != 'en_reparacion' or instance.sede not in SEDES_EQUIPOS:
        return
    if not getattr(settings, 'REPARACION_EMAIL_AUTOMATICO', True):
        return
    if not (instance.cliente.correo or '').strip():
        return
    from .emails import enviar_correo_reparacion_seguro

    transaction.on_commit(lambda pk=instance.pk: enviar_correo_reparacion_seguro(pk))


@receiver(post_save, sender=SalidaEquipo)
def _egreso_repuesto_tecnico(sender, instance, raw=False, **kwargs):
    if raw:
        return
    from .repuestos_equipo import guardar_repuestos_adicionales, sincronizar_egreso_tecnico
    # El formulario de finalizar deja aquí los repuestos 2 a 5 (ver SalidaEquipoForm.save).
    adicionales = getattr(instance, '_repuestos_adicionales', None)
    if adicionales is not None:
        guardar_repuestos_adicionales(instance, adicionales)
        del instance._repuestos_adicionales
    sincronizar_egreso_tecnico(instance)
