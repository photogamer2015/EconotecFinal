"""
Vistas de Pagos / Abonos / Historial.
"""
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal
from io import BytesIO
from urllib.parse import urlencode

from django.conf import settings
from django.contrib import messages
from django.db import transaction
from django.db.models import Sum
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from .busqueda import filtrar_objetos_normalizado, texto_ingreso_busqueda
from .avisos_cambios import avisar_cambio, avisar_egreso
from .bitacora import registrar_bitacora
from .emails import enviar_correo_abono_seguro
from .forms import AbonoForm, EgresoSeguimientoForm, RepuestoTecnicoPagoForm, ValorAcordadoPagoForm
from .models import SEDES_EQUIPOS, Abono, Egreso, IngresoEquipo, SalidaEquipo
from .pagination import paginar_resultados
from . import salida_asesora
from .permisos import (
    admin_requerido, asesor_requerido, es_admin, es_asesor, puede_confirmar_salida_fisica,
    puede_ver_seguimiento_pago, seguimiento_pago_requerido, tecnico_requerido,
)
from .seguimiento_pago import (
    EQUIPO, FORMAS_PAGO, PRODUCTO, TOTAL, TIPOS, cobros_del_periodo, cobros_detallados, egresos_y_neto,
    neto_por_metodo, pagos_por_metodo, total_por_dia,
    etiqueta_semana, fecha_larga, fin_semana, hoja_semana, totales_por_metodo,
    inicio_semana, pestanas_semanas, saldo_semana, texto_cantidades, titulo_semana,
    totales_por_semana,
)
from .templatetags.econotec_extras import dinero_signo


MESES_ES = [
    '', 'Enero', 'Febrero', 'Marzo', 'Abril', 'Mayo', 'Junio',
    'Julio', 'Agosto', 'Septiembre', 'Octubre', 'Noviembre', 'Diciembre',
]


def _venta_tiene_historial_abonos(ingreso):
    """
    Una venta entra al flujo de abonos si nació con pago parcial o si ya tiene
    abonos registrados. Así el historial se conserva aunque luego quede pagada.
    """
    if ingreso.sede != 'ventas':
        return False
    valor = ingreso.valor_efectivo_a_cobrar or Decimal('0.00')
    # El domicilio de la venta se paga completo al registrar: cuenta como pagado.
    anticipo = (ingreso.abono_anticipo or Decimal('0.00')) + (ingreso.domicilio_cobrado or Decimal('0.00'))
    return ingreso.abonos.exists() or (valor > Decimal('0.00') and anticipo < valor)


def _puede_editar_valor_acordado_en_pagos(ingreso, salida=None):
    if ingreso.sede == 'ventas':
        return False
    if ingreso.estado in ('cortesia', 'donado', 'equipo_a_comprar'):
        return False

    salida = salida if salida is not None else getattr(ingreso, 'salida', None)
    # Revisión con valor propio (anterior) o sin valor acordado (No se pudo /
    # Cliente no quiso reparar): el valor acordado no es lo que se cobra.
    if salida and (salida.revision_con_valor_propio or salida.revision_sin_valor_acordado):
        return False
    return True


def _valor_acordado_log(valor):
    if valor is None:
        return 'pendiente'
    return f'${valor:.2f}'


def _puede_confirmar_salida_desde_abono(ingreso):
    salida = getattr(ingreso, 'salida', None)
    return bool(
        ingreso.sede != 'ventas'
        and salida
        and not salida.cliente_ya_retiro
    )


def _confirmar_salida_desde_abono(request, ingreso, asesora=None):
    """
    Marca la salida física después de registrar un abono.

    Se ejecuta solo después de guardar el pago. Si aún queda saldo, conserva el
    abono registrado y no confirma la salida.
    """
    salida = getattr(ingreso, 'salida', None)
    if not salida:
        messages.warning(
            request,
            'Abono registrado, pero este equipo todavía no tiene una salida creada.',
        )
        return False

    if salida.cliente_ya_retiro:
        messages.info(
            request,
            f'Abono registrado. El equipo {ingreso.codigo_equipo} ya constaba fuera de la oficina.',
        )
        return True

    if not puede_confirmar_salida_fisica(request.user):
        messages.warning(
            request,
            'Abono registrado, pero no se confirmó la salida: la salida de la '
            'oficina la confirma una asesora o un administrador.',
        )
        return False

    saldo_pendiente = ingreso.diferencia
    if saldo_pendiente > Decimal('0.00'):
        messages.warning(
            request,
            f'Abono registrado, pero no se confirmó la salida porque aún queda '
            f'un saldo pendiente de ${saldo_pendiente:.2f}.',
        )
        return False

    bod = salida.calcular_bodegaje()
    salida.fecha_retiro_real = date.today()
    # La fecha confirma la ubicación física. Garantías y resultados negativos
    # se conservan: solo «pendiente de retiro» pasa a «retirado».
    if salida.estado_reparacion == 'pendiente_retiro':
        salida.estado_reparacion = 'retirado'
    salida.retiro_confirmado_por = asesora or request.user
    update_fields = ['fecha_retiro_real', 'estado_reparacion', 'retiro_confirmado_por']

    if salida.bodegaje_dias_congelado is None:
        salida.bodegaje_dias_congelado = bod['dias'] if bod['aplica'] else 0
        salida.bodegaje_monto_congelado = bod['monto'] if bod['aplica'] else Decimal('0.00')
        update_fields.extend(['bodegaje_dias_congelado', 'bodegaje_monto_congelado'])

    salida.save(update_fields=update_fields)
    nombre_asesora = salida_asesora.nombre(salida.retiro_confirmado_por)
    avisar_cambio(
        request.user, 'salida_fisica',
        f'Confirmó la salida de la oficina (salida de {nombre_asesora}).', ingreso=ingreso,
    )
    messages.success(
        request,
        f'Salida de la oficina confirmada para el equipo {ingreso.codigo_equipo}, '
        f'a nombre de {nombre_asesora}.',
    )
    return True


def _programar_correo_abono(request, ingreso, abono_pks, *, salida_confirmada):
    """Programa el comprobante después del commit y mantiene seguro el pago."""
    if not getattr(settings, 'PAGO_EMAIL_AUTOMATICO', True):
        return

    destino = (ingreso.cliente.correo or '').strip()
    if not destino:
        messages.warning(
            request,
            'El abono quedó guardado, pero no se envió correo porque el cliente no tiene uno registrado.',
        )
        return

    pks = tuple(abono_pks)
    transaction.on_commit(
        lambda: enviar_correo_abono_seguro(
            ingreso.pk,
            pks,
            salida_confirmada=salida_confirmada,
        )
    )
    messages.info(
        request,
        f'El comprobante actualizado será enviado a {destino}.',
    )


@asesor_requerido
def pagos_lista(request):
    """
    Vista principal de Pagos (REPARACIONES): lista los ingresos de taller con
    su estado de pago. Las ventas de producto (sede='ventas') se muestran en su
    propio apartado (`pagos_ventas_lista`) para no mezclarlas.
    """
    base_qs = IngresoEquipo.objects.exclude(sede='ventas')
    context = _construir_contexto_pagos(request, base_qs)
    context['modo'] = 'reparaciones'
    _agregar_resumen_pagos_dia(request, context, EQUIPO, con_detalle=True)
    return render(request, 'pagos/lista.html', context)


def _agregar_resumen_pagos_dia(request, context, tipo, con_detalle=False):
    """Apartado «Hoy / Ayer / Este mes»: equipos en Pagos, productos en Ventas.

    El dinero cobrado por día solo lo ven quienes ven Seguimiento de pago;
    los demás ven únicamente cuántos pagos hubo. `con_detalle` (Pagos de
    reparaciones) deja tocar cada tarjeta para ver sus pagos uno por uno.
    """
    context['resumen_pagos_dia'] = _resumen_pagos_dia(tipo, con_detalle=con_detalle)
    context['resumen_pagos_con_dinero'] = puede_ver_seguimiento_pago(request.user)


