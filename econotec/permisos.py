"""
Helpers de permisos para Econotec.

ROLES DEL SISTEMA:
─────────────────────────────────────────────────────────────────────────
| Rol              | Acceso                                             |
─────────────────────────────────────────────────────────────────────────
| Admin            | TODO el sistema (incl. Reg. Administrativo)        |
| Técnico          | Ingresos, Salidas, Clientes, Historial, Pagos,     |
|                  | Ranking de Técnicos                                |
| Asesor Comercial | Ingresos, Salidas, Clientes, Historial, Pagos,     |
|                  | Ranking de Técnicos sin valores económicos         |
| Asesora -        | Todo lo de la Asesora, y además: Seguimiento de    |
| Asistente de caja| pago (con registrar egresos)                       |
| Admin, Técnico y | Chatarrizar directo desde Editar equipo, sin       |
| Asist. de caja   | esperar el bodegaje                                |
─────────────────────────────────────────────────────────────────────────
| Todos los roles  | Bodegaje / Chatarrización (enviar a chatarrización |
|                  | y reacondicionar), Donados / Equipos a comprar e   |
|                  | Inventarios (ver, ingresar, editar, cantidades y   |
|                  | eliminar)                                          |
─────────────────────────────────────────────────────────────────────────

Los superusuarios siempre tienen acceso total, sin importar el grupo.

Para que un usuario tenga un rol, agrégalo al grupo correspondiente
desde /admin/auth/group/. Los nombres de grupo aceptados están en
las listas GRUPOS_* abajo.
"""
from functools import wraps

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.shortcuts import redirect


# ─────────────────────────────────────────────────────────
# Lista blanca de nombres de grupo válidos por rol
# ─────────────────────────────────────────────────────────
GRUPOS_ADMIN            = ['Administradores', 'Admin']
GRUPOS_TECNICO          = ['Tecnicos', 'Tecnico']
# La asistente de caja es una asesora más (tiene todo lo de la asesora) con
# Seguimiento de pago e inventario: por eso su grupo también cuenta como asesor.
GRUPO_ASISTENTE_CAJA    = 'Asesora - Asistente de caja'
GRUPOS_ASISTENTE_CAJA   = [GRUPO_ASISTENTE_CAJA, 'Asistente de caja']
GRUPOS_ASESOR_COMERCIAL = ['Asesores Comerciales', 'Asesor Comercial', 'Asesores', 'Asesor', *GRUPOS_ASISTENTE_CAJA]


# ─────────────────────────────────────────────────────────
# Funciones de verificación de rol
# ─────────────────────────────────────────────────────────
def es_admin(user):
    """¿Es superusuario o pertenece a un grupo Administrador?
    Los admin tienen acceso a TODO el sistema."""
    if not user.is_authenticated:
        return False
    # Solo consideramos superusuarios como administradores del sistema.
    # Esto evita que miembros del grupo 'Administradores' no-superusers
    # vean el panel administrativo o el Registro Administrativo.
    return bool(user.is_superuser)


def es_tecnico(user):
    """¿Pertenece al grupo Técnico?
    Accede a: Ingresos, Salidas, Clientes, Historial, Pagos, Ranking."""
    if not user.is_authenticated:
        return False
    return user.groups.filter(name__in=GRUPOS_TECNICO).exists()


def es_asesor(user):
    """¿Pertenece al grupo Asesor Comercial?
    Accede a: Ingresos, Salidas, Clientes, Historial, Pagos y Ranking."""
    if not user.is_authenticated:
        return False
    return user.groups.filter(name__in=GRUPOS_ASESOR_COMERCIAL).exists()


# alias para compatibilidad
es_asesor_comercial = es_asesor


def es_asistente_caja(user):
    """¿Pertenece al grupo Asesora - Asistente de caja?
    Además de todo lo de la asesora: Seguimiento de pago, egresos e inventario."""
    if not user.is_authenticated:
        return False
    return user.groups.filter(name__in=GRUPOS_ASISTENTE_CAJA).exists()


# ─────────────────────────────────────────────────────────
# Funciones combinadas
# ─────────────────────────────────────────────────────────
def puede_gestionar_equipos(user):
    """Puede entrar a Ingreso, Salida, Clientes e Historial.
    → Admin, Técnico o Asesor Comercial."""
    return es_admin(user) or es_tecnico(user) or es_asesor(user)


def puede_gestionar_pagos(user):
    """Puede entrar al módulo de Pagos.
    → Admin, Técnico o Asesor Comercial."""
    return es_admin(user) or es_tecnico(user) or es_asesor(user)