def _resumen_pagos_dia(tipo=EQUIPO, con_detalle=False):
    """Lo cobrado hoy, ayer y este mes de equipos (`EQUIPO`) o ventas (`PRODUCTO`).

    Anticipos, diagnósticos, abonos y pagos al finalizar (en ventas, el pago o
    abono inicial y sus abonos), sin depender de los filtros de la tabla. «Hoy»
    arranca en cero cada día y «Este mes» va del día 1 a hoy, así se reinicia
    al cambiar de mes. Con `con_detalle`, 'detalle' es cada pago del periodo (se
    abre al tocar la tarjeta) para ver de qué equipo, oficina y forma de pago
    sale el total, y 'metodos' lo separa por forma de pago.
    """
    hoy = timezone.localdate()
    ayer = hoy - timedelta(days=1)
    periodos = (
        ('Hoy', hoy, hoy, hoy.strftime('%d/%m/%Y')),
        ('Ayer', ayer, ayer, ayer.strftime('%d/%m/%Y')),
        ('Este mes', hoy.replace(day=1), hoy, f'{MESES_ES[hoy.month]} {hoy.year}'),
    )
    resumen = []
    for clave, (etiqueta, desde, hasta, texto) in zip(('hoy', 'ayer', 'mes'), periodos):
        dia = {
            'etiqueta': etiqueta,
            'periodo': texto,
            'clave': clave,
            **cobros_del_periodo(desde, hasta, tipo=tipo),
        }
        if con_detalle:
            detalle = cobros_detallados(desde, hasta, tipo=tipo)
            dia['detalle'] = list(reversed(detalle))  # el más reciente primero
            dia['metodos'] = totales_por_metodo(detalle)
        resumen.append(dia)
    return resumen


@asesor_requerido
def pagos_ventas_lista(request):
    """
    Control de Pagos exclusivo de VENTAS DE PRODUCTO (sede='ventas').
    Mismo formato que Pagos, pero solo con las ventas de producto.
    """
    return _render_pagos_ventas_lista(request, filtro_ventas_pago='')


@asesor_requerido
def pagos_ventas_menu(request):
    """Menú previo para organizar pagos de ventas completos y parciales."""
    ventas = list(
        IngresoEquipo.objects
        .filter(sede='ventas')
        .prefetch_related('abonos')
        .order_by('-fecha_ingreso', '-pk')
    )
    ventas_parciales = [venta for venta in ventas if _venta_tiene_historial_abonos(venta)]
    ventas_completas = [venta for venta in ventas if not _venta_tiene_historial_abonos(venta)]
    return render(request, 'pagos/ventas_menu.html', {
        'total_ventas': len(ventas),
        'total_completas': len(ventas_completas),
        'total_parciales': len(ventas_parciales),
        'saldo_parcial': sum((venta.diferencia for venta in ventas_parciales), Decimal('0.00')),
        'cobrado_completo': sum((venta.total_abonado for venta in ventas_completas), Decimal('0.00')),
    })


@asesor_requerido
def pagos_ventas_completos(request):
    """Control de pagos de ventas registradas como pago directo/completo."""
    return _render_pagos_ventas_lista(request, filtro_ventas_pago='completo')


@asesor_requerido
def pagos_ventas_parciales(request):
    """Control de pagos de ventas registradas con abonos parciales."""
    return _render_pagos_ventas_lista(request, filtro_ventas_pago='parcial')


def _render_pagos_ventas_lista(request, filtro_ventas_pago=''):
    base_qs = IngresoEquipo.objects.filter(sede='ventas')
    context = _construir_contexto_pagos(
        request,
        base_qs,
        filtro_ventas_pago=filtro_ventas_pago,
    )
    context['modo'] = 'ventas'
    # Las tres listas de ventas (todas, completas y parciales) muestran lo
    # cobrado de todas las ventas de producto, igual que Seguimiento de pago.
    _agregar_resumen_pagos_dia(request, context, PRODUCTO)
    return render(request, 'pagos/lista.html', context)


def _construir_contexto_pagos(request, base_qs, filtro_ventas_pago=''):
    """
    Construye el contexto de la lista de pagos a partir de un queryset base
    (reparaciones o ventas). Aplica los filtros de búsqueda / estado / sede.
    """
    q = (request.GET.get('q') or '').strip()
    estado_pago = (request.GET.get('estado_pago') or '').strip()
    sede_pago = (request.GET.get('sede_pago') or '').strip()

    qs = (base_qs
          .select_related('cliente')
          .prefetch_related('abonos')
          .order_by('-fecha_ingreso'))

    if sede_pago:
        qs = qs.filter(sede=sede_pago)

    ingresos = filtrar_objetos_normalizado(qs, q, texto_ingreso_busqueda)

    # Filtrar por estado de pago en Python (es propiedad)
    if estado_pago:
        ingresos = [i for i in ingresos if i.estado_pago.lower() == estado_pago.lower()]

    for ingreso in ingresos:
        ingreso.venta_con_historial_abonos = _venta_tiene_historial_abonos(ingreso)

    if filtro_ventas_pago == 'completo':
        ingresos = [i for i in ingresos if not i.venta_con_historial_abonos]
    elif filtro_ventas_pago == 'parcial':
        ingresos = [i for i in ingresos if i.venta_con_historial_abonos]

    total_acordado = sum((i.valor_efectivo_a_cobrar for i in ingresos), Decimal('0.00'))
    total_pagado = sum((i.total_abonado for i in ingresos), Decimal('0.00'))
    total_pendiente = total_acordado - total_pagado
    total_bodegaje = sum((i.bodegaje_pendiente for i in ingresos), Decimal('0.00'))
    total_diagnostico = sum(((i.valor_diagnostico or Decimal('0.00')) for i in ingresos if i.diagnostico_inmediato == 'si'), Decimal('0.00'))
    total_count = len(ingresos)
    page_obj, querystring = paginar_resultados(request, ingresos)

    return {
        'q': q,
        'estado_pago': estado_pago,
        'sede_pago': sede_pago,
        'ingresos': page_obj.object_list,
        'page_obj': page_obj,
        'querystring': querystring,
        'total_acordado': total_acordado,
        'total_pagado': total_pagado,
        'total_pendiente': total_pendiente,
        'total_bodegaje': total_bodegaje,
        'total_diagnostico': total_diagnostico,
        'total_count': total_count,
        'filtro_ventas_pago': filtro_ventas_pago,
    }


@asesor_requerido
def pagos_export(request):
    """Exportar pagos a Excel."""
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill

    wb = Workbook()
    ws = wb.active
    ws.title = 'Pagos Econotec'

    headers = [
        'N° Equipo', 'Fecha Ingreso', 'Cliente', 'Cédula',
        'Equipo', 'Marca', 'Valor Acordado', 'Adicional (Diag.)',
        'Total Abonado', 'Diferencia', 'Estado', 'Métodos de Pago'
    ]
    for col, h in enumerate(headers, start=1):
        c = ws.cell(row=1, column=col, value=h)
        c.font = Font(bold=True, color='FFFFFF')
        c.fill = PatternFill('solid', fgColor='F97618')
        c.alignment = Alignment(horizontal='center')

    qs = (IngresoEquipo.objects
          .select_related('cliente')
          .prefetch_related('abonos')
          .order_by('-fecha_ingreso'))

    for row, ing in enumerate(qs, start=2):
        ws.cell(row=row, column=1, value=ing.codigo_equipo)
        ws.cell(row=row, column=2, value=ing.fecha_ingreso.strftime('%d/%m/%Y'))
        ws.cell(row=row, column=3, value=ing.cliente.nombres)
        ws.cell(row=row, column=4, value=ing.cliente.cedula)
        ws.cell(row=row, column=5, value=ing.tipo_equipo_display)
        ws.cell(row=row, column=6, value=ing.marca)
        ws.cell(row=row, column=7, value=float(ing.valor_efectivo_a_cobrar or 0))
        
        diag_val = float(ing.valor_diagnostico or 0) if ing.diagnostico_inmediato == 'si' else 0.0
        ws.cell(row=row, column=8, value=diag_val)
        
        ws.cell(row=row, column=9, value=float(ing.total_abonado))
        ws.cell(row=row, column=10, value=float(ing.diferencia))
        ws.cell(row=row, column=11, value=ing.estado_pago)
        ws.cell(row=row, column=12, value=ing.resumen_metodos_pago)

    for col in range(1, 13):
        ws.column_dimensions[chr(64 + col) if col <= 26 else 'A' + chr(64 + col - 26)].width = 18

    buf = BytesIO()
    wb.save(buf)
    buf.seek(0)

    response = HttpResponse(
        buf.getvalue(),
        content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
    )
    response['Content-Disposition'] = 'attachment; filename="pagos_econotec.xlsx"'
    return response


# ═════════════════════════════════════════════════════════════════
# Seguimiento de pago (hoja semanal: admin y asistente de caja)
# ═════════════════════════════════════════════════════════════════

def _filtros_seguimiento(request):
    """(hoy, lunes, sede, tipo, forma_pago) de ?semana, ?sede, ?tipo y ?forma_pago."""
    hoy = timezone.localdate()
    try:
        dia = date.fromisoformat((request.GET.get('semana') or '').strip())
    except ValueError:
        dia = hoy
    lunes = inicio_semana(dia)

    sede = (request.GET.get('sede') or '').strip()
    if sede not in SEDES_EQUIPOS:
        sede = ''
    tipo = (request.GET.get('tipo') or '').strip().lower()
    if tipo not in dict(TIPOS):
        # Un enlace viejo con sede (de cuando solo había equipos) abre los equipos.
        tipo = EQUIPO if sede else TOTAL
    forma_pago = (request.GET.get('forma_pago') or '').strip().lower()
    if forma_pago not in dict(FORMAS_PAGO):
        forma_pago = ''
    return hoy, lunes, sede, tipo, forma_pago


def _url_hoja(dia, tipo, sede, forma_pago):
    """Enlace a la hoja de la semana de `dia`, con los filtros abiertos."""
    filtros = {'semana': dia.isoformat(), 'tipo': tipo}
    if sede:
        filtros['sede'] = sede
    if forma_pago:
        filtros['forma_pago'] = forma_pago
    return f"{reverse('econotec:seguimiento_pago')}?{urlencode(filtros)}"


# Los egresos de «Equipo a comprar» y los repuestos del técnico se generan solos.
AVISO_EGRESO_AUTOMATICO = (
    'Ese egreso se generó solo desde un Equipo a comprar: se cambia o se quita desde su ingreso.'
)
AVISO_EGRESO_REPUESTO_TECNICO = (
    'Ese egreso es el repuesto que declaró el técnico al finalizar el equipo: '
    'se cambia o se quita desde la finalización del equipo.'
)


def _aviso_automatico(egreso):
    return AVISO_EGRESO_REPUESTO_TECNICO if egreso.salida_repuesto_id else AVISO_EGRESO_AUTOMATICO


def _hoy_tarjetas(totales, pagos):
    """Ventanas de la franja «Hoy»: título, valor y los pagos de cada tarjeta."""
    tarjetas = [
        ('total', 'Ingresos de hoy', '☀️'),
        ('efectivo', 'Efectivo de hoy', '💵'),
        ('transferencia', 'Transferencias de hoy', '🏦'),
        ('tarjeta', 'Tarjeta / Payphone de hoy', '💳'),
    ]
    if totales.get('otros'):
        tarjetas.append(('otros', 'Otros métodos de hoy', ''))
    return [
        {'clave': clave, 'titulo': titulo, 'icono': icono, 'valor': totales[clave], 'lista': pagos[clave]}
        for clave, titulo, icono in tarjetas
    ]


@seguimiento_pago_requerido
def seguimiento_pago(request):
    """
    Pagos de una semana (?semana=AAAA-MM-DD, cualquier día de ella; la actual
    si falta). La hoja se reinicia cada lunes a las 00:00.

    ?tipo= elige la vista: total (equipos + productos, la de entrada), equipo
    o producto. ?sede= (Guayaquil o Quito) filtra las tres; las ventas por la
    bodega de sus productos.

    ?forma_pago= (efectivo, transferencia o tarjeta) deja solo los pagos hechos
    con ese método.

    POST registra un egreso (ver EgresoSeguimientoForm): se guarda como
    cualquier egreso, se avisa al admin y se abre la semana del egreso.

    ?editar=<id> abre ese egreso de la semana en la misma ventana para
    corregirlo; el POST guarda los cambios en vez de registrar uno nuevo.
    """
    hoy, lunes, sede, tipo, forma_pago = _filtros_seguimiento(request)
    semana_actual = inicio_semana(hoy)
    tipos = dict(TIPOS)

    egreso_editar = None
    editar = (request.GET.get('editar') or '').strip()
    if editar:
        # Solo egresos de la hoja abierta.
        egreso_editar = Egreso.objects.filter(
            pk=int(editar), fecha__range=(lunes, fin_semana(lunes)),
        ).first() if editar.isdigit() else None
        if egreso_editar is None or egreso_editar.es_automatico:
            messages.error(
                request,
                _aviso_automatico(egreso_editar) if egreso_editar else 'Ese egreso ya no está en esta semana.',
            )
            return redirect(f'{_url_hoja(lunes, tipo, sede, forma_pago)}#egresos')

    form_egreso = None
    if request.method == 'POST':
        # La fecha debe ser de la semana de la hoja abierta (?semana=).
        # Cómo estaba antes de editarlo, para el aviso al admin.
        antes = (
            f'{dinero_signo(egreso_editar.monto)}, {egreso_editar.concepto} ({egreso_editar.fecha:%d/%m/%Y})'
            if egreso_editar else ''
        )
        form_egreso = EgresoSeguimientoForm(request.POST, semana=lunes, instance=egreso_editar)
        if form_egreso.is_valid():
            with transaction.atomic():
                egreso = form_egreso.save(commit=False)
                if egreso_editar is None:
                    egreso.registrado_por = request.user
                egreso.save()
            saldo = saldo_semana(egreso.fecha)
            url = _url_hoja(egreso.fecha, tipo, sede, forma_pago)
            if egreso_editar is None:
                avisar_egreso(request.user, egreso, saldo, url=url)
            else:
                avisar_egreso(request.user, egreso, saldo, url=url, accion='Editó', antes=antes)
            messages.success(
                request,
                f'Egreso {"actualizado" if egreso_editar else "registrado"}: '
                f'{egreso.concepto} por {dinero_signo(egreso.monto)}. '
                f'Saldo disponible de la semana {saldo["etiqueta"]}: {_dinero(saldo["disponible"])}.',
            )
            return redirect(f'{url}#egresos')

    hoja = hoja_semana(lunes, sede, tipo, forma_pago)
    pestanas, meses = pestanas_semanas(totales_por_semana(sede, tipo), semana_actual, lunes, tipo)
    proxima_hoja = semana_actual + timedelta(days=7)
    # El saldo es de toda la semana: si la hoja ya es la del total (sin filtros), se reutiliza.
    caja = saldo_semana(
        lunes, recaudado=hoja['total'] if tipo == TOTAL and not sede and not forma_pago else None,
    )
    caja['disponible_texto'] = _dinero(caja['disponible'])
    # Repuestos para equipos de la semana: de caja y los que declaró el técnico.
    from .repuestos_equipo import repuestos_semana
    repuestos = repuestos_semana(lunes, fin_semana(lunes))
    # Egresos y total neto de la semana con los filtros de la hoja (solo en el total).
    neto = egresos_y_neto(lunes, hoja['total'], sede, forma_pago) if tipo == TOTAL else None
    if neto:
        neto['neto_texto'] = _dinero(neto['neto'])
        neto['por_metodo'] = neto_por_metodo(hoja['metodos'], neto)
    if form_egreso is None and egreso_editar is not None:
        form_egreso = EgresoSeguimientoForm(instance=egreso_editar, semana=lunes)
    if form_egreso is None:
        # Fecha sugerida: hoy si cae en la semana abierta; si no, el día más cercano de ella.
        inicial = {'fecha': min(max(hoy, lunes), fin_semana(lunes))}
        if sede in SEDES_EQUIPOS:
            # Se propone la oficina de la hoja abierta.
            inicial['sede'] = sede
        if es_asesor(request.user):
            # La asistente de caja aplica sus propios egresos: se propone ella.
            inicial['asesora'] = request.user.pk
        form_egreso = EgresoSeguimientoForm(initial=inicial, semana=lunes)

    # Franja «Hoy»: lo cobrado hoy por forma de pago, con la oficina y la vista
    # elegidas (no depende de la semana abierta ni del filtro de forma de pago).
    # Vuelve a cero cada día.
    cobros_hoy = cobros_detallados(hoy, hoy, sede, tipo)
    hoy_metodos = totales_por_metodo(cobros_hoy)

    return render(request, 'pagos/seguimiento.html', {
        **hoja,
        'hoy': hoy,
        'hoy_texto': fecha_larga(hoy),
        'hoy_metodos': hoy_metodos,
        # Al hacer clic en cada tarjeta se ve de dónde sale su valor.
        'hoy_tarjetas': _hoy_tarjetas(hoy_metodos, pagos_por_metodo(cobros_hoy)),
        'por_dia': total_por_dia(hoja['filas']),
        'filas_con_saldo': sorted(
            (fila for fila in hoja['filas'] if fila['saldo_estado'] == 'debe'),
            key=lambda fila: (-fila['saldo'], fila['codigo']),
        ),
        'tipo': tipo,
        'tipo_nombre': tipos[tipo],
        'tipos': TIPOS,
        'es_total': tipo == TOTAL,
        'es_equipo': tipo == EQUIPO,
        'es_producto': tipo == PRODUCTO,
        'resumen_cantidades': texto_cantidades(
            tipo, hoja['cantidad_equipos'], hoja['cantidad_ventas'], hoja['pagos'],
        ),
        'sede': sede,
        'forma_pago': forma_pago,
        'forma_pago_nombre': dict(FORMAS_PAGO)[forma_pago],
        'formas_pago': FORMAS_PAGO,
        # Filtros de la hoja abierta (sin la semana), para enlaces y el Excel.
        'filtros_qs': urlencode({
            clave: valor for clave, valor in (
                ('tipo', tipo), ('sede', sede), ('forma_pago', forma_pago),
            ) if valor
        }),
        'es_semana_actual': lunes == semana_actual,
        # Solo tiene datos si se registró un pago con fecha adelantada.
        'es_semana_futura': lunes > semana_actual,
        'etiqueta': etiqueta_semana(lunes),
        'titulo_semana': titulo_semana(lunes),
        'proxima_hoja': proxima_hoja,
        'proxima_hoja_texto': fecha_larga(proxima_hoja),
        'sedes': [('', 'Todas'), ('guayaquil', 'Guayaquil (G)'), ('quito', 'Quito (U)')],
        'pestanas': pestanas,
        'meses_pestanas': meses,
        'caja': caja,
        'repuestos': repuestos,
        'neto': neto,
        'form_egreso': form_egreso,
        # Si el egreso tuvo errores, el formulario se abre solo para corregirlos.
        'abrir_egreso': form_egreso.is_bound or egreso_editar is not None,
        # Egreso que se está editando (None al registrar uno nuevo).
        'editando_egreso': egreso_editar is not None,
        'url_hoja': _url_hoja(lunes, tipo, sede, forma_pago),
        # Solo el admin corrige el valor y la forma de pago del repuesto del técnico.
        'form_repuesto_tecnico': RepuestoTecnicoPagoForm() if es_admin(request.user) else None,
    })