def puede_ver_ranking(user):
    """Puede ver el Ranking de Técnicos.
    → Admin, Técnico o Asesor Comercial.

    La vista decide por separado si puede mostrar valores económicos;
    esos valores continúan reservados exclusivamente para el admin.
    """
    return es_admin(user) or es_tecnico(user) or es_asesor(user)


def puede_ver_seguimiento_pago(user):
    """Puede ver Seguimiento de pago y registrar sus egresos.
    → Admin o Asesora - Asistente de caja."""
    return es_admin(user) or es_asistente_caja(user)


def puede_ver_reparacion_demorada(user):
    """Ve en su inicio la alerta «equipos superan 10 días en reparación» y el
    historial de observaciones de esos equipos (solo lectura).
    → Admin y asesoras (incluida la Asistente de caja). El técnico ve la
    alerta, pero sin observaciones."""
    return es_admin(user) or es_asesor(user)


def puede_gestionar_inventario(user):
    """Puede editar, cambiar cantidades y eliminar en los inventarios (de
    producto y reacondicionado).
    → Todos los roles: Admin, Técnico y Asesora (incluida la Asistente de caja)."""
    return es_admin(user) or es_tecnico(user) or es_asesor(user)


def puede_confirmar_salida_fisica(user):
    """Puede confirmar la salida de la oficina (salida de retiro) de un equipo.
    → Admin o Asesora (incluida la Asistente de caja). El técnico ya no."""
    return es_admin(user) or es_asesor(user)


def puede_chatarrizar_directo(user):
    """Puede chatarrizar un equipo desde Editar, sin esperar el bodegaje.
    → Admin, Técnico o Asesora - Asistente de caja. La asesora normal no."""
    return es_admin(user) or es_tecnico(user) or es_asistente_caja(user)


def puede_ver_valores_ranking(user):
    """Puede ver importes dentro del Ranking de Técnicos.

    Solo una cuenta administradora pura puede verlos. Si un superusuario está
    asignado además al grupo Técnicos o Asesores, prevalece ese rol operativo
    y el ranking no expone dinero.
    """
    return es_admin(user) and not es_tecnico(user) and not es_asesor(user)


# ─────────────────────────────────────────────────────────
# Decoradores
# ─────────────────────────────────────────────────────────
def admin_requerido(view_func):
    """Solo Administradores (o superusuarios)."""
    @wraps(view_func)
    @login_required
    def _wrapped(request, *args, **kwargs):
        if not es_admin(request.user):
            messages.error(
                request,
                'No tienes permiso para esta acción. '
                'Solo los administradores pueden acceder a esta sección.'
            )
            return redirect('econotec:bienvenida')
        return view_func(request, *args, **kwargs)
    return _wrapped


def tecnico_requerido(view_func):
    """Admin, Técnico o Asesor Comercial — para Ingresos, Salidas, Clientes, Historial, Pagos."""
    @wraps(view_func)
    @login_required
    def _wrapped(request, *args, **kwargs):
        if not puede_gestionar_equipos(request.user):
            messages.error(
                request,
                'No tienes permiso para acceder a esta sección. '
                'Pide a un administrador que te asigne un rol.'
            )
            return redirect('econotec:bienvenida')
        return view_func(request, *args, **kwargs)
    return _wrapped


def asesor_requerido(view_func):
    """Admin, Técnico o Asesor Comercial — para el módulo de Pagos."""
    @wraps(view_func)
    @login_required
    def _wrapped(request, *args, **kwargs):
        if not puede_gestionar_pagos(request.user):
            messages.error(
                request,
                'No tienes permiso para gestionar pagos. '
                'Pide a un administrador que te asigne un rol.'
            )
            return redirect('econotec:bienvenida')
        return view_func(request, *args, **kwargs)
    return _wrapped


def seguimiento_pago_requerido(view_func):
    """Admin o Asesora - Asistente de caja — para Seguimiento de pago y sus egresos."""
    @wraps(view_func)
    @login_required
    def _wrapped(request, *args, **kwargs):
        if not puede_ver_seguimiento_pago(request.user):
            messages.error(
                request,
                'No tienes permiso para esta acción. '
                'Solo los administradores y la asistente de caja pueden ver Seguimiento de pago.'
            )
            return redirect('econotec:bienvenida')
        return view_func(request, *args, **kwargs)
    return _wrapped


def ranking_requerido(view_func):
    """Admin, Técnico o Asesor Comercial — para el Ranking de Técnicos."""
    @wraps(view_func)
    @login_required
    def _wrapped(request, *args, **kwargs):
        if not puede_ver_ranking(request.user):
            messages.error(
                request,
                'No tienes permiso para ver el Ranking de Técnicos.'
            )
            return redirect('econotec:bienvenida')
        return view_func(request, *args, **kwargs)
    return _wrapped