@seguimiento_pago_requerido
@require_POST
def seguimiento_pago_egreso_tecnico(request, pk):
    """Solo el admin: corrige el monto y la forma de pago de un egreso «Del técnico».

    El cambio se guarda en el repuesto que declaró el técnico al finalizar el
    equipo y su egreso se actualiza solo, así el saldo de la semana y las
    demás pantallas muestran lo mismo. Nada más del egreso cambia.
    """
    _hoy, _lunes, sede, tipo, forma_pago = _filtros_seguimiento(request)
    egreso = get_object_or_404(
        Egreso.objects.select_related(
            'salida_repuesto', 'repuesto_adicional', 'categoria', 'asesora', 'ingreso_repuesto__cliente',
        ),
        pk=pk,
    )
    url = _url_hoja(egreso.fecha, tipo, sede, forma_pago)
    if not es_admin(request.user):
        messages.error(request, 'Solo un administrador puede editar el repuesto que declaró el técnico.')
        return redirect(f'{url}#egresos')
    if egreso.salida_repuesto is None:
        messages.error(request, 'Ese egreso no es un repuesto del técnico: se edita con su botón Editar.')
        return redirect(f'{url}#egresos')
    antes = f'{dinero_signo(egreso.monto)}, {egreso.forma_pago_texto}'
    form = RepuestoTecnicoPagoForm(request.POST, egreso=egreso)
    if not form.is_valid():
        errores = ' '.join(e for lista in form.errors.values() for e in lista)
        messages.error(request, f'No se guardó el repuesto del técnico: {errores}')
        return redirect(f'{url}#egresos')
    with transaction.atomic():
        form.save()
    egreso.refresh_from_db()
    saldo = saldo_semana(egreso.fecha)
    avisar_egreso(request.user, egreso, saldo, url=url, accion='Editó', antes=antes)
    messages.success(
        request,
        f'Repuesto del técnico actualizado: {egreso.concepto} por {dinero_signo(egreso.monto)} '
        f'({egreso.forma_pago_texto}). '
        f'Saldo disponible de la semana {saldo["etiqueta"]}: {_dinero(saldo["disponible"])}.',
    )
    return redirect(f'{url}#egresos')


@seguimiento_pago_requerido
@require_POST
def seguimiento_pago_egreso_eliminar(request, pk):
    """Elimina un egreso desde la hoja de Seguimiento de pago y vuelve a su semana."""
    _hoy, _lunes, sede, tipo, forma_pago = _filtros_seguimiento(request)
    egreso = get_object_or_404(Egreso, pk=pk)
    url = f'{_url_hoja(egreso.fecha, tipo, sede, forma_pago)}#egresos'
    if egreso.es_automatico:
        messages.error(request, _aviso_automatico(egreso))
        return redirect(url)
    concepto, monto = egreso.concepto, egreso.monto
    egreso.delete()
    saldo = saldo_semana(egreso.fecha)
    avisar_egreso(request.user, egreso, saldo, url=url.split('#')[0], accion='Eliminó')
    messages.success(
        request,
        f'Egreso eliminado: {concepto} por {dinero_signo(monto)}. '
        f'Saldo disponible de la semana {saldo["etiqueta"]}: {_dinero(saldo["disponible"])}.',
    )
    return redirect(url)


def _dinero(valor):
    """«$12,50» o «−$12,50»."""
    return f'−{dinero_signo(-valor)}' if valor < 0 else dinero_signo(valor)


@seguimiento_pago_requerido
def seguimiento_pago_excel(request):
    """Excel de la hoja de una semana, con los mismos filtros que la pantalla.

    Una fila por pago. El saldo pendiente va solo en el primer pago de cada
    equipo o venta, para que la columna se pueda sumar sin repetirlo.
    """
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    _hoy, lunes, sede, tipo, forma_pago = _filtros_seguimiento(request)
    hoja = hoja_semana(lunes, sede, tipo, forma_pago)
    domingo = hoja['domingo']
    sede_txt = {'guayaquil': 'Guayaquil', 'quito': 'Quito'}.get(sede, 'Todas')
    forma_txt = dict(FORMAS_PAGO)[forma_pago]
    estados_saldo = {'sin_valor': 'Sin valor acordado', 'cortesia': 'Cortesía'}

    wb = Workbook()
    ws = wb.active
    ws.title = f'Semana {lunes:%d-%m-%Y}'
    negrita = Font(bold=True)
    ws.append([f'Seguimiento de pago — Semana {titulo_semana(lunes)}'])
    ws['A1'].font = Font(bold=True, size=14)
    ws.append([f'Vista: {dict(TIPOS)[tipo]} · Sede: {sede_txt} · Forma de pago: {forma_txt}'])
    ws.append([])

    encabezados = [
        'N.º', 'Fecha de pago', 'Hora', 'Cliente', 'Cédula', 'Código', 'Tipo',
        'Equipo / producto', 'Concepto', 'Forma de pago', 'Recibo', 'Pagado (USD)',
        'Saldo pendiente (USD)', 'Fecha de ingreso / venta', 'Registrado por', 'Técnico responsable',
    ]
    ws.append(encabezados)
    fila_encabezado = ws.max_row
    for celda in ws[fila_encabezado]:
        celda.font = Font(bold=True, color='FFFFFF')
        celda.fill = PatternFill('solid', fgColor='F97618')
        celda.alignment = Alignment(horizontal='center', vertical='center', wrap_text=True)

    formato_dinero = '"$"#,##0.00'
    for fila in hoja['filas']:
        tecnicos = ', '.join(f"{t['nombre']} ({t['rol']})" for t in fila['tecnicos'])
        for indice, cobro in enumerate(fila['cobros']):
            forma = ' + '.join(
                parte['etiqueta'] + (f" (${parte['monto']:.2f})" if len(cobro['partes']) > 1 else '')
                for parte in cobro['partes']
            )
            if indice:
                saldo = None
            elif fila['saldo_estado'] in estados_saldo:
                saldo = estados_saldo[fila['saldo_estado']]
            else:
                saldo = float(max(fila['saldo'], Decimal('0.00')))
            ws.append([
                fila['numero'],
                cobro['fecha'],
                cobro['hora'].strftime('%H:%M') if cobro['hora'] else '',
                fila['cliente'],
                fila['cedula'],
                fila['codigo'],
                'Producto' if fila['es_venta'] else 'Equipo',
                ' · '.join(filter(None, [fila['tipo_equipo'], fila['equipo']])),
                cobro['concepto'],
                forma,
                cobro['recibo'],
                float(cobro['monto']),
                saldo,
                fila['fecha_ingreso'],
                fila['registra'],
                tecnicos,
            ])
            actual = ws.max_row
            ws.cell(actual, 2).number_format = 'DD/MM/YYYY'
            ws.cell(actual, 14).number_format = 'DD/MM/YYYY'
            ws.cell(actual, 12).number_format = formato_dinero
            ws.cell(actual, 13).number_format = formato_dinero

    ws.append([])
    ws.append(['', '', '', 'Total de la semana', '', '', '', '', '', '', '',
               float(hoja['total']), float(hoja['saldo_total'])])
    total_fila = ws.max_row
    for columna in (4, 12, 13):
        ws.cell(total_fila, columna).font = negrita
    ws.cell(total_fila, 12).number_format = formato_dinero
    ws.cell(total_fila, 13).number_format = formato_dinero
    ws.cell(total_fila, 5, texto_cantidades(
        tipo, hoja['cantidad_equipos'], hoja['cantidad_ventas'], hoja['pagos'],
    ))

    ws.append([])
    ws.append(['', '', '', 'Por forma de pago'])
    ws.cell(ws.max_row, 4).font = negrita
    for metodo in hoja['metodos']:
        detalle = ' · '.join(f'{nombre} ${monto:.2f}' for nombre, monto in metodo['detalle'])
        ws.append(['', '', '', metodo['nombre'], f"{metodo['pagos']} pago(s)", detalle,
                   '', '', '', '', '', float(metodo['monto'])])
        ws.cell(ws.max_row, 12).number_format = formato_dinero

    anchos = [6, 13, 8, 28, 14, 10, 10, 34, 18, 34, 12, 14, 16, 14, 22, 30]
    for columna, ancho in enumerate(anchos, start=1):
        ws.column_dimensions[get_column_letter(columna)].width = ancho
    ws.freeze_panes = ws.cell(fila_encabezado + 1, 1)

    buf = BytesIO()
    wb.save(buf)
    partes_nombre = ['seguimiento_pago', f'{lunes:%Y-%m-%d}_al_{domingo:%Y-%m-%d}', tipo]
    if sede:
        partes_nombre.append(sede)
    if forma_pago:
        partes_nombre.append(forma_pago)
    respuesta = HttpResponse(
        buf.getvalue(),
        content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
    )
    respuesta['Content-Disposition'] = f'attachment; filename="{"_".join(partes_nombre)}.xlsx"'
    return respuesta


@seguimiento_pago_requerido
def seguimiento_pago_equipo(request):
    """Equipo de ?sede=guayaquil|quito&numero=N, para confirmar el de un repuesto.

    Trae también los repuestos que ya tiene ese equipo: los registrados por
    caja (sin el egreso ?excluir= que se está editando) y los que declaró el
    técnico al finalizar, para que no se registre el mismo dos veces.
    """
    from .repuestos_equipo import repuestos_caja, repuestos_tecnico

    sede = (request.GET.get('sede') or '').strip()
    numero = (request.GET.get('numero') or '').strip()
    if sede not in SEDES_EQUIPOS or not numero.isdigit():
        return JsonResponse({'existe': False}, status=400)
    ingreso = (
        IngresoEquipo.objects.filter(sede=sede, numero_equipo=int(numero))
        .select_related('cliente').first()
    )
    if ingreso is None:
        return JsonResponse({'existe': False})
    excluir = (request.GET.get('excluir') or '').strip()
    caja = repuestos_caja(ingreso, excluir=int(excluir) if excluir.isdigit() else None)
    salida = SalidaEquipo.objects.filter(ingreso=ingreso).select_related('tecnico_reparo').first()

    def nombre(user):
        return (user.get_full_name() or user.username) if user else '—'

    return JsonResponse({
        'existe': True,
        'codigo': ingreso.codigo_equipo,
        'cliente': ingreso.cliente.nombres,
        'equipo': ' '.join(filter(None, [ingreso.tipo_equipo_display, ingreso.marca, ingreso.modelo_serie])),
        'finalizado': salida is not None,
        'caja': [
            {
                'concepto': e.concepto,
                'monto_texto': _dinero(e.monto),
                'fecha': f'{e.fecha:%d/%m/%Y}',
                'asesora': nombre(e.asesora or e.registrado_por),
            }
            for e in caja
        ],
        'tecnicos': [
            {
                'detalle': tecnico['detalle'],
                'costo_texto': _dinero(tecnico['costo']),
                'tecnico': tecnico['tecnico'],
                'fecha': f"{tecnico['fecha']:%d/%m/%Y}",
                'forma_pago': tecnico['forma_pago'],
            }
            for tecnico in repuestos_tecnico(salida)
        ],
    })


@seguimiento_pago_requerido
def seguimiento_pago_saldo(request):
    """Saldo disponible de la semana de ?fecha=AAAA-MM-DD, para el formulario de egreso."""
    try:
        dia = date.fromisoformat((request.GET.get('fecha') or '').strip())
    except ValueError:
        return JsonResponse({'error': 'Fecha no válida.'}, status=400)
    saldo = saldo_semana(dia)
    return JsonResponse({
        'semana': saldo['titulo'],
        'etiqueta': saldo['etiqueta'],
        'recaudado': str(saldo['recaudado']),
        'egresos': str(saldo['total_egresos']),
        'disponible': str(saldo['disponible']),
        'recaudado_texto': _dinero(saldo['recaudado']),
        'egresos_texto': _dinero(saldo['total_egresos']),
        'disponible_texto': _dinero(saldo['disponible']),
    })


# ═════════════════════════════════════════════════════════════════
# Abonos por ingreso
# ═════════════════════════════════════════════════════════════════

@asesor_requerido
def ingreso_abonos(request, pk):
    """Lista los abonos de un ingreso específico."""
    ingreso = get_object_or_404(
        IngresoEquipo.objects.select_related('cliente'),
        pk=pk,
    )
    abonos = ingreso.abonos.select_related('registrado_por').order_by('-fecha', '-creado')
    salida = getattr(ingreso, 'salida', None)
    venta_con_historial_abonos = _venta_tiene_historial_abonos(ingreso)
    puede_editar_valor_acordado = _puede_editar_valor_acordado_en_pagos(ingreso, salida)
    return render(request, 'pagos/ingreso_abonos.html', {
        'ingreso': ingreso,
        'abonos': abonos,
        'salida': salida,
        'venta_con_historial_abonos': venta_con_historial_abonos,
        'puede_editar_valor_acordado': puede_editar_valor_acordado,
        'puede_registrar_abono': (ingreso.estado != 'cortesia' or ingreso.valor_domicilio_aplicable > 0) and (
            ingreso.sede != 'ventas' or (
                venta_con_historial_abonos and ingreso.diferencia > Decimal('0.00')
            )
        ),
    })


@asesor_requerido
@require_POST
def ingreso_valor_acordado_editar(request, pk):
    ingreso = get_object_or_404(
        IngresoEquipo.objects.select_related('cliente'),
        pk=pk,
    )
    salida = getattr(ingreso, 'salida', None)
    if not _puede_editar_valor_acordado_en_pagos(ingreso, salida):
        messages.warning(
            request,
            'El valor acordado de este registro no se edita desde Pagos.',
        )
        return redirect('econotec:ingreso_abonos', pk=ingreso.pk)

    form = ValorAcordadoPagoForm(request.POST)
    if not form.is_valid():
        messages.error(request, 'Ingresa un valor acordado válido.')
        return redirect('econotec:ingreso_abonos', pk=ingreso.pk)

    valor_anterior = ingreso.valor_acordado
    valor_nuevo = form.cleaned_data['valor_acordado']
    if valor_anterior == valor_nuevo:
        messages.info(request, 'El valor acordado no cambió.')
        return redirect('econotec:ingreso_abonos', pk=ingreso.pk)

    update_fields = ['valor_acordado']
    ingreso.valor_acordado = valor_nuevo
    if ingreso.valor_pendiente_reporte:
        ingreso.valor_pendiente_reporte = ''
        ingreso.valor_pendiente_reporte_por = None
        ingreso.valor_pendiente_reporte_actualizado = None
        update_fields.extend([
            'valor_pendiente_reporte',
            'valor_pendiente_reporte_por',
            'valor_pendiente_reporte_actualizado',
        ])
    ingreso.save(update_fields=update_fields)

    registrar_bitacora(
        request.user,
        'ingreso_editado',
        (
            f'Valor acordado actualizado en #{ingreso.codigo_equipo}: '
            f'{_valor_acordado_log(valor_anterior)} a {_valor_acordado_log(valor_nuevo)}.'
        ),
        ingreso=ingreso,
    )
    messages.success(request, 'Valor acordado actualizado.')
    return redirect('econotec:ingreso_abonos', pk=ingreso.pk)


@asesor_requerido
def abono_crear(request, ingreso_pk):
    """Registrar un nuevo abono para un ingreso."""
    ingreso = get_object_or_404(IngresoEquipo, pk=ingreso_pk)

    if ingreso.estado == 'cortesia' and not ingreso.valor_domicilio_aplicable:
        messages.info(
            request,
            'Este equipo fue ingresado como cortesía y no admite pagos ni abonos.',
        )
        return redirect('econotec:ingreso_detalle', pk=ingreso.pk)

    if ingreso.sede == 'ventas':
        if not _venta_tiene_historial_abonos(ingreso):
            messages.info(
                request,
                'Esta venta fue registrada como pago directo. Usa Ver pago para revisar el pago registrado.',
            )
            return redirect('econotec:ingreso_abonos', pk=ingreso.pk)
        if ingreso.diferencia <= Decimal('0.00'):
            messages.info(
                request,
                'Esta venta con abono ya no tiene saldo pendiente. Puedes revisar el historial de pagos.',
            )
            return redirect('econotec:ingreso_abonos', pk=ingreso.pk)

    if request.method == 'POST':
        form = AbonoForm(request.POST, ingreso=ingreso)
        registrar_y_salida = request.POST.get('accion_abono') == 'registrar_y_salida'
        asesora_salida, error_asesora = (None, None)
        if registrar_y_salida and puede_confirmar_salida_fisica(request.user):
            # «¿A quién pertenece esta salida?»: se valida antes de guardar el pago.
            asesora_salida, error_asesora = salida_asesora.asesora_de_la_salida(request)
            if error_asesora:
                messages.error(request, f'No se registró el abono: {error_asesora}')
        if form.is_valid() and not error_asesora:
            salida_confirmada = False
            abono = form.save(commit=False)
            
            if abono.metodo == 'mixto':
                monto_1 = form.cleaned_data['abono_monto_1']
                metodo_1 = form.cleaned_data['abono_metodo_1']
                banco_1 = form.cleaned_data.get('abono_banco_1') or ''
                monto_2 = form.cleaned_data['abono_monto_2']
                metodo_2 = form.cleaned_data['abono_metodo_2']
                banco_2 = form.cleaned_data.get('abono_banco_2') or ''
                obs_base = abono.observaciones or ''

                # Las dos partes se guardan juntas o no se guarda ninguna.
                # AbonoForm ya comprobó que su suma coincide con el total.
                with transaction.atomic():
                    a1 = Abono(
                        ingreso=ingreso, fecha=abono.fecha, monto=monto_1,
                        metodo=metodo_1, banco=banco_1 if metodo_1 == 'transferencia' else '',
                        bodegaje_decision=abono.bodegaje_decision,
                        bodegaje_monto_aplicado=abono.bodegaje_monto_aplicado,
                        numero_recibo=abono.numero_recibo,
                        observaciones=('Pago Mixto (Parte 1 de 2). ' + obs_base).strip(),
                        factura_realizada=abono.factura_realizada,
                        factura_nombres=abono.factura_nombres,
                        factura_cedula=abono.factura_cedula,
                        factura_correo=abono.factura_correo,
                        # La retención se calculó sobre el total del abono mixto.
                        aplica_retencion=abono.aplica_retencion,
                        valor_con_retencion=abono.valor_con_retencion,
                        registrado_por=request.user,
                    )
                    a1.save()
                    registrar_bitacora(
                        request.user,
                        'abono',
                        f'Registro de abono {a1.numero_recibo} por ${a1.monto:.2f} en #{ingreso.codigo_equipo}.',
                        ingreso=ingreso,
                        abono=a1,
                        dedupe_key=f'abono:{a1.pk}:creado',
                    )

                    a2 = Abono(
                        ingreso=ingreso, fecha=abono.fecha, monto=monto_2,
                        metodo=metodo_2, banco=banco_2 if metodo_2 == 'transferencia' else '',
                        bodegaje_decision='na',
                        bodegaje_monto_aplicado=0,
                        observaciones=('Pago Mixto (Parte 2 de 2). ' + obs_base).strip(),
                        registrado_por=request.user,
                    )
                    a2.save()
                    registrar_bitacora(
                        request.user,
                        'abono',
                        f'Registro de abono {a2.numero_recibo} por ${a2.monto:.2f} en #{ingreso.codigo_equipo}.',
                        ingreso=ingreso,
                        abono=a2,
                        dedupe_key=f'abono:{a2.pk}:creado',
                    )

                    if registrar_y_salida:
                        salida_confirmada = _confirmar_salida_desde_abono(request, ingreso, asesora_salida)

                    _programar_correo_abono(
                        request,
                        ingreso,
                        [a1.pk, a2.pk],
                        salida_confirmada=salida_confirmada,
                    )

                messages.success(
                    request,
                    f'Abono mixto registrado por ${abono.monto:.2f} '
                    f'(${monto_1:.2f} + ${monto_2:.2f}).',
                )
                if registrar_y_salida and salida_confirmada:
                    return redirect('econotec:salida_retiros_lista')
                return redirect('econotec:ingreso_abonos', pk=ingreso.pk)
            else:
                with transaction.atomic():
                    abono.ingreso = ingreso
                    abono.registrado_por = request.user
                    abono.save()
                    registrar_bitacora(
                        request.user,
                        'abono',
                        f'Registro de abono {abono.numero_recibo} por ${abono.monto:.2f} en #{ingreso.codigo_equipo}.',
                        ingreso=ingreso,
                        abono=abono,
                        dedupe_key=f'abono:{abono.pk}:creado',
                    )
                    if registrar_y_salida:
                        salida_confirmada = _confirmar_salida_desde_abono(request, ingreso, asesora_salida)

                    _programar_correo_abono(
                        request,
                        ingreso,
                        [abono.pk],
                        salida_confirmada=salida_confirmada,
                    )

                messages.success(
                    request,
                    f'Abono {abono.numero_recibo} registrado por ${abono.monto}.'
                )
                if registrar_y_salida and salida_confirmada:
                    return redirect('econotec:salida_retiros_lista')
                return redirect('econotec:ingreso_abonos', pk=ingreso.pk)
    else:
        form = AbonoForm(initial={'fecha': date.today(), 'monto': ingreso.diferencia}, ingreso=ingreso)

    return render(request, 'pagos/abono_form.html', {
        'form': form,
        'ingreso': ingreso,
        'modo': 'crear',
        'puede_confirmar_salida_desde_abono': (
            _puede_confirmar_salida_desde_abono(ingreso)
            and puede_confirmar_salida_fisica(request.user)
        ),
        'titulo': (
            f'Nuevo Abono — Venta {ingreso.codigo_equipo}'
            if ingreso.sede == 'ventas'
            else f'Nuevo Abono — Equipo {ingreso.codigo_equipo}'
        ),
    })


@asesor_requerido
def abono_editar(request, ingreso_pk, abono_pk):
    ingreso = get_object_or_404(IngresoEquipo, pk=ingreso_pk)
    abono = get_object_or_404(Abono, pk=abono_pk, ingreso=ingreso)

    if request.method == 'POST':
        monto_anterior = abono.monto
        form = AbonoForm(request.POST, instance=abono, ingreso=ingreso)
        if form.is_valid():
            form.save()
            abono.refresh_from_db()
            registrar_bitacora(
                request.user,
                'abono_editado',
                f'Abono {abono.numero_recibo} actualizado en #{ingreso.codigo_equipo}: ${monto_anterior:.2f} a ${abono.monto:.2f}.',
                ingreso=ingreso,
                abono=abono,
            )
            messages.success(request, 'Abono actualizado.')
            return redirect('econotec:ingreso_abonos', pk=ingreso.pk)
    else:
        form = AbonoForm(instance=abono, ingreso=ingreso)

    return render(request, 'pagos/abono_form.html', {
        'form': form,
        'ingreso': ingreso,
        'abono': abono,
        'modo': 'editar',
        'titulo': f'Editar Abono {abono.numero_recibo}',
    })


@asesor_requerido
@require_POST
def abono_eliminar(request, ingreso_pk, abono_pk):
    ingreso = get_object_or_404(IngresoEquipo, pk=ingreso_pk)
    abono = get_object_or_404(Abono, pk=abono_pk, ingreso=ingreso)
    numero = abono.numero_recibo
    monto = abono.monto
    registrar_bitacora(
        request.user,
        'eliminacion',
        f'Abono {numero} eliminado en #{ingreso.codigo_equipo}: ${monto:.2f}.',
        ingreso=ingreso,
        abono=abono,
        codigo=ingreso.codigo_equipo,
    )
    abono.delete()
    messages.success(request, f'Abono {numero} eliminado.')
    return redirect('econotec:ingreso_abonos', pk=ingreso.pk)


@asesor_requerido
def abono_recibo(request, abono_pk):
    """Vista de recibo imprimible de un abono."""
    abono = get_object_or_404(
        Abono.objects.select_related('ingreso', 'ingreso__cliente', 'registrado_por'),
        pk=abono_pk,
    )
    return render(request, 'pagos/recibo.html', {
        'abono': abono,
    })


# ═════════════════════════════════════════════════════════════════
# Historial (organizado por año/mes)
# ═════════════════════════════════════════════════════════════════

@tecnico_requerido
def historial_lista(request):
    """Historial de ingresos agrupados por año y mes."""
    ano_filtro = (request.GET.get('ano') or '').strip()
    mes_filtro = (request.GET.get('mes') or '').strip()

    qs = (IngresoEquipo.objects
          .select_related('cliente')
          .prefetch_related('abonos', 'salida')
          .order_by('-fecha_ingreso'))

    if ano_filtro and ano_filtro.isdigit():
        qs = qs.filter(fecha_ingreso__year=int(ano_filtro))
    if mes_filtro and mes_filtro.isdigit():
        qs = qs.filter(fecha_ingreso__month=int(mes_filtro))

    # Agrupar por año-mes
    grupos = defaultdict(list)
    for ing in qs:
        key = (ing.fecha_ingreso.year, ing.fecha_ingreso.month)
        grupos[key].append(ing)

    # Ordenar por año-mes desc
    grupos_ordenados = []
    for (ano, mes), lista in sorted(grupos.items(), reverse=True):
        total_acordado = sum((i.valor_acordado or Decimal('0.00') for i in lista), Decimal('0.00'))
        total_pagado = sum((i.total_abonado for i in lista), Decimal('0.00'))
        
        # Agrupar internamente por tipo_equipo_display
        tipos_dict = defaultdict(list)
        for i in lista:
            tipos_dict[i.tipo_equipo_display].append(i)
            
        tipos_ordenados = []
        for tipo, items in sorted(tipos_dict.items()):
            tipos_ordenados.append({
                'tipo': tipo,
                'total': len(items),
                'ingresos': items,
            })

        grupos_ordenados.append({
            'ano': ano,
            'mes': mes,
            'mes_nombre': MESES_ES[mes],
            'tipos': tipos_ordenados,
            'total_equipos': len(lista),
            'total_acordado': total_acordado,
            'total_pagado': total_pagado,
        })

    # Años disponibles para filtrar
    anos_disponibles = sorted(
        IngresoEquipo.objects.dates('fecha_ingreso', 'year', order='DESC'),
        reverse=True,
    )
    anos_disponibles = [d.year for d in anos_disponibles]

    return render(request, 'historial/lista.html', {
        'grupos': grupos_ordenados,
        'ano_filtro': ano_filtro,
        'mes_filtro': mes_filtro,
        'anos_disponibles': anos_disponibles,
        'meses_es': MESES_ES,
    })


@tecnico_requerido
def historial_export(request):
    """Exportar historial completo a Excel."""
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill

    wb = Workbook()
    ws = wb.active
    ws.title = 'Historial Econotec'

    headers = [
        'N° Equipo', 'Fecha Ingreso', 'Cliente', 'Cédula',
        'Tipo', 'Marca', 'Modelo', 'Serie', 'Problema',
        'Valor Acordado', 'Total Abonado', 'Diferencia',
        'Estado Equipo', 'Estado Pago',
        'Fecha Salida', 'Estado Reparación',
    ]
    for col, h in enumerate(headers, start=1):
        c = ws.cell(row=1, column=col, value=h)
        c.font = Font(bold=True, color='FFFFFF')
        c.fill = PatternFill('solid', fgColor='F97618')
        c.alignment = Alignment(horizontal='center', wrap_text=True)
    ws.row_dimensions[1].height = 30

    qs = (IngresoEquipo.objects
          .select_related('cliente', 'salida')
          .prefetch_related('abonos')
          .order_by('-fecha_ingreso'))

    ano_filtro = request.GET.get('ano')
    mes_filtro = request.GET.get('mes')
    if ano_filtro and ano_filtro.isdigit():
        qs = qs.filter(fecha_ingreso__year=int(ano_filtro))
    if mes_filtro and mes_filtro.isdigit():
        qs = qs.filter(fecha_ingreso__month=int(mes_filtro))

    for row, ing in enumerate(qs, start=2):
        ws.cell(row=row, column=1, value=ing.codigo_equipo)
        ws.cell(row=row, column=2, value=ing.fecha_ingreso.strftime('%d/%m/%Y'))
        ws.cell(row=row, column=3, value=ing.cliente.nombres)
        ws.cell(row=row, column=4, value=ing.cliente.cedula)
        ws.cell(row=row, column=5, value=ing.tipo_equipo_display)
        ws.cell(row=row, column=6, value=ing.marca)
        ws.cell(row=row, column=7, value=ing.modelo_serie)
        ws.cell(row=row, column=8, value=ing.serie)
        ws.cell(row=row, column=9, value=ing.problema_reportado)
        ws.cell(row=row, column=10, value=float(ing.valor_acordado or 0))
        ws.cell(row=row, column=11, value=float(ing.total_abonado))
        ws.cell(row=row, column=12, value=float(ing.diferencia))
        ws.cell(row=row, column=13, value=ing.get_estado_display())
        ws.cell(row=row, column=14, value=ing.estado_pago)
        salida = getattr(ing, 'salida', None)
        if salida:
            ws.cell(row=row, column=15, value=salida.fecha_salida.strftime('%d/%m/%Y'))
            ws.cell(row=row, column=16, value=salida.get_estado_reparacion_display())
        else:
            ws.cell(row=row, column=15, value='—')
            ws.cell(row=row, column=16, value='—')

    for col in range(1, 17):
        ws.column_dimensions[chr(64 + col)].width = 18

    buf = BytesIO()
    wb.save(buf)
    buf.seek(0)

    response = HttpResponse(
        buf.getvalue(),
        content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
    )
    nombre_archivo = "historial_econotec.xlsx"
    if ano_filtro and mes_filtro:
        nombre_archivo = f"historial_econotec_{ano_filtro}_{mes_filtro}.xlsx"
    response['Content-Disposition'] = f'attachment; filename="{nombre_archivo}"'
    return response


@tecnico_requerido
def historial_imprimir(request):
    """Vista HTML para imprimir el historial de un mes específico."""
    ano_filtro = request.GET.get('ano')
    mes_filtro = request.GET.get('mes')
    
    if not (ano_filtro and mes_filtro and ano_filtro.isdigit() and mes_filtro.isdigit()):
        return redirect('econotec:historial_lista')
        
    ano, mes = int(ano_filtro), int(mes_filtro)

    qs = (IngresoEquipo.objects
          .select_related('cliente')
          .prefetch_related('abonos', 'salida')
          .filter(fecha_ingreso__year=ano, fecha_ingreso__month=mes)
          .order_by('-fecha_ingreso'))

    lista = list(qs)
    total_acordado = sum((i.valor_acordado or Decimal('0.00') for i in lista), Decimal('0.00'))
    total_pagado = sum((i.total_abonado for i in lista), Decimal('0.00'))

    tipos_dict = defaultdict(list)
    for i in lista:
        tipos_dict[i.tipo_equipo_display].append(i)

    tipos_ordenados = []
    for tipo, items in sorted(tipos_dict.items()):
        tipos_ordenados.append({
            'tipo': tipo,
            'total': len(items),
            'ingresos': items,
        })

    grupo = {
        'ano': ano,
        'mes': mes,
        'mes_nombre': MESES_ES[mes],
        'tipos': tipos_ordenados,
        'total_equipos': len(lista),
        'total_acordado': total_acordado,
        'total_pagado': total_pagado,
    }

    return render(request, 'historial/imprimir.html', {
        'grupo': grupo,
    })


# ─────────────────────────────────────────────────────────
# Arqueo del efectivo
# ─────────────────────────────────────────────────────────

# Opción del selector de oficina que junta Guayaquil y Quito (solo consulta).
SEDE_ARQUEO_TODAS = 'todas'


def _fecha_arqueo(valor, hoy):
    try:
        fecha = date.fromisoformat((valor or '').strip())
    except ValueError:
        return hoy
    return min(fecha, hoy)


@seguimiento_pago_requerido
def arqueo_caja(request):
    """
    Arqueo del efectivo de una oficina (?sede=guayaquil|quito) en un día
    (?fecha=AAAA-MM-DD, hoy si falta; no se aceptan fechas futuras).

    Muestra el efectivo cobrado ese día según Pagos y, con POST, guarda lo que
    se contó físicamente. Un arqueo por día y oficina: volver a contar lo
    actualiza. Se restan los egresos pagados en efectivo desde esa oficina.

    ?sede=todas junta Guayaquil y Quito solo para consultar: muestra el efectivo
    del día de las dos y el arqueo guardado de cada una, pero no guarda.
    """
    from .arqueo import estado_arqueo, estado_arqueo_todas
    from .models import ArqueoCaja

    hoy = timezone.localdate()
    datos = request.POST if request.method == 'POST' else request.GET
    fecha = _fecha_arqueo(datos.get('fecha'), hoy)
    sede = (datos.get('sede') or request.session.get('sede_actual') or '').strip().lower()
    if sede not in SEDES_EQUIPOS and sede != SEDE_ARQUEO_TODAS:
        sede = 'guayaquil'
    url = f"{reverse('econotec:arqueo_caja')}?{urlencode({'fecha': fecha.isoformat(), 'sede': sede})}"
    sedes = [(clave, nombre) for clave, nombre in ArqueoCaja.SEDES_ARQUEO]

    if sede == SEDE_ARQUEO_TODAS:
        if request.method == 'POST':
            messages.error(request, 'Elige Guayaquil o Quito para guardar el arqueo: se cuenta por oficina.')
            return redirect(url)
        todas = estado_arqueo_todas(fecha)
        return render(request, 'pagos/arqueo.html', {
            'fecha': fecha,
            'hoy': hoy,
            'es_hoy': fecha == hoy,
            'sede': sede,
            'es_todas': True,
            'sedes': sedes + [(SEDE_ARQUEO_TODAS, 'Todas')],
            'sede_nombre': 'Guayaquil y Quito',
            'sistema': todas['sistema'],
            'oficinas': todas['oficinas'],
            'historial': list(
                ArqueoCaja.objects.select_related('registrado_por').order_by('-fecha', 'sede')[:15]
            ),
            'fecha_texto': fecha_larga(fecha),
        })

    estado = estado_arqueo(fecha, sede)
    sistema = estado['sistema']
    arqueo = estado['arqueo']
    error = ''
    contado_texto = ''

    if request.method == 'POST':
        contado_texto = (request.POST.get('efectivo_contado') or '').strip().replace('$', '').replace(',', '.')
        observacion = (request.POST.get('observacion') or '').strip()[:1000]
        try:
            contado = Decimal(contado_texto).quantize(Decimal('0.01'))
        except Exception:
            contado = None
        if contado is None or not contado.is_finite() or contado < 0 or contado >= Decimal('100000000'):
            error = 'Escribe el efectivo contado como un valor de 0 o más, por ejemplo 125.50.'
        else:
            with transaction.atomic():
                arqueo, _creado = ArqueoCaja.objects.select_for_update().get_or_create(
                    fecha=fecha, sede=sede,
                    defaults={'efectivo_contado': contado, 'efectivo_sistema': sistema['efectivo']},
                )
                arqueo.efectivo_contado = contado
                arqueo.efectivo_sistema = sistema['efectivo']
                arqueo.observacion = observacion
                arqueo.registrado_por = request.user
                arqueo.save()
            diferencia = arqueo.diferencia
            if diferencia == 0:
                messages.success(request, f'Arqueo guardado: la caja cuadra ({dinero_signo(contado)}).')
            elif diferencia > 0:
                messages.warning(request, f'Arqueo guardado: sobran {dinero_signo(diferencia)} en la caja.')
            else:
                messages.warning(request, f'Arqueo guardado: faltan {dinero_signo(-diferencia)} en la caja.')
            return redirect(url)

    historial = list(
        ArqueoCaja.objects.filter(sede=sede).select_related('registrado_por').order_by('-fecha')[:15]
    )
    return render(request, 'pagos/arqueo.html', {
        'fecha': fecha,
        'hoy': hoy,
        'es_hoy': fecha == hoy,
        'sede': sede,
        'es_todas': False,
        'sedes': sedes + [(SEDE_ARQUEO_TODAS, 'Todas')],
        'sede_nombre': dict(sedes)[sede],
        'sistema': sistema,
        'arqueo': arqueo,
        'sistema_cambio': estado['sistema_cambio'],
        'historial': historial,
        'error': error,
        'contado_texto': contado_texto,
        'fecha_texto': fecha_larga(fecha),
    })
