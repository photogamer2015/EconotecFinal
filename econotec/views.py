"""
Vistas principales de Econotec.
Maneja: bienvenida, ayuda, ingresos de equipos, salidas y clientes.
"""
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal as D, InvalidOperation, ROUND_HALF_UP
from io import BytesIO
import json
import unicodedata
import uuid

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.core.exceptions import NON_FIELD_ERRORS, ValidationError
from django.core.validators import URLValidator, validate_email
from django.db import transaction
from django.db.models import Count, Q, Sum
from django.db.models.deletion import ProtectedError
from django.http import HttpResponse, JsonResponse, QueryDict
from django.shortcuts import get_object_or_404, redirect, render
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import timezone
from django.utils.formats import date_format
from django.utils.html import format_html
from django.utils.text import capfirst
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_GET, require_POST

from .forms import (
    ClienteForm, CobroBodegajeForm, IngresoEquipoForm, SalidaEquipoForm,
    InventarioItemForm,
)
from .busqueda import (
    filtrar_objetos_normalizado,
    texto_cliente_busqueda,
    texto_ingreso_busqueda,
    texto_salida_busqueda,
    total_resultados,
)
from .models import (
    AjustePuntaje, Abono, BitacoraTecnico, CategoriaEgreso, Cliente, Egreso, IngresoEquipo,
    InventarioItem, NotificacionAsesora, NotificacionInventarioAdmin,
    NotificacionRevisionAdmin, NotificacionTecnico, ObservacionEquipo, VentanaObservacionVista, SalidaEquipo, SEDE_PREFIJOS, SEDES, SEDES_EQUIPOS, SUBESTADOS_ALERTA_REPARACION, TIPOS_EQUIPO,
    UsuarioActividad, VentaInventarioItem,
)
from .avisos_cambios import avisar_cambio
from .bitacora import registrar_bitacora, nombre_corto_usuario, construir_bitacora_usuario
from . import avisos_revision
from .date_filters import aplicar_rango_fecha, contexto_rango_fecha, obtener_rango_fecha
from .emails import (
    enviar_correo_finalizacion_seguro,
    enviar_correo_ingreso_seguro,
    enviar_correo_notificacion_tecnico_seguro,
    enviar_correo_salida_fisica_seguro,
)
from .pagination import paginar_resultados
from . import reacondicionado
from . import salida_asesora
from . import aviso_factura
from .sonidos import programar_sonido
from .permisos import (
    admin_requerido, tecnico_requerido, es_admin, es_asesor, es_tecnico,
    es_asistente_caja, puede_chatarrizar_directo,
    puede_confirmar_salida_fisica, puede_gestionar_inventario,
    puede_ver_reparacion_demorada,
)
from .gamificacion import (
    PUNTOS_EQUIPO_REACONDICIONADO,
    PUNTOS_POR_ESTADO_SALIDA,
    PUNTOS_VENTA_PRODUCTO,
    SALIDA_PUNTOS_NEGATIVOS,
    SALIDA_PUNTOS_POSITIVOS,
    calcular_puntaje_perfil,
    estado_para_puntos,
    nivel_por_puntos,
    puntos_de_salidas,
)
from .alertas import (
    equipos_demorados_qs,
    filtrar_plazo_bodegaje_vencido,
    salidas_bodegaje_qs,
    dias_en_taller,
    dias_desde_inicio_bodegaje,
    dias_desde_salida,
    whatsapp_link_demora,
    whatsapp_link_equipo_listo,
    whatsapp_link_bodegaje,
    whatsapp_link_hoja_ingreso,
    whatsapp_link_venta_producto,
    equipos_reparacion_demorada_qs,
    dias_en_estado_reparacion,
    UMBRAL_DIAS_DIAGNOSTICO,
    UMBRAL_DIAS_BODEGAJE,
    UMBRAL_DIAS_REPARACION_TECNICO,
    UMBRAL_DIAS_REPARACION_ADMIN,
    COSTO_BODEGAJE_DIA,
)


def _sincronizar_notificacion_asesora(form, salida, user):
    """Crea/actualiza la notificación interna para cobros pendientes de asesora."""
    tipos_controlados = [
        NotificacionAsesora.TIPO_FALLOS_ADICIONALES,
        NotificacionAsesora.TIPO_REVISION_PENDIENTE,
        NotificacionAsesora.TIPO_SALDO_RETIRO,
        NotificacionAsesora.TIPO_COBRO_ADICIONAL,
    ]
    tipo = getattr(form, 'notificacion_asesora_tipo', None)
    valor = getattr(form, 'notificacion_asesora_valor', D('0.00')) or D('0.00')

    NotificacionAsesora.objects.filter(
        salida=salida,
        tipo__in=[tipo_actual for tipo_actual in tipos_controlados if tipo_actual != tipo],
    ).delete()

    if not tipo or valor <= 0:
        NotificacionAsesora.objects.filter(
            salida=salida,
            tipo__in=tipos_controlados,
        ).delete()
        return

    asesora = form.cleaned_data.get('asesora_notificacion')
    if not asesora:
        return

    mensaje = (form.cleaned_data.get('mensaje_notificacion') or '').strip()
    if not mensaje:
        mensaje_default = getattr(form, 'notificacion_asesora_mensaje_default', '')
        mensaje = mensaje_default.format(
            codigo=salida.ingreso.codigo_equipo,
            valor=valor,
            cliente=salida.ingreso.cliente.nombres,
        )

    NotificacionAsesora.objects.update_or_create(
        salida=salida,
        tipo=tipo,
        defaults={
            'ingreso': salida.ingreso,
            'asesora': asesora,
            'creado_por': user,
            'valor_acordado': valor,
            'mensaje': mensaje,
            'leida': False,
            'leida_en': None,
        }
    )


def _sincronizar_aviso_factura(request, form, salida):
    """Avisa a la asesora elegida para realizar la factura (si corresponde)."""
    asesora = form.cleaned_data.get('asesora_factura')
    if aviso_factura.sincronizar_desde_formulario(salida, asesora, request.user):
        messages.info(
            request,
            f'Se avisó a {aviso_factura.nombre_usuario(asesora)} para realizar la factura '
            f'del equipo {salida.ingreso.codigo_equipo}.',
        )


@tecnico_requerido
@require_POST
def salida_notificar_factura(request, pk):
    """Campanita 🔔 de la tabla: vuelve a avisar a la asesora (una vez cada 24 h)."""
    get_object_or_404(SalidaEquipo, pk=pk)
    ok, mensaje = aviso_factura.reavisar(pk, request.user)
    (messages.success if ok else messages.warning)(request, mensaje)
    next_url = request.POST.get('next') or ''
    if next_url and url_has_allowed_host_and_scheme(
        next_url,
        allowed_hosts={request.get_host()},
        require_https=request.is_secure(),
    ):
        return redirect(next_url)
    return redirect('econotec:salida_lista')


def _normalizar_comparacion(valor):
    texto = ' '.join((valor or '').strip().casefold().split())
    texto = unicodedata.normalize('NFD', texto)
    return ''.join(c for c in texto if unicodedata.category(c) != 'Mn')


def _identidad_equipo_normalizada(datos_ingreso):
    tipo = _normalizar_comparacion(datos_ingreso.get('tipo_equipo'))
    tipo_otro = _normalizar_comparacion(datos_ingreso.get('tipo_equipo_otro')) if tipo == 'otro' else ''
    return (
        tipo,
        tipo_otro,
        _normalizar_comparacion(datos_ingreso.get('marca')),
        _normalizar_comparacion(datos_ingreso.get('modelo_serie')),
    )


def _identidad_equipo_de_ingreso(ingreso):
    return _identidad_equipo_normalizada({
        'tipo_equipo': ingreso.tipo_equipo,
        'tipo_equipo_otro': ingreso.tipo_equipo_otro,
        'marca': ingreso.marca,
        'modelo_serie': ingreso.modelo_serie,
    })


def _equipos_duplicados_para_cliente(cliente, datos_ingreso, excluir_pk=None):
    modelo = _normalizar_comparacion(datos_ingreso.get('modelo_serie'))

    if not cliente or not modelo:
        return []

    qs = cliente.ingresos.order_by('-creado')
    if excluir_pk:
        qs = qs.exclude(pk=excluir_pk)

    duplicados = []
    for equipo in qs:
        modelo_existente = _normalizar_comparacion(equipo.modelo_serie)
        if modelo_existente == modelo:
            duplicados.append(equipo)

    return duplicados


def _equipo_duplicado_para_cliente(cliente, datos_ingreso, excluir_pk=None):
    duplicados = _equipos_duplicados_para_cliente(cliente, datos_ingreso, excluir_pk)
    return duplicados[0] if duplicados else None


MENSAJE_EQUIPO_REPETIDO = 'ESTE EQUIPO YA SE ENCUENTRA REGISTRADO PARA ESTE CLIENTE'


def _opcion_equipo_repetido(request):
    """Respuesta a «¿registrar este equipo repetido con diferente número de serie?».

    'si' → se ingresa (opcional) el número de serie que lo diferencia.
    'no' → se registra tal cual, como el mismo equipo del cliente.
    '' → todavía no se respondió.
    """
    if request.method != 'POST':
        return ''
    opcion = (request.POST.get('equipo_repetido') or '').strip().lower()
    if opcion in ('si', 'no'):
        return opcion
    # Compatibilidad con la confirmación anterior (casilla y EconoBot).
    if request.POST.get('confirmar_mismo_equipo_cliente') == '1':
        return 'no'
    return ''


def _normalizar_serie(valor):
    """Compara series sin importar mayúsculas, espacios, guiones ni puntos."""
    return ''.join(c for c in _normalizar_comparacion(valor) if c.isalnum())


def _errores_equipo_repetido(duplicados, opcion, serie):
    """Valida el ingreso de un modelo que el mismo cliente ya tiene registrado.

    Solo se llama con equipos del mismo cliente: el mismo modelo de otro
    cliente nunca es un equipo repetido. La serie es opcional; si se escribe
    con «Sí» para diferenciarlo, no puede ser la de un equipo ya registrado.
    Devuelve {campo: mensaje}; vacío cuando se puede guardar.
    """
    if not duplicados or opcion == 'no':
        return {}
    duplicado = duplicados[0]
    if opcion != 'si':
        return {
            'modelo_serie': (
                f'{MENSAJE_EQUIPO_REPETIDO} — HOJA {duplicado.codigo_equipo}. '
                'Es el mismo equipo de este cliente. Indica si deseas ingresar el número '
                'de serie para diferenciarlo (Sí) o registrarlo así (No).'
            ),
        }
    serie_nueva = _normalizar_serie(serie)
    if not serie_nueva:
        return {}
    for equipo in duplicados:
        if serie_nueva == _normalizar_serie(equipo.serie):
            return {
                'serie': (
                    f'Ese número de serie ya pertenece a la hoja {equipo.codigo_equipo}: '
                    'es el mismo equipo. Corrige la serie, déjala vacía o elige «No» '
                    'para registrarlo así.'
                ),
            }
    return {}


# ═════════════════════════════════════════════════════════════════
# Páginas base
# ═════════════════════════════════════════════════════════════════


def ingresos_de_equipo_qs():
    return IngresoEquipo.objects.filter(sede__in=SEDES_EQUIPOS)


def ingresos_operativos_qs():
    """Equipos del flujo normal de reparación, sin donaciones ni compras."""
    return ingresos_de_equipo_qs().exclude(
        estado__in=('donado', 'equipo_a_comprar')
    )


# Días que lleva un equipo en el taller: la etiqueta se pinta en ámbar desde
# DIAS_TALLER_AMBAR días y en rojo desde DIAS_TALLER_ROJO.
DIAS_TALLER_AMBAR = 8
DIAS_TALLER_ROJO = 15


def sigue_en_taller(ingreso):
    """¿El equipo sigue en el taller?

    Mismo criterio que la ventana «Equipos Pendientes en Taller»: en
    diagnóstico o en reparación sin salida, o reparado y pendiente de retiro.
    """
    salida = getattr(ingreso, 'salida', None)
    if salida is None:
        return ingreso.estado in ('ingresado', 'en_reparacion')
    return (
        salida.estado_reparacion == 'pendiente_retiro'
        and salida.fecha_retiro_real is None
    )


def fecha_ingreso_con_dias(fecha, hoy=None):
    """Fecha de ingreso con una etiqueta de los días que lleva en el taller."""
    hoy = hoy or date.today()
    dias = max((hoy - fecha).days, 0)
    if dias == 0:
        texto_dias, titulo = 'Hoy', 'Ingresó hoy'
    elif dias == 1:
        texto_dias, titulo = '1 día', 'Ingresó hace 1 día'
    else:
        texto_dias, titulo = f'{dias} días', f'Ingresó hace {dias} días'
    if dias >= DIAS_TALLER_ROJO:
        clase_color = ' dash-dias-taller--rojo'
    elif dias >= DIAS_TALLER_AMBAR:
        clase_color = ' dash-dias-taller--ambar'
    else:
        clase_color = ''
    return format_html(
        '<span class="dash-ingreso-dias">'
        '<span class="dash-ingreso-fecha">{}</span>'
        '<span class="dash-dias-taller{}" title="{}">{}</span>'
        '</span>',
        fecha.strftime('%d/%m/%Y'),
        clase_color,
        titulo,
        texto_dias,
    )


# Los equipos «A domicilio: Sí» van en su propia lista. La lista normal no los
# muestra; «todos» la usan los enlaces del ranking, perfiles y panel, que
# cuentan todos los equipos y deben cuadrar con lo que abren.
ALCANCE_DOMICILIO = 'domicilio'
ALCANCE_TODOS = 'todos'
# Solo la lista de ingresos: equipos que siguen en la oficina y los que ya salieron.
ALCANCE_OFICINA = 'oficina'
ALCANCE_FUERA = 'fuera'


def alcance_domicilio(request):
    alcance = (request.GET.get('alcance') or '').strip()
    return alcance if alcance in (ALCANCE_DOMICILIO, ALCANCE_TODOS) else ''


def filtrar_alcance_domicilio(qs, alcance, campo='a_domicilio'):
    if alcance == ALCANCE_DOMICILIO:
        return qs.filter(**{campo: 'si'})
    if alcance == ALCANCE_TODOS:
        return qs
    return qs.exclude(**{campo: 'si'})


def actividad_equipos_del_dia(dia):
    """Lo que pasó con los equipos en un día, para el apartado del inicio.

    - Ingresados: equipos que entraron ese día (llegan en diagnóstico).
    - Actualizados: equipos que ese día pasaron a En reparación, Reparación -
      Repuestos o Reparación - Cliente (fecha_alerta_reparacion). Solo se guarda
      el último cambio, así que un equipo que volvió a cambiar después sale en
      el día de su último cambio.
    - Finalizados: salidas con fecha de finalización ese día.
    - Fuera de la oficina: salidas cuyo cliente retiró el equipo ese día.
    """
    ingresados = list(
        ingresos_operativos_qs()
        .filter(fecha_ingreso=dia)
        .select_related('cliente', 'tecnico_encargado', 'salida')
        .order_by('-creado', '-pk')
    )
    actualizados = list(
        ingresos_de_equipo_qs()
        .filter(
            estado='en_reparacion',
            subestado_reparacion__in=SUBESTADOS_ALERTA_REPARACION,
            fecha_alerta_reparacion=dia,
            salida__isnull=True,
        )
        .select_related('cliente', 'tecnico_encargado', 'salida')
        .order_by('-actualizado', '-pk')
    )
    salidas = SalidaEquipo.objects.filter(ingreso__sede__in=SEDES_EQUIPOS).select_related(
        'ingreso', 'ingreso__cliente', 'ingreso__tecnico_encargado', 'tecnico_reparo',
    )
    finalizados = list(salidas.filter(fecha_salida=dia).order_by('-creado', '-pk'))
    fuera_oficina = list(
        salidas.filter(fecha_retiro_real=dia).order_by('-actualizado', '-pk')
    )
    return {
        'fecha': dia,
        'ingresados': ingresados,
        'actualizados': actualizados,
        'finalizados': finalizados,
        'fuera_oficina': fuera_oficina,
        'total': len(ingresados) + len(actualizados) + len(finalizados) + len(fuera_oficina),
    }


def actividad_ventas_del_dia(dia):
    """Ventas de producto de un día, para el apartado del inicio.

    Misma idea que actividad_equipos_del_dia: ventas registradas ese día
    (fecha de venta), separadas como en las listas de Ventas en pago completo
    y pago parcial, más las que se hicieron a domicilio. No incluye las ventas
    de equipos reacondicionados.
    """
    ventas = list(
        IngresoEquipo.objects
        .filter(sede='ventas', fecha_ingreso=dia)
        .exclude(productos_inventario__inventario_item__linea='reacondicionado')
        .select_related('cliente', 'tecnico_encargado')
        .prefetch_related('abonos', 'productos_inventario__inventario_item')
        .order_by('-creado', '-pk')
        .distinct()
    )
    completas, parciales = [], []
    for venta in ventas:
        venta.ad_productos = ', '.join(
            f'{rel.cantidad} x {rel.inventario_item.producto}'
            for rel in venta.productos_inventario.all()
        )
        venta.ad_parcial = _venta_con_pago_parcial(venta)
        (parciales if venta.ad_parcial else completas).append(venta)
    a_domicilio = [venta for venta in ventas if venta.a_domicilio == 'si']
    return {
        'fecha': dia,
        'ventas': ventas,
        'completas': completas,
        'parciales': parciales,
        'a_domicilio': a_domicilio,
        'total': len(ventas),
        'valor_total': sum((venta.valor_efectivo_a_cobrar for venta in ventas), D('0.00')),
    }


def filtrar_equipos_en_oficina(qs):
    """Equipos que siguen físicamente en la oficina.

    Quita los a domicilio, salvo los llevados a la oficina (finalizados con un
    estado de oficina), y los que ya salieron: salida de la oficina confirmada
    o entregados antes de que existiera la salida. Es la regla de la pestaña
    «Equipos en oficina» y del contador semanal del inicio.
    """
    return (qs.filter(~Q(a_domicilio='si') | Q(salida__finalizado_a_domicilio=False))
            .exclude(salida__fecha_retiro_real__isnull=False)
            .exclude(estado='entregado', salida__isnull=True))


def filtrar_equipos_fuera_de_oficina(qs):
    """Equipos que ya salieron de la oficina.

    Salida de la oficina confirmada (sin los finalizados en casa del cliente,
    que nunca estuvieron en la oficina) o entregados antes de que existiera la
    salida. Es la pestaña «Fuera de oficina» de la lista de equipos.
    """
    return qs.filter(
        Q(salida__fecha_retiro_real__isnull=False, salida__finalizado_a_domicilio=False)
        | (Q(estado='entregado', salida__isnull=True) & ~Q(a_domicilio='si'))
    )


DIAS_SEMANA = ('Lunes', 'Martes', 'Miércoles', 'Jueves', 'Viernes', 'Sábado', 'Domingo')


def lunes_de_semana(hoy, texto):
    """Lunes de la semana pedida con ?semana=AAAA-MM-DD (cualquier día de ella).

    Sin fecha, o con una que no se entiende, es la semana actual. Nunca pasa de
    la semana actual: las semanas futuras todavía no tienen movimiento.
    """
    actual = hoy - timedelta(days=hoy.weekday())
    try:
        dia = date.fromisoformat((texto or '').strip())
    except ValueError:
        return actual
    return min(dia - timedelta(days=dia.weekday()), actual)


# Un rango del calendario muestra como máximo estos días (dos meses).
MAX_DIAS_RANGO_OFICINA = 62


def rango_de_fechas(hoy, desde_txt, hasta_txt):
    """Rango del calendario Desde / Hasta (?desde=AAAA-MM-DD&hasta=AAAA-MM-DD).

    Devuelve (desde, hasta, recortado), o None si falta una fecha o no se
    entiende. Si vienen al revés se ordenan; «hasta» no pasa de hoy, y un rango
    de más de MAX_DIAS_RANGO_OFICINA días se recorta a los últimos.
    """
    try:
        desde = date.fromisoformat((desde_txt or '').strip())
        hasta = date.fromisoformat((hasta_txt or '').strip())
    except ValueError:
        return None
    if desde > hasta:
        desde, hasta = hasta, desde
    hasta = min(hasta, hoy)
    desde = min(desde, hasta)
    recortado = (hasta - desde).days + 1 > MAX_DIAS_RANGO_OFICINA
    if recortado:
        desde = hasta - timedelta(days=MAX_DIAS_RANGO_OFICINA - 1)
    return desde, hasta, recortado


def movimiento_semana_oficina(hoy, sedes, lunes=None, rango=None):
    """Contador semanal del inicio: de lunes a domingo, se reinicia cada lunes.

    Sin `lunes` es la semana actual; con él, esa semana (para ver semanas
    anteriores). Con `rango` (de rango_de_fechas) son los días de ese rango
    del calendario. «En oficina» siempre es el de hoy.

    - Entraron: equipos ingresados en la semana, sin los a domicilio (esos no
      llegan a la oficina).
    - Salieron: salidas de la oficina confirmadas en la semana, entraran
      cuando entraran. Los finalizados en casa del cliente no cuentan.
    - En oficina: los que siguen hoy en la oficina, de cualquier semana; el
      mismo número de la pestaña «Equipos en oficina».

    Cada día trae también la lista de equipos que entraron y salieron; el
    número del día es el largo de esa misma lista, así siempre cuadran.
    """
    lunes_actual = hoy - timedelta(days=hoy.weekday())
    if rango:
        desde, hasta, recortado = rango
        lunes = desde - timedelta(days=desde.weekday())
    else:
        lunes = lunes or lunes_actual
        desde, hasta, recortado = lunes, lunes + timedelta(days=6), False
    domingo = lunes + timedelta(days=6)
    ingresos = ingresos_operativos_qs().filter(sede__in=sedes)
    entradas = defaultdict(list)
    for ingreso in (
        ingresos.exclude(a_domicilio='si')
        .filter(fecha_ingreso__range=(desde, hasta))
        .select_related('cliente')
        .order_by('creado', 'pk')
    ):
        entradas[ingreso.fecha_ingreso].append(ingreso)
    salidas = defaultdict(list)
    for salida in (
        SalidaEquipo.objects
        .filter(
            ingreso__sede__in=sedes,
            finalizado_a_domicilio=False,
            fecha_retiro_real__range=(desde, hasta),
        )
        .select_related('ingreso__cliente')
        .order_by('actualizado', 'pk')
    ):
        salidas[salida.fecha_retiro_real].append(salida.ingreso)
    dias = []
    for i in range((hasta - desde).days + 1):
        fecha = desde + timedelta(days=i)
        nombre = DIAS_SEMANA[fecha.weekday()]
        lista_entraron = entradas.get(fecha, [])
        lista_salieron = salidas.get(fecha, [])
        dias.append({
            'nombre': nombre,
            'corto': nombre[:3],
            'fecha': fecha,
            'entraron': len(lista_entraron),
            'salieron': len(lista_salieron),
            'lista_entraron': lista_entraron,
            'lista_salieron': lista_salieron,
            'es_hoy': fecha == hoy,
            'futuro': fecha > hoy,
            # Solo se puede tocar un día ya vivido que tuvo movimiento.
            'tocable': fecha <= hoy and bool(lista_entraron or lista_salieron),
        })
    return {
        'lunes': lunes,
        'domingo': domingo,
        # Días que se cuentan: la semana, o el rango del calendario.
        'desde': desde,
        'hasta': hasta,
        'es_rango': bool(rango),
        # Lo que trae el calendario: nunca un día después de hoy.
        'hasta_calendario': min(hasta, hoy),
        'hoy': hoy,
        'recortado': recortado,
        'max_dias_rango': MAX_DIAS_RANGO_OFICINA,
        'es_actual': not rango and lunes == lunes_actual,
        'es_pasada': not rango and lunes == lunes_actual - timedelta(days=7),
        'anterior': lunes - timedelta(days=7),
        # No hay «siguiente» desde la semana actual.
        'siguiente': lunes + timedelta(days=7) if lunes < lunes_actual else None,
        'dias': dias,
        'entraron': sum(d['entraron'] for d in dias),
        'salieron': sum(d['salieron'] for d in dias),
        'en_oficina': filtrar_equipos_en_oficina(ingresos).count(),
    }


def contador_semana_oficina(request, hoy, lunes=None, rango=None):
    """Contador semanal según quién lo ve.

    El administrador y la asistente de caja ven Guayaquil y Quito juntos, con el
    detalle de cada sede; los demás, solo la sede de su sesión. `lunes` elige la semana y `rango`,
    el rango del calendario.
    """
    if es_admin(request.user) or es_asistente_caja(request.user):
        contador = movimiento_semana_oficina(hoy, SEDES_EQUIPOS, lunes, rango)
        contador['sede'] = ''
        contador['por_sede'] = [
            {'nombre': nombre, **movimiento_semana_oficina(hoy, (sede,), lunes, rango)}
            for sede, nombre in (('guayaquil', 'Guayaquil'), ('quito', 'Quito'))
        ]
        return contador
    sede = (request.session.get('sede_actual') or '').strip().lower()
    sedes = (sede,) if sede in SEDES_EQUIPOS else SEDES_EQUIPOS
    contador = movimiento_semana_oficina(hoy, sedes, lunes, rango)
    contador['sede'] = sede if sede in SEDES_EQUIPOS else ''
    contador['por_sede'] = []
    return contador


def contador_oficina_pedido(request, hoy):
    """Contador del inicio según la URL: ?desde=&hasta= (calendario) o
    ?semana= (flechas). Devuelve (contador, se_pidio_algo)."""
    rango = rango_de_fechas(hoy, request.GET.get('desde'), request.GET.get('hasta'))
    semana = request.GET.get('semana')
    contador = contador_semana_oficina(
        request, hoy, None if rango else lunes_de_semana(hoy, semana), rango,
    )
    return contador, bool(rango or semana)


@login_required
def semana_oficina(request):
    """Solo el apartado «Equipos en oficina» de una semana o de un rango, para
    cambiarlo en el inicio sin recargar toda la página."""
    contador, _ = contador_oficina_pedido(request, date.today())
    return render(request, 'includes/semana_oficina.html', {
        'semana_oficina': contador,
        'semana_abierta': True,
    })


def home(request):
    if request.user.is_authenticated:
        return redirect('econotec:bienvenida')
    return redirect('login')


@login_required
def bienvenida(request):
    """Dashboard de inicio."""
    hoy = date.today()
    mes_actual = hoy.month
    ano_actual = hoy.year
    ingresos_equipos = ingresos_de_equipo_qs()

    stats = {
        'total_ingresos': ingresos_equipos.count(),
        'ingresos_mes': ingresos_equipos.filter(
            fecha_ingreso__year=ano_actual, fecha_ingreso__month=mes_actual,
        ).count(),
        'total_salidas': SalidaEquipo.objects.count(),
        'salidas_mes': SalidaEquipo.objects.filter(
            fecha_salida__year=ano_actual, fecha_salida__month=mes_actual,
        ).count(),
        'salidas_fisicas_confirmadas': SalidaEquipo.objects.filter(
            ingreso__sede__in=SEDES_EQUIPOS,
            fecha_retiro_real__isnull=False,
        ).count(),
        'total_clientes': Cliente.objects.count(),
        'pendientes_retiro': ingresos_equipos.filter(
            estado__in=['ingresado', 'en_reparacion'],
            salida__isnull=True,
        ).count() + SalidaEquipo.objects.filter(
            ingreso__sede__in=SEDES_EQUIPOS,
            estado_reparacion='pendiente_retiro',
            fecha_retiro_real__isnull=True,
        ).count(),
    }
    salidas_equipos = SalidaEquipo.objects.filter(ingreso__sede__in=SEDES_EQUIPOS)
    ingresos_por_sede = dict(
        ingresos_equipos
        .values('sede')
        .annotate(total=Count('id'))
        .values_list('sede', 'total')
    )
    salidas_por_sede = dict(
        salidas_equipos
        .values('ingreso__sede')
        .annotate(total=Count('id'))
        .values_list('ingreso__sede', 'total')
    )
    resumen_movimientos = {
        'ingresos': {
            'guayaquil': ingresos_por_sede.get('guayaquil', 0),
            'quito': ingresos_por_sede.get('quito', 0),
            'total': stats['total_ingresos'],
        },
        'salidas': {
            'guayaquil': salidas_por_sede.get('guayaquil', 0),
            'quito': salidas_por_sede.get('quito', 0),
            'total': salidas_equipos.count(),
        },
    }
    resumen_movimientos['total_general'] = (
        resumen_movimientos['ingresos']['total'] + resumen_movimientos['salidas']['total']
    )

    # ── Equipos más ingresados ──────────────────────────────
    qs_equipos = (
        ingresos_equipos.values('tipo_equipo', 'tipo_equipo_otro')
        .annotate(total=Count('id'))
        .order_by('-total')
    )
    
    dict_tipos = dict(TIPOS_EQUIPO)
    equipos_stats = []
    
    # We might have multiple "otro" with different text, they are already grouped by (tipo_equipo, tipo_equipo_otro)
    for row in qs_equipos:
        if row['tipo_equipo'] == 'otro' and row['tipo_equipo_otro']:
            nombre = row['tipo_equipo_otro'].title()
        else:
            nombre = dict_tipos.get(row['tipo_equipo'], row['tipo_equipo']).title()
            
        # To avoid duplicates if casing differs in 'otro'
        found = False
        for stat in equipos_stats:
            if stat['nombre'].lower() == nombre.lower():
                stat['total'] += row['total']
                found = True
                break
        if not found:
            equipos_stats.append({'nombre': nombre, 'total': row['total']})
            
    # Re-sort and take top 5
    equipos_stats.sort(key=lambda x: x['total'], reverse=True)
    equipos_top = equipos_stats[:5]

    # ── Alertas: dos tipos independientes ────────────────────────
    es_admin_user = es_admin(request.user)

    # 1. Equipos demorados en diagnóstico (4+ días sin diagnosticar)
    demorados_qs = equipos_demorados_qs(usuario=None)

    demorados = []
    for ing in demorados_qs[:10]:
        demorados.append({
            'ingreso': ing,
            'dias': dias_en_taller(ing, hoy=hoy),
            'wa_link': whatsapp_link_demora(ing),
        })

    # 2. Salidas con bodegaje pendiente (5+ días sin que el cliente venga)
    bodegaje_qs = salidas_bodegaje_qs(usuario=None)

    bodegajes = []
    for sal in bodegaje_qs[:10]:
        bod = sal.calcular_bodegaje(hoy=hoy)
        bodegajes.append({
            'salida': sal,
            'ingreso': sal.ingreso,
            'dias_desde_salida': dias_desde_inicio_bodegaje(sal, hoy=hoy),
            'bodegaje_dias': bod['dias'],
            'bodegaje_monto': bod['monto'],
            'wa_link': whatsapp_link_bodegaje(sal),
        })

    # 3. Equipos detenidos en reparación, espera de cliente o espera de repuesto
    reparacion_tecnico_qs = IngresoEquipo.objects.none()
    if es_tecnico(request.user) and not es_admin_user:
        reparacion_tecnico_qs = equipos_reparacion_demorada_qs(
            usuario=request.user,
            umbral_dias=UMBRAL_DIAS_REPARACION_TECNICO,
        )

    # Todos los roles ven la alerta; admin y asesoras, además, con el
    # reporte y las observaciones de cada equipo.
    reparacion_admin_con_obs = puede_ver_reparacion_demorada(request.user)
    reparacion_admin_qs = equipos_reparacion_demorada_qs(
        usuario=None,
        umbral_dias=UMBRAL_DIAS_REPARACION_ADMIN,
    ).select_related('reporte_por').prefetch_related('observaciones')  # reporte y botón "Observaciones" de la alerta

    def _items_reparacion(qs):
        return [{
            'ingreso': ing,
            'dias': dias_en_estado_reparacion(ing, hoy=hoy),
            'desde': ing.fecha_alerta_reparacion,
            'estado': ing.subestado_visual_display or ing.estado_visual_display,
            'escalado_admin': dias_en_estado_reparacion(ing, hoy=hoy) >= UMBRAL_DIAS_REPARACION_ADMIN,
        } for ing in qs[:10]]

    reparacion_tecnico = _items_reparacion(reparacion_tecnico_qs)
    reparacion_admin = _items_reparacion(reparacion_admin_qs)

    # 3b. Equipos de prueba (Revisión) con 5 días o más: solo admin.
    equipos_prueba_admin = []
    if es_admin_user:
        equipos_prueba_admin = [
            {'salida': salida, 'ingreso': salida.ingreso, 'dias': avisos_revision.dias_en_subestado(salida)}
            for salida in avisos_revision.equipos_prueba_demorados_qs().prefetch_related('ingreso__observaciones')
        ]

    # 1b. Diagnósticos silenciados
    from datetime import timedelta as _td
    fecha_limite_diag = date.today() - _td(days=UMBRAL_DIAS_DIAGNOSTICO)
    qs_diag_silenciados = (
        IngresoEquipo.objects
        .select_related('cliente', 'tecnico_encargado')
        .filter(fecha_ingreso__lte=fecha_limite_diag)
        .filter(estado='ingresado')
        .filter(salida__isnull=True)
        .filter(diagnostico_silenciado=True)
    )
    # No filtramos por usuario para los técnicos, ven todo
    
    demorados_silenciados = []
    for ing in qs_diag_silenciados:
        demorados_silenciados.append({
            'ingreso': ing,
            'dias': dias_en_taller(ing, hoy=hoy),
        })

    # 2b. Bodegajes silenciados
    fecha_limite_bod = date.today() - _td(days=UMBRAL_DIAS_BODEGAJE)
    qs_bod_silenciados = (
        filtrar_plazo_bodegaje_vencido(SalidaEquipo.objects, fecha_limite_bod)
        .select_related('ingreso', 'ingreso__cliente', 'ingreso__tecnico_encargado', 'tecnico_reparo')
        .filter(fecha_retiro_real__isnull=True)
        .filter(bodegaje_silenciado=True)
    )
    # No filtramos por usuario para los técnicos, ven todo
    
    bodegajes_silenciados = []
    for sal in qs_bod_silenciados:
        bod = sal.calcular_bodegaje(hoy=hoy)
        bodegajes_silenciados.append({
            'salida': sal,
            'ingreso': sal.ingreso,
            'dias_desde_salida': dias_desde_inicio_bodegaje(sal, hoy=hoy),
            'bodegaje_dias': bod['dias'],
            'bodegaje_monto': bod['monto'],
        })
    # ── Top Clientes ──────────────────────────────
    clientes_top = (
        Cliente.objects
        .annotate(total_ingresos=Count('ingresos', filter=Q(ingresos__sede__in=SEDES_EQUIPOS)))
        .filter(total_ingresos__gt=0)
        .order_by('-total_ingresos')[:5]
    )

    ctx = {
        'usuario': request.user,
        'es_admin': es_admin_user,
        'ingreso_registrado': _aviso_ingreso_registrado(request),
        'stats': stats,
        'resumen_movimientos': resumen_movimientos,
        'equipos_top': equipos_top,
        'clientes_top': clientes_top,
        'demorados': demorados,
        'demorados_total': demorados_qs.count(),
        'demorados_silenciados': demorados_silenciados,
        'bodegajes': bodegajes,
        'bodegajes_total': bodegaje_qs.count(),
        'bodegajes_silenciados': bodegajes_silenciados,
        'total_silenciados': len(demorados_silenciados) + len(bodegajes_silenciados),
        'reparacion_tecnico': reparacion_tecnico,
        'reparacion_tecnico_total': reparacion_tecnico_qs.count(),
        'reparacion_admin': reparacion_admin,
        'reparacion_admin_total': reparacion_admin_qs.count(),
        'reparacion_admin_con_obs': reparacion_admin_con_obs,
        'equipos_prueba_admin': equipos_prueba_admin,
        'dias_alerta_equipo_prueba': avisos_revision.DIAS_ALERTA_EQUIPO_PRUEBA,
        'umbral_diagnostico': UMBRAL_DIAS_DIAGNOSTICO,
        'umbral_bodegaje': UMBRAL_DIAS_BODEGAJE,
        'umbral_reparacion_tecnico': UMBRAL_DIAS_REPARACION_TECNICO,
        'umbral_reparacion_admin': UMBRAL_DIAS_REPARACION_ADMIN,
        'costo_bodegaje_dia': COSTO_BODEGAJE_DIA,
        'actividad_hoy': actividad_equipos_del_dia(hoy),
        'actividad_ayer': actividad_equipos_del_dia(hoy - timedelta(days=1)),
        'ventas_hoy': actividad_ventas_del_dia(hoy),
        'ventas_ayer': actividad_ventas_del_dia(hoy - timedelta(days=1)),
    }
    # Al llegar con ?semana= o ?desde=&hasta= el apartado ya va abierto.
    ctx['semana_oficina'], ctx['semana_abierta'] = contador_oficina_pedido(request, hoy)
    return render(request, 'bienvenida.html', ctx)

@login_required
def dashboard_details(request, tipo):
    """Devuelve el HTML parcial para el modal del dashboard."""
    hoy = date.today()
    mes_actual = hoy.month
    ano_actual = hoy.year

    titulo = ""
    columnas = []
    filas = []
    tipos_disponibles = {}
    es_modal_clientes = tipo == 'clientes'

    link_ver_todos = ""

    def estado_ingreso_para_modal(ingreso):
        return ingreso.estado_visual_display

    sedes_dashboard = {
        'guayaquil': ('Guayaquil', 'G'),
        'quito': ('Quito', 'U'),
    }

    def dinero_modal(valor):
        if valor is None:
            return '—'
        return f'${valor:.2f}'

    def boton_modal(url, texto, clase):
        return format_html(
            '<a href="{}" class="badge {} dashboard-modal-action">{}</a>',
            url,
            clase,
            texto,
        )

    def agregar_fila(
        valores,
        *,
        codigo='',
        sedes=(),
        tipos=(),
        texto_busqueda='',
        fecha_orden=None,
        clave_orden='',
        destacar_codigo=True,
    ):
        etiquetas_tipo = []
        for etiqueta in tipos:
            etiqueta = str(etiqueta or '').strip()
            if not etiqueta:
                continue
            tipos_disponibles[etiqueta.casefold()] = etiqueta
            etiquetas_tipo.append(etiqueta)

        filas.append({
            'celdas': [
                {
                    'label': columnas[indice],
                    'valor': valor,
                    'es_codigo': destacar_codigo and indice == 0,
                }
                for indice, valor in enumerate(valores)
            ],
            'codigo': codigo,
            'sedes': '|||'.join(sede for sede in sedes if sede),
            'tipos': '|||'.join(etiquetas_tipo),
            'busqueda': texto_busqueda,
            'orden_fecha': fecha_orden.isoformat() if fecha_orden else '',
            'orden_codigo': clave_orden or codigo,
        })

    if tipo == 'equipos_total':
        titulo = "Total de Equipos Ingresados"
        link_ver_todos = f"{reverse('econotec:ingreso_lista')}?alcance={ALCANCE_TODOS}"
        qs = ingresos_de_equipo_qs().select_related('cliente', 'salida').order_by(
            '-fecha_ingreso', '-creado',
        )
        columnas = ['Código', 'Cliente', 'Equipo', 'Fecha Ingreso', 'Estado', 'Acción']
        for eq in qs:
            btn = boton_modal(
                reverse('econotec:ingreso_detalle', kwargs={'pk': eq.pk}),
                'Ver detalles',
                'badge-ingresado',
            )
            agregar_fila(
                [
                    eq.codigo_equipo,
                    eq.cliente.nombres,
                    eq.tipo_equipo_display,
                    eq.fecha_ingreso.strftime('%d/%m/%Y'),
                    estado_ingreso_para_modal(eq),
                    btn,
                ],
                codigo=eq.codigo_equipo,
                sedes=(eq.sede,),
                tipos=(eq.tipo_equipo_display,),
                texto_busqueda=(
                    f'{eq.codigo_equipo} {eq.cliente.nombres} '
                    f'{eq.tipo_equipo_display} {eq.marca} {eq.modelo_serie_detalle} '
                    f'{estado_ingreso_para_modal(eq)}'
                ),
                fecha_orden=eq.fecha_ingreso,
            )

    elif tipo.startswith('ingresos_sede_'):
        sede = tipo.replace('ingresos_sede_', '', 1)
        sede_nombre, sede_codigo = sedes_dashboard.get(sede, ('Sede', ''))
        titulo = f"Ingresos de Equipo {sede_nombre} ({sede_codigo})"
        qs = (
            ingresos_de_equipo_qs()
            .select_related('cliente', 'tecnico_encargado', 'salida')
            .filter(sede=sede)
            .order_by('-fecha_ingreso', '-creado')
        )
        columnas = ['Código', 'Cliente', 'Equipo', 'Fecha', 'Técnico', 'Estado', 'Valor', 'Acción']
        for eq in qs:
            btn = boton_modal(
                reverse('econotec:ingreso_detalle', kwargs={'pk': eq.pk}),
                'Ver detalle',
                'badge-ingresado',
            )
            estado = estado_ingreso_para_modal(eq)
            agregar_fila(
                [
                    eq.codigo_equipo,
                    eq.cliente.nombres,
                    f'{eq.tipo_equipo_display} — {eq.marca} {eq.modelo_serie_detalle}',
                    eq.fecha_ingreso.strftime('%d/%m/%Y'),
                    eq.tecnico_encargado_nombre or '—',
                    estado,
                    dinero_modal(eq.valor_acordado),
                    btn,
                ],
                codigo=eq.codigo_equipo,
                sedes=(eq.sede,),
                tipos=(eq.tipo_equipo_display,),
                texto_busqueda=(
                    f'{eq.codigo_equipo} {eq.cliente.nombres} {eq.tipo_equipo_display} '
                    f'{eq.marca} {eq.modelo_serie_detalle} '
                    f'{eq.tecnico_encargado_nombre} {estado}'
                ),
                fecha_orden=eq.fecha_ingreso,
            )

    elif tipo == 'ingresos_mes':
        titulo = f"Ingresos del Mes ({hoy.strftime('%B %Y').capitalize()})"
        link_ver_todos = f"{reverse('econotec:ingreso_lista')}?alcance={ALCANCE_TODOS}"
        qs = ingresos_de_equipo_qs().select_related('cliente', 'salida').filter(
            fecha_ingreso__year=ano_actual, fecha_ingreso__month=mes_actual
        ).order_by('-fecha_ingreso', '-creado')
        columnas = ['Código', 'Cliente', 'Equipo', 'Fecha Ingreso', 'Estado', 'Acción']
        for eq in qs:
            btn = boton_modal(
                reverse('econotec:ingreso_detalle', kwargs={'pk': eq.pk}),
                'Ver detalles',
                'badge-ingresado',
            )
            estado = estado_ingreso_para_modal(eq)
            agregar_fila(
                [
                    eq.codigo_equipo,
                    eq.cliente.nombres,
                    eq.tipo_equipo_display,
                    eq.fecha_ingreso.strftime('%d/%m/%Y'),
                    estado,
                    btn,
                ],
                codigo=eq.codigo_equipo,
                sedes=(eq.sede,),
                tipos=(eq.tipo_equipo_display,),
                texto_busqueda=(
                    f'{eq.codigo_equipo} {eq.cliente.nombres} '
                    f'{eq.tipo_equipo_display} {eq.marca} {eq.modelo_serie_detalle} {estado}'
                ),
                fecha_orden=eq.fecha_ingreso,
            )

    elif tipo == 'pendientes':
        titulo = "Equipos Pendientes en Taller"
        link_ver_todos = f"{reverse('econotec:ingreso_lista')}?alcance={ALCANCE_TODOS}"
        ingresos = list(ingresos_de_equipo_qs().select_related('cliente').filter(
            estado__in=['ingresado', 'en_reparacion'],
            salida__isnull=True,
        ))
        salidas = list(SalidaEquipo.objects.select_related('ingreso__cliente').filter(
            ingreso__sede__in=SEDES_EQUIPOS,
            estado_reparacion='pendiente_retiro',
            fecha_retiro_real__isnull=True,
        ))
        # La fecha de ingreso dice desde cuándo está el equipo en el taller,
        # y la cuenta de días, cuánto tiempo lleva ahí hasta hoy.
        columnas = ['Código', 'Cliente', 'Equipo', 'Ingreso · Días en taller', 'Fase', 'Estado', 'Acción']

        for eq in ingresos:
            btn = boton_modal(
                reverse('econotec:ingreso_detalle', kwargs={'pk': eq.pk}),
                'Ver detalles',
                'badge-ingresado',
            )
            estado = estado_ingreso_para_modal(eq)
            agregar_fila(
                [
                    eq.codigo_equipo,
                    eq.cliente.nombres,
                    eq.tipo_equipo_display,
                    fecha_ingreso_con_dias(eq.fecha_ingreso, hoy),
                    'En proceso',
                    estado,
                    btn,
                ],
                codigo=eq.codigo_equipo,
                sedes=(eq.sede,),
                tipos=(eq.tipo_equipo_display,),
                texto_busqueda=(
                    f'{eq.codigo_equipo} {eq.cliente.nombres} '
                    f'{eq.tipo_equipo_display} {eq.marca} {eq.modelo_serie_detalle} {estado}'
                ),
                fecha_orden=eq.fecha_ingreso,
            )
        for sal in salidas:
            eq = sal.ingreso
            btn = boton_modal(
                reverse('econotec:ingreso_detalle', kwargs={'pk': eq.pk}),
                'Ver detalles',
                'badge-ingresado',
            )
            agregar_fila(
                [
                    eq.codigo_equipo,
                    eq.cliente.nombres,
                    eq.tipo_equipo_display,
                    fecha_ingreso_con_dias(eq.fecha_ingreso, hoy),
                    'Terminado',
                    'Listo (pendiente de retiro)',
                    btn,
                ],
                codigo=eq.codigo_equipo,
                sedes=(eq.sede,),
                tipos=(eq.tipo_equipo_display,),
                texto_busqueda=(
                    f'{eq.codigo_equipo} {eq.cliente.nombres} '
                    f'{eq.tipo_equipo_display} {eq.marca} {eq.modelo_serie_detalle} '
                    'Terminado listo pendiente de retiro'
                ),
                fecha_orden=sal.fecha_salida,
            )

    elif tipo == 'salidas_mes':
        titulo = f"Equipos Finalizados del Mes ({hoy.strftime('%B %Y').capitalize()})"
        link_ver_todos = f"{reverse('econotec:salida_lista')}?alcance={ALCANCE_TODOS}"
        qs = SalidaEquipo.objects.select_related('ingreso__cliente').filter(
            ingreso__sede__in=SEDES_EQUIPOS,
            fecha_salida__year=ano_actual, fecha_salida__month=mes_actual
        ).order_by('-fecha_salida', '-creado')
        columnas = ['Código', 'Cliente', 'Equipo', 'Fecha de finalización', 'Resultado', 'Acción']
        for sal in qs:
            eq = sal.ingreso
            btn = boton_modal(
                reverse('econotec:salida_imprimir', kwargs={'pk': sal.pk}),
                'Ver PDF',
                'badge-entregado',
            )
            resultado = sal.estado_operativo_display
            agregar_fila(
                [
                    eq.codigo_equipo,
                    eq.cliente.nombres,
                    eq.tipo_equipo_display,
                    sal.fecha_salida.strftime('%d/%m/%Y'),
                    resultado,
                    btn,
                ],
                codigo=eq.codigo_equipo,
                sedes=(eq.sede,),
                tipos=(eq.tipo_equipo_display,),
                texto_busqueda=(
                    f'{eq.codigo_equipo} {eq.cliente.nombres} '
                    f'{eq.tipo_equipo_display} {eq.marca} {eq.modelo_serie_detalle} {resultado}'
                ),
                fecha_orden=sal.fecha_salida,
            )

    elif tipo.startswith('salidas_sede_'):
        sede = tipo.replace('salidas_sede_', '', 1)
        sede_nombre, sede_codigo = sedes_dashboard.get(sede, ('Sede', ''))
        titulo = f"Equipos Finalizados {sede_nombre} ({sede_codigo})"
        qs = (
            SalidaEquipo.objects
            .select_related('ingreso', 'ingreso__cliente', 'tecnico_reparo')
            .filter(ingreso__sede=sede)
            .order_by('-fecha_salida', '-creado')
        )
        columnas = ['Código', 'Cliente', 'Equipo', 'Fecha', 'Técnico', 'Resultado', 'Cobrado', 'Acción']
        for sal in qs:
            eq = sal.ingreso
            btn = boton_modal(
                reverse('econotec:salida_imprimir', kwargs={'pk': sal.pk}),
                'Ver PDF',
                'badge-entregado',
            )
            tecnico = sal.tecnico_reparo.get_username() if sal.tecnico_reparo else '—'
            resultado = sal.estado_operativo_display
            agregar_fila(
                [
                    eq.codigo_equipo,
                    eq.cliente.nombres,
                    f'{eq.tipo_equipo_display} — {eq.marca} {eq.modelo_serie_detalle}',
                    sal.fecha_salida.strftime('%d/%m/%Y'),
                    tecnico,
                    resultado,
                    dinero_modal(sal.valor_final_cobrado),
                    btn,
                ],
                codigo=eq.codigo_equipo,
                sedes=(eq.sede,),
                tipos=(eq.tipo_equipo_display,),
                texto_busqueda=(
                    f'{eq.codigo_equipo} {eq.cliente.nombres} {eq.tipo_equipo_display} '
                    f'{eq.marca} {eq.modelo_serie_detalle} {tecnico} {resultado}'
                ),
                fecha_orden=sal.fecha_salida,
            )

    elif tipo == 'clientes':
        titulo = "Directorio de Clientes"
        link_ver_todos = ""
        columnas = ['Nombre / Razón Social', 'Cédula / RUC', 'WhatsApp', 'Email', 'Equipos']
        etiquetas_tipo = dict(TIPOS_EQUIPO)
        equipos_por_cliente = {}

        ingresos_cliente = (
            ingresos_de_equipo_qs()
            .values(
                'cliente_id',
                'sede',
                'numero_equipo',
                'tipo_equipo',
                'tipo_equipo_otro',
                'fecha_ingreso',
            )
            .order_by('cliente_id', '-fecha_ingreso', '-creado', '-id')
        )
        for equipo in ingresos_cliente:
            sede = equipo['sede']
            numero = equipo['numero_equipo']
            if sede == 'ventas':
                codigo = f'P{numero:03d}'
            else:
                codigo = f"{SEDE_PREFIJOS.get(sede, '?')}{numero}"

            tipo = equipo['tipo_equipo']
            tipo_nombre = (
                equipo['tipo_equipo_otro']
                if tipo == 'otro' and equipo['tipo_equipo_otro']
                else etiquetas_tipo.get(tipo, tipo)
            )
            equipos_por_cliente.setdefault(equipo['cliente_id'], []).append({
                'codigo': codigo,
                'sede': sede,
                'tipo': tipo_nombre,
                'fecha_ingreso': equipo['fecha_ingreso'],
            })

        qs = Cliente.objects.only('id', 'nombres', 'cedula', 'whatsapp', 'correo').order_by('nombres', 'id')
        for cli in qs:
            equipos = equipos_por_cliente.get(cli.id, [])
            codigos = [equipo['codigo'] for equipo in equipos]
            sedes = sorted({equipo['sede'] for equipo in equipos})
            tipos = sorted({equipo['tipo'] for equipo in equipos}, key=str.casefold)
            codigos_resumen = ', '.join(codigos[:6]) or 'Sin equipos'
            if len(codigos) > 6:
                codigos_resumen += f' · +{len(codigos) - 6}'
            agregar_fila(
                [
                    cli.nombres,
                    cli.cedula,
                    cli.whatsapp or '—',
                    cli.correo or '—',
                    codigos_resumen,
                ],
                codigo=' '.join(codigos),
                sedes=sedes,
                tipos=tipos,
                texto_busqueda=' '.join([
                    cli.nombres,
                    cli.cedula,
                    cli.whatsapp or '',
                    cli.correo or '',
                    *codigos,
                    *tipos,
                ]),
                fecha_orden=equipos[0]['fecha_ingreso'] if equipos else None,
                clave_orden=cli.nombres,
                destacar_codigo=False,
            )

    if es_modal_clientes:
        filas.sort(key=lambda fila: fila['orden_codigo'].casefold())
    else:
        filas.sort(
            key=lambda fila: (fila['orden_fecha'], fila['orden_codigo']),
            reverse=True,
        )

    ctx = {
        'titulo': titulo,
        'columnas': columnas,
        'filas': filas,
        'total_filas': len(filas),
        'tipos_filtro': sorted(tipos_disponibles.values(), key=str.casefold),
        'es_modal_clientes': es_modal_clientes,
        'link_ver_todos': link_ver_todos,
    }
    return HttpResponse(render_to_string('includes/dashboard_modal_content.html', ctx))

@login_required
def ayuda(request):
    return render(request, 'ayuda.html')


@login_required
def reproductor_musica(request):
    """Mini-reproductor de música de YouTube para técnicos."""
    return render(request, 'musica.html')


INVENTARIO_SEDES = {
    'guayaquil': 'Guayaquil',
    'quito': 'Quito',
}

INVENTARIO_UBICACIONES_POR_SEDE = {
    'guayaquil': (
        ('guayaquil_norte', 'Guayaquil - Norte'),
        ('guayaquil_centro', 'Guayaquil - Centro'),
    ),
    'quito': (
        ('quito', 'Quito'),
    ),
}

INVENTARIO_UBICACIONES_LABELS = {
    valor: etiqueta
    for opciones in INVENTARIO_UBICACIONES_POR_SEDE.values()
    for valor, etiqueta in opciones
}

INVENTARIO_CATEGORIAS = {
    'impresora': {
        'nombre': 'Impresora',
        'tipos': (
            ('impresora-laser', 'Impresora Laser'),
            ('impresora-inyeccion', 'Impresora Inyección'),
        ),
    },
    'computadora': {
        'nombre': 'Computadora',
        'tipos': (
            ('pc', 'PC'),
            ('laptops', 'Laptops'),
        ),
    },
    'consola': {
        'nombre': 'Consola',
        'tipos': (
            ('consola-de-mesa', 'consola de mesa'),
            ('portatil', 'Portatil'),
        ),
    },
    'celular': {
        'nombre': 'Celular',
        'tipos': (
            ('celular', 'Celular'),
        ),
    },
    'tablet': {
        'nombre': 'Tablet',
        'tipos': (
            ('tablet', 'Tablet'),
        ),
    },
    'mando': {
        'nombre': 'Mando',
        'tipos': (
            ('mando', 'Mando'),
        ),
    },
    # El slug se conserva (direcciones y registros viejos); solo cambia el nombre.
    'otros-equipos-materiales': {
        'nombre': 'Venta de productos',
        'tipos': (
            ('otros-equipos-materiales', 'Venta de productos'),
        ),
    },
}


# El inventario reacondicionado no se divide por tipo: cada categoría tiene una
# sola tabla (Impresora, Computadora, Consola...), sin láser/inyección ni PC/laptops.
# En reacondicionado la última categoría sigue llamándose «Otros equipos/materiales».
INVENTARIO_NOMBRES_REACONDICIONADO = {
    'otros-equipos-materiales': 'Otros equipos/materiales',
}
INVENTARIO_CATEGORIAS_REACONDICIONADO = {
    slug: {
        'nombre': INVENTARIO_NOMBRES_REACONDICIONADO.get(slug, info['nombre']),
        'tipos': ((slug, INVENTARIO_NOMBRES_REACONDICIONADO.get(slug, info['nombre'])),),
    }
    for slug, info in INVENTARIO_CATEGORIAS.items()
}


def _inventario_categorias(linea='producto'):
    if linea == 'reacondicionado':
        return INVENTARIO_CATEGORIAS_REACONDICIONADO
    return INVENTARIO_CATEGORIAS


# Dos inventarios con la misma estructura de sedes y categorías. El de producto
# conserva sus direcciones de siempre (/inventario/<sede>/...); el de equipos
# reacondicionados vive en /inventario/reacondicionado/<sede>/...
INVENTARIO_LINEAS = {
    'producto': {
        'slug': 'producto',
        'nombre': 'Inventario de producto',
        'corto': 'Producto',
        'icono': '📦',
        'ruta': 'inventario',
    },
    'reacondicionado': {
        'slug': 'reacondicionado',
        'nombre': 'Inventario reacondicionado',
        'corto': 'Reacondicionado',
        'icono': '🔧',
        'ruta': 'inventario_reacondicionado',
    },
}


def _inventario_linea(linea):
    return INVENTARIO_LINEAS.get(linea) or INVENTARIO_LINEAS['producto']


def _inventario_urls(linea, sede='', categoria='', tipo=''):
    """Enlaces del inventario de una línea (producto o reacondicionado)."""
    info = _inventario_linea(linea)
    urls = {
        'inicio': reverse('econotec:inventario_menu'),
        'menu': reverse(f'econotec:inventario_{info["slug"]}'),
    }
    if sede and categoria:
        urls['categoria'] = reverse(
            f'econotec:{info["ruta"]}_categoria',
            kwargs={'sede': sede, 'categoria': categoria},
        )
        if tipo:
            kwargs = {'sede': sede, 'categoria': categoria, 'tipo': tipo}
            urls['tabla'] = reverse(f'econotec:{info["ruta"]}_tabla', kwargs=kwargs)
            urls['registrar'] = reverse(f'econotec:{info["ruta"]}_registrar', kwargs=kwargs)
            urls['exportar'] = reverse(f'econotec:{info["ruta"]}_export', kwargs=kwargs)
    return urls


def _inventario_tipo_por_slug(categoria_info, tipo_slug):
    for slug, nombre in categoria_info['tipos']:
        if slug == tipo_slug:
            return {'slug': slug, 'nombre': nombre}
    return None


def _inventario_ubicaciones_para_sede(sede_slug):
    return INVENTARIO_UBICACIONES_POR_SEDE.get(sede_slug, ())


def _texto_inventario_item_busqueda(item):
    ubicacion_label = INVENTARIO_UBICACIONES_LABELS.get(
        item.ubicacion,
        item.get_ubicacion_display(),
    )
    return ' '.join(str(valor or '') for valor in (
        item.producto,
        item.codigo,
        item.marca,
        item.modelo,
        item.serie,
        item.estado,
        item.get_estado_display(),
        item.causa_no_disponible,
        item.get_causa_no_disponible_display(),
        item.ubicacion,
        item.get_ubicacion_display(),
        ubicacion_label,
        item.observacion,
    ))


def _puede_gestionar_inventario(user):
    return puede_gestionar_inventario(user)


def _puede_notificar_admin_inventario(user):
    return es_tecnico(user) or es_asesor(user)


def _inventario_listado_filtrado(request, sede_slug, categoria_slug, tipo_slug, linea='producto'):
    filtro_q = (request.GET.get('q') or '').strip()
    estado_filtro = (request.GET.get('estado') or '').strip()
    ubicacion_filtro = (request.GET.get('ubicacion') or '').strip()
    estado_valores = {valor for valor, _ in InventarioItem.ESTADOS}
    ubicaciones_opciones = _inventario_ubicaciones_para_sede(sede_slug)
    ubicacion_valores = {valor for valor, _ in ubicaciones_opciones}

    if estado_filtro not in estado_valores:
        estado_filtro = ''
    if ubicacion_filtro not in ubicacion_valores:
        ubicacion_filtro = ''

    items_qs = (
        InventarioItem.objects
        .filter(linea=linea, sede=sede_slug, categoria=categoria_slug, tipo=tipo_slug)
        .select_related('registrado_por')
        .order_by('-creado')
    )
    total_general = items_qs.count()

    if estado_filtro:
        items_qs = items_qs.filter(estado=estado_filtro)
    if ubicacion_filtro:
        items_qs = items_qs.filter(ubicacion=ubicacion_filtro)

    items = list(items_qs)
    if filtro_q:
        items = filtrar_objetos_normalizado(
            items,
            filtro_q,
            _texto_inventario_item_busqueda,
        )

    return {
        'items': items,
        'filtro_q': filtro_q,
        'estado_filtro': estado_filtro,
        'ubicacion_filtro': ubicacion_filtro,
        'ubicacion_opciones': ubicaciones_opciones,
        'filtros_activos': bool(filtro_q or estado_filtro or ubicacion_filtro),
        'total_general': total_general,
        'total_filtrado': len(items),
    }


def _inventario_redirect_tabla(item):
    return redirect(
        'econotec:inventario_tabla',
        sede=item.sede,
        categoria=item.categoria,
        tipo=item.tipo,
    )


def _inventario_contexto_base(sede_slug, categoria_slug, tipo_slug, linea='producto'):
    sede_label = INVENTARIO_SEDES.get(sede_slug)
    categoria_info = _inventario_categorias(linea).get(categoria_slug)
    if not sede_label or not categoria_info:
        return None, None, None
    return sede_label, categoria_info, _inventario_tipo_por_slug(categoria_info, tipo_slug)


def _inventario_item_contexto(request, item, box_size=8):
    from .qr_utils import qr_data_uri
    from qrcode.constants import ERROR_CORRECT_H

    detalle_url = reverse('econotec:inventario_detalle_item', kwargs={'codigo': item.codigo})
    qr_url = request.build_absolute_uri(detalle_url)
    categoria_info = _inventario_categorias(item.linea).get(item.categoria, {'nombre': item.categoria})
    tipo_info = {'slug': item.tipo, 'nombre': item.tipo}
    if 'tipos' in categoria_info:
        tipo_info = _inventario_tipo_por_slug(categoria_info, item.tipo) or tipo_info
    return {
        'item': item,
        'categoria': categoria_info,
        'tipo': tipo_info,
        'linea': _inventario_linea(item.linea),
        'inv_urls': _inventario_urls(item.linea, item.sede, item.categoria, item.tipo),
        'detalle_url': detalle_url,
        'detalle_url_absoluta': qr_url,
        # El logo central cubre parte de la matriz. La corrección alta permite
        # que cámaras móviles recuperen el enlace, y el margen de 4 módulos es
        # la zona silenciosa estándar necesaria al mostrar o imprimir el QR.
        'qr_data_uri': qr_data_uri(
            qr_url,
            box_size=box_size,
            border=4,
            error_correction=ERROR_CORRECT_H,
        ),
        'puede_gestionar_inventario': _puede_gestionar_inventario(request.user),
    }


@login_required
def inventario_menu(request):
    """Pantalla inicial: elegir Inventario de producto o Inventario reacondicionado."""
    totales = dict(
        InventarioItem.objects
        .values_list('linea')
        .annotate(total=Count('pk'))
        .values_list('linea', 'total')
    )
    lineas = [
        {**info, 'url': reverse(f'econotec:inventario_{slug}'), 'total': totales.get(slug, 0)}
        for slug, info in INVENTARIO_LINEAS.items()
    ]
    return render(request, 'inventario/inicio.html', {'lineas': lineas})


@login_required
def inventario_sedes(request, linea='producto'):
    """Sedes y categorías de una línea de inventario (producto o reacondicionado)."""
    info = _inventario_linea(linea)
    categoria_urls = {
        slug.replace('-', '_'): reverse(
            f'econotec:{info["ruta"]}_categoria',
            kwargs={'sede': '__sede__', 'categoria': slug},
        )
        for slug in INVENTARIO_CATEGORIAS
    }
    return render(request, 'inventario/menu.html', {
        'linea': info,
        'inv_urls': _inventario_urls(info['slug']),
        'categoria_urls': categoria_urls,
    })


@login_required
def inventario_categoria(request, sede, categoria, linea='producto'):
    linea_info = _inventario_linea(linea)
    sede_slug = (sede or '').strip().lower()
    categoria_slug = (categoria or '').strip().lower()
    sede_label = INVENTARIO_SEDES.get(sede_slug)
    categoria_info = _inventario_categorias(linea_info['slug']).get(categoria_slug)
    if not sede_label or not categoria_info:
        messages.error(request, 'Selecciona una sede y una categoría válida para inventario.')
        return redirect(f'econotec:inventario_{linea_info["slug"]}')

    tipos = [
        {
            'slug': slug,
            'nombre': nombre,
            'url': _inventario_urls(linea_info['slug'], sede_slug, categoria_slug, slug)['tabla'],
        }
        for slug, nombre in categoria_info['tipos']
    ]
    if len(tipos) == 1:
        return redirect(tipos[0]['url'])

    return render(request, 'inventario/categoria.html', {
        'sede_slug': sede_slug,
        'sede_label': sede_label,
        'categoria_slug': categoria_slug,
        'categoria': categoria_info,
        'tipos': tipos,
        'linea': linea_info,
        'inv_urls': _inventario_urls(linea_info['slug'], sede_slug, categoria_slug),
    })


@login_required
def inventario_tabla(request, sede, categoria, tipo, linea='producto'):
    linea_info = _inventario_linea(linea)
    sede_slug = (sede or '').strip().lower()
    categoria_slug = (categoria or '').strip().lower()
    tipo_slug = (tipo or '').strip().lower()
    sede_label = INVENTARIO_SEDES.get(sede_slug)
    categoria_info = _inventario_categorias(linea_info['slug']).get(categoria_slug)
    if not sede_label or not categoria_info:
        messages.error(request, 'Selecciona una sede y una categoría válida para inventario.')
        return redirect(f'econotec:inventario_{linea_info["slug"]}')

    tipo_info = _inventario_tipo_por_slug(categoria_info, tipo_slug)
    if not tipo_info:
        messages.error(request, 'Selecciona un tipo válido para inventario.')
        return redirect(_inventario_urls(linea_info['slug'], sede_slug, categoria_slug)['categoria'])

    listado = _inventario_listado_filtrado(
        request, sede_slug, categoria_slug, tipo_slug, linea=linea_info['slug'],
    )
    items_filtrados = listado['items']
    page_obj, querystring = paginar_resultados(request, items_filtrados)
    items = list(page_obj.object_list)

    for item in items:
        detalle_url = reverse('econotec:inventario_detalle_item', kwargs={'codigo': item.codigo})
        item.detalle_url = detalle_url
        item.imprimir_qr_url = reverse('econotec:inventario_qr_imprimir', kwargs={'codigo': item.codigo})
        item.qr_data_uri = _inventario_item_contexto(request, item, box_size=3)['qr_data_uri']

    items_bajo_stock = [item for item in items_filtrados if item.cantidad == 1]
    unidades_disponibles = sum(
        item.cantidad for item in items_filtrados if item.estado == 'disponible'
    )
    total_no_disponibles = sum(1 for item in items_filtrados if item.estado == 'no_disponible')
    for item in items_bajo_stock:
        item.detalle_url = reverse('econotec:inventario_detalle_item', kwargs={'codigo': item.codigo})
    notificados_ids = set()
    if items_bajo_stock:
        notificados_ids = set(
            NotificacionInventarioAdmin.objects
            .filter(inventario_item__in=items_bajo_stock, leida=False)
            .values_list('inventario_item_id', flat=True)
        )
    for item in items_bajo_stock:
        item.notificacion_admin_pendiente = item.pk in notificados_ids

    return render(request, 'inventario/tabla.html', {
        'linea': linea_info,
        'inv_urls': _inventario_urls(linea_info['slug'], sede_slug, categoria_slug, tipo_slug),
        'sede_slug': sede_slug,
        'sede_label': sede_label,
        'categoria_slug': categoria_slug,
        'categoria': categoria_info,
        'tipo': tipo_info,
        'items': items,
        'page_obj': page_obj,
        'querystring': querystring,
        'tiene_subtipos': len(categoria_info['tipos']) > 1,
        'puede_gestionar_inventario': _puede_gestionar_inventario(request.user),
        'puede_notificar_admin_inventario': _puede_notificar_admin_inventario(request.user),
        'items_bajo_stock': items_bajo_stock,
        'unidades_disponibles': unidades_disponibles,
        'total_no_disponibles': total_no_disponibles,
        'filtro_q': listado['filtro_q'],
        'estado_filtro': listado['estado_filtro'],
        'ubicacion_filtro': listado['ubicacion_filtro'],
        'estado_opciones': InventarioItem.ESTADOS,
        'ubicacion_opciones': listado['ubicacion_opciones'],
        'filtros_activos': listado['filtros_activos'],
        'total_general': listado['total_general'],
        'total_filtrado': listado['total_filtrado'],
    })


@login_required
def inventario_export(request, sede, categoria, tipo, linea='producto'):
    linea_info = _inventario_linea(linea)
    sede_slug = (sede or '').strip().lower()
    categoria_slug = (categoria or '').strip().lower()
    tipo_slug = (tipo or '').strip().lower()
    sede_label = INVENTARIO_SEDES.get(sede_slug)
    categoria_info = _inventario_categorias(linea_info['slug']).get(categoria_slug)
    if not sede_label or not categoria_info:
        messages.error(request, 'Selecciona una sede y una categoría válida para exportar inventario.')
        return redirect(f'econotec:inventario_{linea_info["slug"]}')

    tipo_info = _inventario_tipo_por_slug(categoria_info, tipo_slug)
    if not tipo_info:
        messages.error(request, 'Selecciona un tipo válido para exportar inventario.')
        return redirect(_inventario_urls(linea_info['slug'], sede_slug, categoria_slug)['categoria'])

    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill

    listado = _inventario_listado_filtrado(
        request, sede_slug, categoria_slug, tipo_slug, linea=linea_info['slug'],
    )
    wb = Workbook()
    ws = wb.active
    ws.title = 'Inventario'
    headers = [
        'Código',
        'Producto',
        'Marca',
        'Modelo',
        'Serie',
        'Estado',
        'Causa no disponible',
        'Cantidad',
        'Costo (USD)',
        'Ubicación',
        'Observación',
        'Sede',
        'Categoría',
        'Tipo',
        'Registrado por',
        'Creado',
        'Actualizado',
    ]
    ws.append(headers)

    header_fill = PatternFill('solid', fgColor='F97316')
    for cell in ws[1]:
        cell.fill = header_fill
        cell.font = Font(color='FFFFFF', bold=True)
        cell.alignment = Alignment(horizontal='center')

    for item in listado['items']:
        registrado_por = item.registrado_por.get_full_name() or item.registrado_por.username if item.registrado_por else '—'
        ws.append([
            item.codigo,
            item.producto,
            item.marca,
            item.modelo,
            item.serie or '—',
            item.get_estado_display(),
            item.get_causa_no_disponible_display() if item.causa_no_disponible else '—',
            item.cantidad,
            float(item.costo or 0),
            item.get_ubicacion_display(),
            item.observacion or '—',
            sede_label,
            categoria_info['nombre'],
            tipo_info['nombre'],
            registrado_por,
            timezone.localtime(item.creado).strftime('%d/%m/%Y %H:%M') if item.creado else '—',
            timezone.localtime(item.actualizado).strftime('%d/%m/%Y %H:%M') if item.actualizado else '—',
        ])

    widths = [24, 28, 18, 18, 18, 18, 24, 12, 14, 22, 32, 16, 18, 20, 22, 18, 18]
    for index, width in enumerate(widths, start=1):
        ws.column_dimensions[ws.cell(row=1, column=index).column_letter].width = width

    for row in ws.iter_rows(min_row=2):
        for cell in row:
            cell.alignment = Alignment(vertical='center', wrap_text=True)
    ws.freeze_panes = 'A2'
    ws.auto_filter.ref = ws.dimensions

    response = HttpResponse(
        content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
    )
    prefijo_archivo = 'inventario' if linea_info['slug'] == 'producto' else 'inventario_reacondicionado'
    filename = f'{prefijo_archivo}_{sede_slug}_{categoria_slug}_{tipo_slug}.xlsx'
    response['Content-Disposition'] = f'attachment; filename="{filename}"'
    wb.save(response)
    return response


@login_required
@require_POST
def inventario_notificar_admin(request, codigo):
    if not _puede_notificar_admin_inventario(request.user):
        messages.error(request, 'Solo técnicos y asesoras pueden notificar stock crítico al admin.')
        return redirect('econotec:inventario_detalle_item', codigo=codigo)

    item = get_object_or_404(InventarioItem, codigo=codigo)
    next_url = (request.POST.get('next') or '').strip()
    if not url_has_allowed_host_and_scheme(next_url, allowed_hosts={request.get_host()}):
        next_url = _inventario_urls(item.linea, item.sede, item.categoria, item.tipo)['tabla']

    if item.cantidad != 1:
        messages.warning(request, 'La notificación al admin solo se activa cuando queda exactamente 1 unidad.')
        return redirect(next_url)

    mensaje = (
        f'Solo queda 1 unidad de {item.producto} ({item.codigo}) '
        f'en {item.get_ubicacion_display()}.'
    )
    notificacion, creada = NotificacionInventarioAdmin.objects.get_or_create(
        inventario_item=item,
        leida=False,
        defaults={
            'creado_por': request.user,
            'mensaje': mensaje,
        },
    )
    if creada:
        messages.success(request, 'Admin notificado por stock crítico.')
    else:
        messages.info(request, 'Este producto ya tiene una notificación pendiente para el admin.')
    return redirect(next_url)


@admin_requerido
def notificacion_inventario_admin_ver(request, pk):
    notificacion = get_object_or_404(
        NotificacionInventarioAdmin.objects.select_related('inventario_item'),
        pk=pk,
    )
    item = notificacion.inventario_item
    notificacion.marcar_vista()
    return redirect('econotec:inventario_detalle_item', codigo=item.codigo)


@login_required
def inventario_registrar(request, sede, categoria, tipo, linea='producto'):
    linea_info = _inventario_linea(linea)
    sede_slug = (sede or '').strip().lower()
    categoria_slug = (categoria or '').strip().lower()
    tipo_slug = (tipo or '').strip().lower()
    sede_label = INVENTARIO_SEDES.get(sede_slug)
    categoria_info = _inventario_categorias(linea_info['slug']).get(categoria_slug)
    if not sede_label or not categoria_info:
        messages.error(request, 'Selecciona una sede y una categoría válida para inventario.')
        return redirect(f'econotec:inventario_{linea_info["slug"]}')

    tipo_info = _inventario_tipo_por_slug(categoria_info, tipo_slug)
    if not tipo_info:
        messages.error(request, 'Selecciona un tipo válido para inventario.')
        return redirect(_inventario_urls(linea_info['slug'], sede_slug, categoria_slug)['categoria'])
    inv_urls = _inventario_urls(linea_info['slug'], sede_slug, categoria_slug, tipo_slug)

    if request.method == 'POST':
        form = InventarioItemForm(
            request.POST,
            sede_slug=sede_slug,
            categoria_slug=categoria_slug,
            tipo_slug=tipo_slug,
        )
        if form.is_valid():
            item = form.save(commit=False)
            item.linea = linea_info['slug']
            item.sede = sede_slug
            item.categoria = categoria_slug
            item.tipo = tipo_slug
            item.registrado_por = request.user
            item.save()
            avisar_cambio(
                request.user, 'inventario', f'Registró en inventario: {item.producto} ({item.cantidad} und.).',
                codigo=item.codigo, url=reverse('econotec:inventario_detalle_item', args=[item.codigo]),
            )
            messages.success(request, f'Inventario registrado con código {item.codigo}.')
            programar_sonido(request, 'registro_inventario')
            return redirect(inv_urls['tabla'])
    else:
        form = InventarioItemForm(
            sede_slug=sede_slug,
            categoria_slug=categoria_slug,
            tipo_slug=tipo_slug,
            initial={
                'cantidad': 1,
                'estado': 'disponible',
            },
        )

    return render(request, 'inventario/form.html', {
        'form': form,
        'linea': linea_info,
        'inv_urls': inv_urls,
        'sede_slug': sede_slug,
        'sede_label': sede_label,
        'categoria_slug': categoria_slug,
        'categoria': categoria_info,
        'tipo': tipo_info,
        'tiene_subtipos': len(categoria_info['tipos']) > 1,
        'modo_formulario': 'crear',
    })


@login_required
def inventario_editar(request, codigo):
    if not _puede_gestionar_inventario(request.user):
        messages.error(request, 'Solo admin, técnicos y asesoras pueden editar inventario.')
        return redirect('econotec:inventario_detalle_item', codigo=codigo)

    item = get_object_or_404(InventarioItem, codigo=codigo)
    sede_label, categoria_info, tipo_info = _inventario_contexto_base(
        item.sede,
        item.categoria,
        item.tipo,
        item.linea,
    )
    if not sede_label or not categoria_info or not tipo_info:
        messages.error(request, 'Este producto tiene una categoría de inventario inválida.')
        return redirect('econotec:inventario_menu')

    if request.method == 'POST':
        form = InventarioItemForm(
            request.POST,
            instance=item,
            sede_slug=item.sede,
            categoria_slug=item.categoria,
            tipo_slug=item.tipo,
        )
        if form.is_valid():
            form.save()
            avisar_cambio(
                request.user, 'inventario', f'Editó en inventario: {item.producto}.',
                codigo=item.codigo, url=reverse('econotec:inventario_detalle_item', args=[item.codigo]),
            )
            messages.success(request, 'Producto de inventario actualizado.')
            return redirect('econotec:inventario_detalle_item', codigo=item.codigo)
    else:
        form = InventarioItemForm(
            instance=item,
            sede_slug=item.sede,
            categoria_slug=item.categoria,
            tipo_slug=item.tipo,
        )

    return render(request, 'inventario/form.html', {
        'form': form,
        'item': item,
        'linea': _inventario_linea(item.linea),
        'inv_urls': _inventario_urls(item.linea, item.sede, item.categoria, item.tipo),
        'sede_slug': item.sede,
        'sede_label': sede_label,
        'categoria_slug': item.categoria,
        'categoria': categoria_info,
        'tipo': tipo_info,
        'tiene_subtipos': len(categoria_info['tipos']) > 1,
        'modo_formulario': 'editar',
    })


@login_required
def inventario_detalle_item(request, codigo):
    item = get_object_or_404(InventarioItem, codigo=codigo)
    return render(request, 'inventario/detalle.html', _inventario_item_contexto(request, item, box_size=6))


@login_required
@require_POST
def inventario_actualizar_cantidad(request, codigo):
    if not _puede_gestionar_inventario(request.user):
        messages.error(request, 'Solo admin, técnicos y asesoras pueden actualizar inventario.')
        return redirect('econotec:inventario_detalle_item', codigo=codigo)

    accion = (request.POST.get('accion') or '').strip().lower()
    cantidad_final = (request.POST.get('cantidad') or '').strip()
    if accion not in {'sumar', 'restar', ''}:
        messages.error(request, 'No se pudo actualizar la cantidad.')
        return redirect('econotec:inventario_detalle_item', codigo=codigo)

    with transaction.atomic():
        item = get_object_or_404(
            InventarioItem.objects.select_for_update(),
            codigo=codigo,
        )
        if cantidad_final:
            try:
                nueva_cantidad = int(cantidad_final)
            except ValueError:
                messages.error(request, 'La cantidad debe ser un número válido.')
                return redirect('econotec:inventario_detalle_item', codigo=item.codigo)
            item.cantidad = max(0, nueva_cantidad)
        else:
            if accion == 'restar':
                item.cantidad = max(0, item.cantidad - 1)
            elif accion == 'sumar':
                item.cantidad += 1
        item.save(update_fields=['cantidad', 'actualizado'])
        avisar_cambio(
            request.user, 'inventario', f'Cambió la cantidad de {item.producto} a {item.cantidad}.',
            codigo=item.codigo, url=reverse('econotec:inventario_detalle_item', args=[item.codigo]),
        )

    messages.success(request, f'Cantidad actualizada a {item.cantidad}.')
    return redirect('econotec:inventario_detalle_item', codigo=item.codigo)


@login_required
@require_POST
def inventario_eliminar(request, codigo):
    if not _puede_gestionar_inventario(request.user):
        messages.error(request, 'Solo admin, técnicos y asesoras pueden eliminar inventario.')
        return redirect('econotec:inventario_detalle_item', codigo=codigo)

    item = get_object_or_404(InventarioItem, codigo=codigo)
    tabla_url = _inventario_urls(item.linea, item.sede, item.categoria, item.tipo)['tabla']
    producto = item.producto
    codigo_item = item.codigo
    try:
        item.delete()
    except ProtectedError:
        messages.error(
            request,
            'No se puede eliminar este producto porque está asociado a una venta. '
            'Primero revierte o elimina el producto desde la venta.',
        )
        return redirect('econotec:inventario_detalle_item', codigo=codigo_item)
    avisar_cambio(request.user, 'eliminacion', f'Eliminó del inventario: {producto}.', codigo=codigo_item)
    messages.success(request, f'Producto eliminado: {producto} ({codigo_item}).')
    return redirect(tabla_url)


@login_required
def inventario_qr_imprimir(request, codigo):
    item = get_object_or_404(InventarioItem, codigo=codigo)
    return render(request, 'inventario/imprimir_qr.html', _inventario_item_contexto(request, item, box_size=8))


# ═════════════════════════════════════════════════════════════════
# Ingreso de Equipos
# ═════════════════════════════════════════════════════════════════

@tecnico_requerido
def ingreso_menu(request):
    """Menú de ingresos: registrar nuevo / ver lista / a domicilio."""

    def conteos(alcance):
        ingresos_equipos = filtrar_alcance_domicilio(ingresos_operativos_qs(), alcance)
        pendientes = ingresos_equipos.filter(
            estado__in=['ingresado', 'en_reparacion'],
            salida__isnull=True,
        ).count() + filtrar_alcance_domicilio(
            SalidaEquipo.objects.filter(
                ingreso__sede__in=SEDES_EQUIPOS,
                estado_reparacion='pendiente_retiro',
                fecha_retiro_real__isnull=True,
            ),
            alcance,
            campo='ingreso__a_domicilio',
        ).count()
        return ingresos_equipos.count(), pendientes

    # La «Lista de equipos» ya incluye los a domicilio: el conteo debe cuadrar.
    total, pendientes = conteos(ALCANCE_TODOS)
    total_domicilio, pendientes_domicilio = conteos(ALCANCE_DOMICILIO)
    pendientes_valor = _ingresos_pendientes_valor_qs().count()
    return render(request, 'ingresos/menu.html', {
        'total': total,
        'pendientes': pendientes,
        'total_domicilio': total_domicilio,
        'pendientes_domicilio': pendientes_domicilio,
        'pendientes_valor': pendientes_valor,
    })


def _ingresos_pendientes_valor_qs():
    return (
        ingresos_operativos_qs()
        .filter(valor_acordado__isnull=True)
        .exclude(estado='entregado')
    )


def _sincronizar_egreso_compra(ingreso, usuario):
    """Crea o actualiza el único egreso asociado a una compra de equipo.

    Si el ingreso deja de ser una compra (cambió de estado o quedó sin valor),
    se quita su egreso automático: ya no hubo ese gasto y no debe seguir
    restando en Caja ni en el Registro Administrativo.
    """
    if ingreso.estado != 'equipo_a_comprar' or not ingreso.valor_acordado:
        Egreso.objects.filter(ingreso_compra=ingreso).delete()
        return None

    categoria, _ = CategoriaEgreso.objects.get_or_create(
        nombre='Compra de equipo',
        defaults={
            'descripcion': 'Compras de equipos registradas desde Ingreso de Equipo.',
            'color': '#00838f',
            'icono': '🖥️',
        },
    )
    datos = {
        'fecha': ingreso.fecha_ingreso,
        # Sale de la caja de la oficina que recibe el equipo.
        'sede': ingreso.sede if ingreso.sede in SEDES_EQUIPOS else 'general',
        'categoria': categoria,
        'concepto': (
            f'Compra de equipo {ingreso.codigo_equipo} — '
            f'{ingreso.tipo_equipo_display}: {ingreso.marca} {ingreso.modelo_serie}'
        )[:200],
        'monto': ingreso.valor_acordado,
        'metodo': ingreso.compra_metodo_pago or 'efectivo',
        'banco': ingreso.compra_banco or '',
        'banco_otro': ingreso.compra_banco_otro or '',
        'tarjeta_app': ingreso.compra_tarjeta_app or '',
        'comprobante_url': ingreso.compra_comprobante_url or '',
        'monto_1': ingreso.compra_monto_1,
        'metodo_1': ingreso.compra_metodo_1 or '',
        'banco_1': ingreso.compra_banco_1 or '',
        'banco_otro_1': ingreso.compra_banco_otro_1 or '',
        'tarjeta_app_1': ingreso.compra_tarjeta_app_1 or '',
        'monto_2': ingreso.compra_monto_2,
        'metodo_2': ingreso.compra_metodo_2 or '',
        'banco_2': ingreso.compra_banco_2 or '',
        'banco_otro_2': ingreso.compra_banco_otro_2 or '',
        'tarjeta_app_2': ingreso.compra_tarjeta_app_2 or '',
        'registrado_por': usuario,
        'notas': 'Egreso generado automáticamente desde Equipo a comprar.',
    }
    egreso, creado = Egreso.objects.update_or_create(
        ingreso_compra=ingreso,
        defaults=datos,
    )
    return egreso, creado


@tecnico_requerido
@require_GET
def cliente_buscar_por_cedula(request):
    """
    Endpoint AJAX: busca un cliente por cédula y devuelve sus datos en JSON.
    Lo usa el formulario de ingreso para autocompletar nombre, WhatsApp, correo
    y sector cuando el técnico escribe una cédula que ya existe en el sistema.

    Respuesta cuando existe el cliente:
        {"existe": true, "cliente": {...campos...}, "num_equipos_anteriores": N}
    Respuesta cuando NO existe:
        {"existe": false}
    """
    cedula = (request.GET.get('cedula') or '').strip()
    if not cedula:
        return JsonResponse({'existe': False})

    cliente = Cliente.objects.filter(cedula=cedula).first()
    if not cliente:
        return JsonResponse({'existe': False})

    equipos_qs = cliente.ingresos.order_by('-creado')
    equipos_data = [
        {
            'id': eq.id, 
            'codigo': eq.codigo_equipo,
            'label': f"{eq.codigo_equipo} — {eq.marca} {eq.modelo_serie_detalle} ({eq.creado.strftime('%d/%m/%Y')})",
            'tipo_equipo': eq.tipo_equipo,
            'tipo_equipo_otro': eq.tipo_equipo_otro,
            'marca': eq.marca,
            'modelo_serie': eq.modelo_serie,
            'serie': eq.serie,
            'detalle_url': reverse('econotec:ingreso_detalle', args=[eq.pk]),
        }
        for eq in equipos_qs
    ]

    return JsonResponse({
        'existe': True,
        'cliente': {
            'nombres': cliente.nombres,
            'whatsapp': cliente.whatsapp,
            'correo': cliente.correo,
            'sector': cliente.sector,
            'sector_otro': cliente.sector_otro,
        },
        'equipos': equipos_data,
        'num_equipos_anteriores': equipos_qs.count(),
    })


@tecnico_requerido
@require_GET
def cliente_buscar_por_equipo(request):
    """
    Endpoint AJAX: datos del cliente de un equipo ingresado, por sede y código.
    Lo usa la venta con «¿Aplica dato del cliente?» → «Extraer de un equipo
    ingresado». El código puede escribirse con o sin letra: 1024, G1024, U-1025.

    Respuesta: {"ok": true, "equipo": {...}, "cliente": {...}}
               {"ok": false, "error": "..."}
    """
    sede = (request.GET.get('sede') or '').strip().lower()
    codigo = (request.GET.get('codigo') or '').strip().upper().replace(' ', '').replace('-', '')
    if sede not in SEDES_EQUIPOS:
        return JsonResponse({'ok': False, 'error': 'Elige la sede del equipo.'})

    letra = codigo[:1] if codigo[:1].isalpha() else ''
    numero = codigo[1:] if letra else codigo
    if not numero.isdigit():
        return JsonResponse({'ok': False, 'error': 'Escribe el código del equipo, p. ej. 1024.'})
    if letra and letra != SEDE_PREFIJOS[sede]:
        return JsonResponse({
            'ok': False,
            'error': f'El código {codigo} no es de {dict(SEDES)[sede]}: revisa la sede.',
        })

    equipo = (
        IngresoEquipo.objects
        .select_related('cliente')
        .filter(sede=sede, numero_equipo=int(numero))
        .first()
    )
    if not equipo:
        return JsonResponse({
            'ok': False,
            'error': f'No hay un equipo {SEDE_PREFIJOS[sede]}{int(numero)} en {dict(SEDES)[sede]}.',
        })

    cliente = equipo.cliente
    if not cliente or _es_consumidor_final(cliente):
        return JsonResponse({
            'ok': False,
            'error': f'El equipo {equipo.codigo_equipo} no tiene datos de cliente (Consumidor final).',
        })

    return JsonResponse({
        'ok': True,
        'equipo': {
            'codigo': equipo.codigo_equipo,
            'descripcion': ' '.join(filter(None, [equipo.marca, equipo.modelo_serie_detalle])).strip(),
            'fecha': equipo.fecha_ingreso.strftime('%d/%m/%Y') if equipo.fecha_ingreso else '',
        },
        'cliente': {
            'cedula': cliente.cedula,
            'nombres': cliente.nombres,
            'whatsapp': cliente.whatsapp,
            'correo': cliente.correo,
            'sector': cliente.sector,
            'sector_otro': cliente.sector_otro,
        },
    })


def _programar_correo_ingreso_automatico(request, ingreso):
    """Programa el envío solo después de guardar correctamente la transacción."""
    if not getattr(settings, 'INGRESO_EMAIL_AUTOMATICO', True):
        return
    if not (ingreso.cliente.correo or '').strip():
        messages.warning(
            request,
            'El equipo quedó registrado, pero el cliente no tiene un correo para enviarle el comprobante.',
        )
        return

    transaction.on_commit(
        lambda ingreso_pk=ingreso.pk: enviar_correo_ingreso_seguro(ingreso_pk)
    )


# El formulario web envía un token por cada solicitud nueva. Con él no se
# registra dos veces el mismo equipo si se vuelve a tocar «Registrar Ingreso»
# mientras termina el primer envío (por ejemplo, enviando el correo).
# EconoBot usa la misma vista sin token y conserva su flujo de siempre.
REGISTRO_TOKEN_CAMPO = 'registro_token'
REGISTRO_TOKENS_SESION = 'ingresos_registrados_por_token'
REGISTRO_TOKENS_MAXIMO = 30


def _token_registro(request):
    token = (request.POST.get(REGISTRO_TOKEN_CAMPO) or '').strip().lower()
    if len(token) == 32 and all(c in '0123456789abcdef' for c in token):
        return token
    return ''


def _ingreso_registrado_con_token(request, token):
    """Ingreso que ya guardó este mismo formulario (envío repetido)."""
    if not token:
        return None
    for par in request.session.get(REGISTRO_TOKENS_SESION, []):
        if isinstance(par, (list, tuple)) and len(par) == 2 and par[0] == token:
            return IngresoEquipo.objects.filter(pk=par[1]).first()
    return None


def _recordar_token_registro(request, token, ingreso):
    """Anota el token dentro de la misma transacción del ingreso.

    La sesión se guarda aquí y no al final de la respuesta: así un segundo
    envío que llegue mientras se manda el correo ya encuentra el registro.
    """
    registrados = [
        par for par in request.session.get(REGISTRO_TOKENS_SESION, [])
        if isinstance(par, (list, tuple)) and len(par) == 2 and par[0] != token
    ]
    registrados.append([token, ingreso.pk])
    request.session[REGISTRO_TOKENS_SESION] = registrados[-REGISTRO_TOKENS_MAXIMO:]
    try:
        request.session.save()
    except Exception:
        # El ingreso ya quedó guardado; la sesión se guarda al final como siempre.
        pass


def _url_menu_ingreso_registrado(ingreso):
    """Menú principal con el aviso del código recién registrado."""
    return f"{reverse('econotec:bienvenida')}?registrado={ingreso.pk}"


def _aviso_ingreso_registrado(request):
    """Ingreso que el usuario acaba de registrar, para el aviso del menú principal."""
    valor = (request.GET.get('registrado') or '').strip()
    if not (valor.isascii() and valor.isdigit() and len(valor) <= 18):
        return None
    ingreso = (
        IngresoEquipo.objects.select_related('cliente')
        .filter(pk=int(valor), registrado_por=request.user)
        .first()
    )
    if ingreso is None or timezone.now() - ingreso.creado > timedelta(hours=1):
        return None
    return ingreso


def _resumen_errores_formularios(*formularios):
    """Todos los errores en una lista para mostrarlos arriba del formulario.

    Varios campos (correo, WhatsApp, asesor…) no muestran su error junto al
    campo; sin este resumen la página volvía arriba sin decir qué faltaba.
    """
    resumen = []
    vistos = set()
    for formulario in formularios:
        for campo, errores in formulario.errors.items():
            etiqueta, campo_id = '', ''
            if campo != NON_FIELD_ERRORS and campo in formulario.fields:
                campo_form = formulario[campo]
                etiqueta = str(campo_form.label or campo)
                campo_id = campo_form.id_for_label
            for mensaje in errores:
                if (etiqueta, mensaje) in vistos:
                    continue
                vistos.add((etiqueta, mensaje))
                resumen.append({'campo': etiqueta, 'campo_id': campo_id, 'mensaje': mensaje})
    return resumen


_MAPA_ESTADO_FINALIZACION_RAPIDA = {
    'entregado': 'pendiente_retiro',
    IngresoEquipoForm.ESTADO_NO_QUISO_REPARAR: 'cliente_no_acepta',
    IngresoEquipoForm.ESTADO_NO_SE_PUDO_REPARAR: 'no_reparable',
}


def _form_salida_rapida(request, user, ingreso=None):
    """Construye el cierre incluido dentro de Nueva solicitud de ingreso."""
    if ingreso is None:
        ingreso = IngresoEquipo(
            estado='entregado',
            diagnostico_inmediato='no',
            valor_diagnostico=D('0.00'),
            abono_anticipo=D('0.00'),
        )

    estado_ingreso = (
        (request.POST.get('ing-estado') or '').strip()
        if request.method == 'POST'
        else ''
    )
    estado_salida = _MAPA_ESTADO_FINALIZACION_RAPIDA.get(estado_ingreso, '')
    datos = None
    if request.method == 'POST':
        datos = request.POST.copy()
        datos['salida-estado_reparacion'] = estado_salida

    return SalidaEquipoForm(
        datos,
        prefix='salida',
        instance=SalidaEquipo(ingreso=ingreso),
        permitir_resultados_negativos=True,
        pedir_reporte=True,
        initial={
            'fecha_salida': date.today(),
            'estado_reparacion': estado_salida,
            'metodo_pago_final': 'sin_pago',
            'valor_final_cobrado': D('0.00'),
            'aplica_valor_acordado_adicional': 'no',
            'factura_realizada': 'no',
            'tecnico_reparo': user if es_tecnico(user) else None,
        },
    )


def _guardar_salida_rapida(form, ingreso, user):
    salida = form.save(commit=False)
    salida.ingreso = ingreso
    salida.registrado_por = user
    salida.save()
    ingreso.save(update_fields=['reporte_tecnico'])
    _sincronizar_notificacion_asesora(form, salida, user)
    registrar_bitacora(
        user,
        'salida',
        _texto_salida_bitacora(salida),
        ingreso=ingreso,
        salida=salida,
        dedupe_key=f'salida:{salida.pk}:creada',
    )
    return salida


@tecnico_requerido
@transaction.atomic
def ingreso_registrar(request):
    """Registra un nuevo ingreso.
    - La SEDE se toma de la sesión (la elegida en el login).
    - Si la cédula del cliente ya existe, se reutiliza.
    - El número de equipo es correlativo dentro de la sede (G1/U1...).
    """
    # La sede se toma de la sesión. Si no hay sede, mandamos al login.
    sede_actual = (request.session.get('sede_actual') or '').strip().lower()
    if sede_actual not in ('guayaquil', 'quito'):
        messages.error(request, 'Tu sesión no tiene una sede asignada. Vuelve a iniciar sesión.')
        return redirect('login')

    equipo_repetido_opcion = _opcion_equipo_repetido(request)
    token_registro = ''
    errores_formulario = []

    if request.method == 'POST':
        token_registro = _token_registro(request)
        ingreso_previo = _ingreso_registrado_con_token(request, token_registro)
        if ingreso_previo is not None:
            # El mismo formulario llegó otra vez (doble toque): no se duplica.
            request.session['ingreso_borrador_limpiar'] = True
            salida_previa = SalidaEquipo.objects.filter(ingreso=ingreso_previo).first()
            if salida_previa is not None:
                request.session['confirmar_ubicacion_salida_id'] = salida_previa.pk
                return redirect('econotec:salida_listo_aviso', pk=salida_previa.pk)
            return redirect(_url_menu_ingreso_registrado(ingreso_previo))

        cedula = (request.POST.get('cli-cedula') or '').strip()
        cliente_existente = Cliente.objects.filter(cedula=cedula).first() if cedula else None
        cli_form = ClienteForm(
            request.POST,
            prefix='cli',
            instance=cliente_existente,
        )
        ing_form = IngresoEquipoForm(
            request.POST,
            prefix='ing',
            permitir_finalizacion_rapida=True,
        )
        salida_form = _form_salida_rapida(request, request.user)
        salida_validada = False

        cliente_valido = cli_form.is_valid()
        ingreso_valido = ing_form.is_valid()
        if cliente_valido and ingreso_valido:
            cliente_preview = cli_form.save(commit=False)
            ingreso_preview = ing_form.save(commit=False)
            ingreso_preview.cliente = cliente_preview
            ingreso_preview.sede = sede_actual
            ingreso_preview.registrado_por = request.user
            es_finalizacion_rapida = ingreso_preview.estado == 'entregado'

            if es_finalizacion_rapida:
                salida_form = _form_salida_rapida(
                    request,
                    request.user,
                    ingreso=ingreso_preview,
                )
                salida_valida = salida_form.is_valid()
                salida_validada = True
            else:
                salida_valida = True

            duplicados = (
                _equipos_duplicados_para_cliente(
                    cliente_existente,
                    ing_form.cleaned_data,
                )
                if cliente_existente
                else []
            )
            duplicado = duplicados[0] if duplicados else None
            errores_repetido = _errores_equipo_repetido(
                duplicados,
                equipo_repetido_opcion,
                ing_form.cleaned_data.get('serie'),
            )
            if errores_repetido:
                for campo, mensaje in errores_repetido.items():
                    ing_form.add_error(campo, mensaje)
                messages.error(request, ' '.join(errores_repetido.values()))
            elif salida_valida:
                cliente = cli_form.save()
                ingreso = ingreso_preview
                ingreso.cliente = cliente
                ingreso.save()
                _sincronizar_egreso_compra(ingreso, request.user)
                _guardar_observacion_formulario(ing_form, ingreso, request.user)
                registrar_bitacora(
                    request.user,
                    'ingreso',
                    _texto_ingreso_bitacora(ingreso),
                    ingreso=ingreso,
                    dedupe_key=f'ingreso:{ingreso.pk}:creado',
                )
                salida = None
                if es_finalizacion_rapida:
                    salida = _guardar_salida_rapida(
                        salida_form,
                        ingreso,
                        request.user,
                    )
                # Desde el formulario web, el aviso del menú principal confirma el código.
                registro_web = bool(token_registro)
                if salida or not registro_web:
                    messages.success(
                        request,
                        (
                            f'Equipo {ingreso.codigo_equipo} ingresado y finalizado para {cliente.nombres}.'
                            if salida
                            else f'Equipo {ingreso.codigo_equipo} ingresado para {cliente.nombres}.'
                        ),
                    )
                _programar_correo_ingreso_automatico(request, ingreso)
                programar_sonido(request, 'registro_equipo')
                if duplicado and equipo_repetido_opcion == 'si' and ingreso.serie.strip():
                    messages.info(
                        request,
                        f'Equipo registrado con número de serie {ingreso.serie.strip()}: se diferencia '
                        f'del equipo de la hoja {duplicado.codigo_equipo} del mismo cliente.',
                    )
                elif duplicado:
                    messages.info(
                        request,
                        f'Equipo registrado: es el mismo equipo de este cliente que ya se encuentra '
                        f'en la hoja {duplicado.codigo_equipo}.',
                    )
                if salida:
                    request.session['confirmar_ubicacion_salida_id'] = salida.pk
                # El equipo ya quedó registrado: la próxima solicitud abre desde cero
                # y se descarta el borrador guardado en el navegador.
                request.session['ingreso_borrador_limpiar'] = True
                if registro_web:
                    _recordar_token_registro(request, token_registro, ingreso)
                if salida:
                    return redirect('econotec:salida_listo_aviso', pk=salida.pk)
                if registro_web:
                    return redirect(_url_menu_ingreso_registrado(ingreso))
                return redirect('econotec:ingreso_detalle', pk=ingreso.pk)

        errores_formulario = _resumen_errores_formularios(
            cli_form,
            ing_form,
            *([salida_form] if salida_validada else []),
        )

    else:
        cli_initial = {
            'cedula': request.GET.get('cedula', ''),
            'nombres': request.GET.get('nombres', ''),
            'whatsapp': request.GET.get('whatsapp', ''),
            'correo': request.GET.get('correo', ''),
            'sector': request.GET.get('sector', ''),
            'sector_otro': request.GET.get('sector_otro', ''),
        }
        
        # Validar tipo_equipo contra las opciones disponibles
        from .models import TIPOS_EQUIPO
        tipo_get = request.GET.get('tipo_equipo', '').lower()
        tipos_validos = [t[0] for t in TIPOS_EQUIPO]
        if tipo_get and tipo_get not in tipos_validos:
            tipo_get = 'otro'
            
        ing_initial = {
            'fecha_ingreso': timezone.now().date(),
            'tecnico_encargado': request.user if request.user.groups.filter(name='Tecnicos').exists() else None,
            'tipo_equipo': tipo_get,
            'tipo_equipo_otro': request.GET.get('tipo_equipo_otro', ''),
            'marca': request.GET.get('marca', ''),
            'modelo_serie': request.GET.get('modelo_serie', ''),
            'serie': request.GET.get('serie', ''),
            'problema_reportado': request.GET.get('problema_reportado', ''),
            'accesorios_entregados': request.GET.get('accesorios_entregados', ''),
            'numero_factura': request.GET.get('numero_factura', ''),
            'asesor_comercial': request.GET.get('asesor_comercial', ''),
            'reporte_tecnico': request.GET.get('reporte_tecnico', ''),
            'diagnostico_inmediato': request.GET.get('diagnostico_inmediato', 'no'),
            'valor_diagnostico': request.GET.get('valor_diagnostico', '0.00'),
            'valor_acordado': request.GET.get('valor_acordado', ''),
            'abono_anticipo': request.GET.get('abono_anticipo', '0.00'),
        }
        cli_form = ClienteForm(prefix='cli', initial=cli_initial)
        ing_form = IngresoEquipoForm(
            prefix='ing',
            initial=ing_initial,
            permitir_finalizacion_rapida=True,
        )
        salida_form = _form_salida_rapida(request, request.user)

    # El siguiente código se calcula dentro de la sede actual
    from .models import SEDE_PREFIJOS
    siguiente_numero = IngresoEquipo.siguiente_numero_equipo(sede_actual)
    siguiente_codigo = f"{SEDE_PREFIJOS.get(sede_actual, '?')}{siguiente_numero}"

    return render(request, 'ingresos/form.html', {
        'cli_form': cli_form,
        'ing_form': ing_form,
        'salida_form': salida_form,
        'modo': 'registrar',
        'titulo': 'Nueva Solicitud de Ingreso',
        'siguiente_numero': siguiente_numero,
        'siguiente_codigo': siguiente_codigo,
        'equipo_repetido_opcion': equipo_repetido_opcion,
        'registro_token': token_registro or uuid.uuid4().hex,
        'errores_formulario': errores_formulario,
        # Borrador del navegador: se borra si el último ingreso ya se registró, y
        # no se ofrece restaurar cuando la página vuelve con errores del envío.
        'borrador_limpiar': (
            request.method != 'POST'
            and bool(request.session.pop('ingreso_borrador_limpiar', False))
        ),
        'borrador_reenvio': request.method == 'POST',
        'borrador_clave': f'{request.user.pk}_{sede_actual}',
    })


@tecnico_requerido
@transaction.atomic
def ingreso_editar(request, pk):
    """Edita un ingreso existente."""
    ingreso = get_object_or_404(IngresoEquipo, pk=pk)
    if ingreso.retirado_por_cliente:
        messages.warning(
            request,
            ('Este equipo fue chatarrizado. ' if ingreso.chatarrizado
             else 'Ya este equipo fue retirado por el cliente. ') +
            f'La hoja de ingreso {ingreso.codigo_equipo} queda cerrada y no se puede editar.'
        )
        return redirect('econotec:ingreso_detalle', pk=ingreso.pk)

    abonos_posteriores = ingreso.abonos.aggregate(total=Sum('monto'))['total'] or D('0.00')
    pago_previo_anticipo = (ingreso.abono_anticipo or D('0.00')) + abonos_posteriores
    pago_previo_diagnostico = (
        (ingreso.valor_diagnostico or D('0.00'))
        if ingreso.diagnostico_inmediato == 'si'
        else D('0.00')
    )
    pago_previo_total = pago_previo_anticipo + pago_previo_diagnostico
    estado_original_confirmacion = ingreso.estado
    subestado_reparacion_original_confirmacion = ingreso.subestado_reparacion

    identidad_original = _identidad_equipo_de_ingreso(ingreso)
    equipo_repetido_opcion = _opcion_equipo_repetido(request)

    # Mapeo subestado_entregado → estado_reparacion de SalidaEquipo
    _MAPA_SALIDA = {
        'con_solucion': {
            'estado_reparacion': 'pendiente_retiro',
            'cliente_recibe_conforme': 'si',
        },
        'sin_solucion': {
            'estado_reparacion': 'no_reparable',
            'cliente_recibe_conforme': 'no',
        },
        'no_quiso_reparar': {
            'estado_reparacion': 'cliente_no_acepta',
            'cliente_recibe_conforme': 'no',
        },
        'pendiente_retiro': {
            'estado_reparacion': 'pendiente_retiro',
            'cliente_recibe_conforme': 'si',
        },
    }

    def render_edicion(cli_form, ing_form, salida_form=None):
        return render(request, 'ingresos/form.html', {
            'cli_form': cli_form,
            'ing_form': ing_form,
            'salida_form': salida_form,
            'modo': 'editar',
            'titulo': f'Editar equipo {ingreso.codigo_equipo}',
            'siguiente_numero': ingreso.numero_equipo,
            'siguiente_codigo': ingreso.codigo_equipo,
            'ingreso': ingreso,
            'puede_chatarrizar': (
                puede_chatarrizar_directo(request.user)
                and reacondicionado.puede_chatarrizarse_directo(ingreso)
            ),
            'equipo_repetido_opcion': equipo_repetido_opcion,
            'pago_previo_confirmacion_anticipo': pago_previo_anticipo,
            'pago_previo_confirmacion_anticipo_texto': f'{pago_previo_anticipo:.2f}',
            'pago_previo_confirmacion_diagnostico': pago_previo_diagnostico,
            'pago_previo_confirmacion_diagnostico_texto': f'{pago_previo_diagnostico:.2f}',
            'pago_previo_confirmacion_total': pago_previo_total,
            'pago_previo_confirmacion_total_texto': f'{pago_previo_total:.2f}',
            'confirmacion_pago_negativo_aceptada': (
                request.POST.get('confirmar_finalizacion_con_pago') == '1'
            ),
            'estado_original_confirmacion': estado_original_confirmacion,
            'subestado_reparacion_original_confirmacion': (
                subestado_reparacion_original_confirmacion
            ),
        })

    if request.method == 'POST':
        cli_form = ClienteForm(request.POST, prefix='cli', instance=ingreso.cliente)
        ing_form = IngresoEquipoForm(
            request.POST,
            prefix='ing',
            instance=ingreso,
            permitir_finalizacion_rapida=True,
        )
        salida_form = _form_salida_rapida(request, request.user, ingreso=ingreso)
        estado_solicitado = (request.POST.get('ing-estado') or '').strip()
        es_finalizacion_negativa_rapida = (
            not ing_form.estado_bloqueado_por_salida
            and estado_solicitado in (
                IngresoEquipoForm.ESTADO_NO_QUISO_REPARAR,
                IngresoEquipoForm.ESTADO_NO_SE_PUDO_REPARAR,
            )
        )
        valores_cliente_antes = _snapshot_form_original(cli_form)
        valores_ingreso_antes = _snapshot_form_original(ing_form)
        campos_cliente_cambiados = set(cli_form.changed_data or [])
        campos_ingreso_cambiados = set(ing_form.changed_data or [])
        estado_original = ingreso.estado
        subestado_reparacion_original = ingreso.subestado_reparacion
        subestado_entregado_original = ingreso.subestado_entregado
        reporte_original = (ingreso.reporte_tecnico or '').strip()
        if cli_form.is_valid() and ing_form.is_valid():
            confirmacion_pago_negativo_aceptada = (
                request.POST.get('confirmar_finalizacion_con_pago') == '1'
            )
            if (
                es_finalizacion_negativa_rapida
                and pago_previo_total > 0
                and not confirmacion_pago_negativo_aceptada
            ):
                ing_form.add_error(
                    'estado',
                    f'Confirma el cambio de estado: el cliente ya tiene '
                    f'${pago_previo_total:.2f} en pagos registrados.',
                )
                return render_edicion(cli_form, ing_form, salida_form)

            cliente_editado = cli_form.save(commit=False)
            ingreso_preview = ing_form.save(commit=False)
            ingreso_preview.cliente = cliente_editado
            identidad_sin_cambios = (
                _identidad_equipo_normalizada(ing_form.cleaned_data)
                == identidad_original
            )
            duplicados = []
            if not identidad_sin_cambios:
                duplicados = _equipos_duplicados_para_cliente(
                    cliente_editado,
                    ing_form.cleaned_data,
                    excluir_pk=ingreso.pk,
                )
            errores_repetido = _errores_equipo_repetido(
                duplicados,
                equipo_repetido_opcion,
                ing_form.cleaned_data.get('serie'),
            )
            if errores_repetido:
                for campo, mensaje in errores_repetido.items():
                    ing_form.add_error(campo, mensaje)
                messages.error(request, ' '.join(errores_repetido.values()))
                return render_edicion(cli_form, ing_form, salida_form)

            if es_finalizacion_negativa_rapida:
                salida_form = _form_salida_rapida(
                    request,
                    request.user,
                    ingreso=ingreso_preview,
                )
                if not salida_form.is_valid():
                    return render_edicion(cli_form, ing_form, salida_form)

            estado_nuevo = ing_form.cleaned_data.get('estado')
            valor_acordado_nuevo = ing_form.cleaned_data.get('valor_acordado')
            if estado_nuevo == 'entregado' and valor_acordado_nuevo is None:
                ing_form.add_error(
                    'valor_acordado',
                    'Por favor registra un valor acordado para finalizar el equipo.'
                )
                return render_edicion(cli_form, ing_form, salida_form)

            cliente_editado.save()
            ingreso = ing_form.save()
            _sincronizar_egreso_compra(ingreso, request.user)
            _guardar_observacion_formulario(ing_form, ingreso, request.user)

            # ── Auto-crear Salida si estado=entregado + subestado definido ──
            subestado = ingreso.subestado_entregado
            salida_rapida = None
            if es_finalizacion_negativa_rapida:
                salida_rapida = _guardar_salida_rapida(
                    salida_form,
                    ingreso,
                    request.user,
                )
                messages.success(
                    request,
                    f'Equipo {ingreso.codigo_equipo} actualizado y finalizado como '
                    f'"{salida_rapida.get_estado_reparacion_display()}".'
                )
            elif ingreso.estado == 'entregado' and subestado in _MAPA_SALIDA:
                datos_salida = _MAPA_SALIDA[subestado]
                salida_existente = getattr(ingreso, 'salida', None)
                if salida_existente is None:
                    # Calcular saldo pendiente para sugerir el valor final
                    saldo = ingreso.diferencia
                    estado_salida_auto = datos_salida['estado_reparacion']
                    # Un equipo de garantía reparado termina como «Garantía finalizada».
                    if estado_salida_auto == 'pendiente_retiro' and ingreso.es_ingreso_garantia:
                        estado_salida_auto = 'garantia'
                    salida_auto = SalidaEquipo.objects.create(
                        ingreso=ingreso,
                        fecha_salida=date.today(),
                        estado_reparacion=estado_salida_auto,
                        cliente_recibe_conforme=datos_salida['cliente_recibe_conforme'],
                        valor_final_cobrado=saldo if saldo > 0 else 0,
                        metodo_pago_final='efectivo' if saldo > 0 else 'sin_pago',
                        registrado_por=request.user,
                    )
                    registrar_bitacora(
                        request.user,
                        'salida',
                        _texto_salida_bitacora(salida_auto),
                        ingreso=ingreso,
                        salida=salida_auto,
                        dedupe_key=f'salida:{salida_auto.pk}:creada',
                    )
                    if estado_salida_auto == 'garantia':
                        etiqueta = 'Garantía finalizada'
                    elif subestado == 'con_solucion':
                        etiqueta = 'Con solución — cliente conforme'
                    elif subestado == 'sin_solucion':
                        etiqueta = 'Sin solución — no se pudo reparar'
                    elif subestado == 'pendiente_retiro':
                        etiqueta = 'Pendiente de retiro'
                    else:
                        etiqueta = 'Sin reparación — cliente no quiso repararlo'
                    
                    messages.success(
                        request,
                        f'✅ Equipo {ingreso.codigo_equipo} actualizado. '
                        f'Equipo finalizado automáticamente: {etiqueta}.'
                    )
                else:
                    messages.success(request, f'Equipo {ingreso.codigo_equipo} actualizado.')
            else:
                messages.success(request, f'Equipo {ingreso.codigo_equipo} actualizado.')

            campos_ingreso_bitacora = campos_ingreso_cambiados - {'reporte_tecnico'}
            cambios_datos = campos_cliente_cambiados or campos_ingreso_bitacora
            if cambios_datos:
                registrar_bitacora(
                    request.user,
                    'ingreso_editado',
                    _texto_actualizacion_ingreso_bitacora(
                        ingreso,
                        cli_form,
                        ing_form,
                        campos_cliente_cambiados,
                        campos_ingreso_bitacora,
                        valores_cliente_antes,
                        valores_ingreso_antes,
                    ),
                    ingreso=ingreso,
                )

            if (ingreso.reporte_tecnico or '').strip() != reporte_original:
                reporte = _texto_limpio_bitacora(ingreso.reporte_tecnico)
                if reporte:
                    registrar_bitacora(
                        request.user,
                        'reporte',
                        f'Actualización de reporte técnico en {_equipo_bitacora(ingreso)} #{ingreso.codigo_equipo}: {reporte}.',
                        ingreso=ingreso,
                    )

            if (
                not cambios_datos
                and (
                    ingreso.estado != estado_original
                    or ingreso.subestado_reparacion != subestado_reparacion_original
                    or ingreso.subestado_entregado != subestado_entregado_original
                )
            ):
                registrar_bitacora(
                    request.user,
                    'estado',
                    _texto_actualizacion_ingreso_bitacora(
                        ingreso,
                        cli_form,
                        ing_form,
                        set(),
                        {'estado', 'subestado_reparacion', 'subestado_entregado'},
                        valores_cliente_antes,
                        valores_ingreso_antes,
                    ),
                    ingreso=ingreso,
                )

            if salida_rapida:
                request.session['confirmar_ubicacion_salida_id'] = salida_rapida.pk
                return redirect('econotec:salida_listo_aviso', pk=salida_rapida.pk)
            return redirect('econotec:ingreso_detalle', pk=ingreso.pk)
    else:
        cli_form = ClienteForm(prefix='cli', instance=ingreso.cliente)
        ing_form = IngresoEquipoForm(
            prefix='ing',
            instance=ingreso,
            permitir_finalizacion_rapida=True,
        )
        salida_form = (
            None
            if ing_form.estado_bloqueado_por_salida
            else _form_salida_rapida(request, request.user, ingreso=ingreso)
        )

    return render_edicion(cli_form, ing_form, salida_form)


@tecnico_requerido
@require_POST
def ingreso_chatarrizar_directo(request, pk):
    """Editar equipo → Chatarrizar: sin esperar el bodegaje.
    Solo administrador, técnicos y la asistente de caja."""
    get_object_or_404(IngresoEquipo, pk=pk)
    if not puede_chatarrizar_directo(request.user):
        messages.error(
            request,
            'No tienes permiso para chatarrizar equipos. Lo hacen los técnicos, '
            'la asistente de caja o un administrador.',
        )
        return redirect('econotec:ingreso_detalle', pk=pk)
    try:
        ingreso = reacondicionado.chatarrizar_directo(pk, request.user)
    except reacondicionado.ReacondicionarError as error:
        messages.error(request, str(error))
        return redirect('econotec:ingreso_detalle', pk=pk)
    if ingreso.estado in reacondicionado.ESTADOS_ADMINISTRATIVOS:
        # Un comprado avisa al administrador, igual que desde Donados / Compras.
        from .views_admin import _avisar_cambio_estado_compra
        _avisar_cambio_estado_compra(request, ingreso, 'Envió a chatarrización')
    else:
        registrar_bitacora(
            request.user,
            'salida',
            f'{_equipo_bitacora(ingreso)} #{ingreso.codigo_equipo} enviado a chatarrización desde Editar.',
            ingreso=ingreso,
            salida=ingreso.salida,
        )
    messages.success(
        request,
        f'{ingreso.codigo_equipo} pasó a chatarrización. Ya aparece en '
        f'«Equipos en Chatarrización» de Bodegaje.',
    )
    return redirect('econotec:ingreso_detalle', pk=pk)


@tecnico_requerido
def ingreso_lista(request):
    """Listado de ingresos con filtros.
    Por defecto se filtra por la sede actual de la sesión, pero el usuario
    puede ver "Todas" o cambiar entre Guayaquil/Quito con el filtro.
    """
    q = (request.GET.get('q') or '').strip()
    estado = (request.GET.get('estado') or '').strip()
    tipo = (request.GET.get('tipo') or '').strip()
    valor = (request.GET.get('valor') or '').strip()
    firma = (request.GET.get('firma') or '').strip()
    fecha_desde, fecha_hasta, fecha_preset = obtener_rango_fecha(request)

    # Filtro por sede:
    # - Si el querystring trae explícitamente sede=todas → no filtrar
    # - Si trae sede=guayaquil/quito → filtrar por esa
    # - Si NO viene en el querystring → usar la sede de la sesión
    sede_sesion = (request.session.get('sede_actual') or '').strip().lower()
    if 'sede' in request.GET:
        sede_filtro = (request.GET.get('sede') or '').strip().lower()
    else:
        sede_filtro = sede_sesion

    # «Lista de equipos» muestra todos (los a domicilio llevan su etiqueta);
    # «En oficina» deja solo los que siguen físicamente en la oficina (ver
    # filtrar_equipos_en_oficina) y «Fuera de oficina», los que ya salieron.
    # «A domicilio» deja solo esos.
    # El viejo ?alcance=todos de ranking, perfiles y panel es la lista completa.
    alcance = (request.GET.get('alcance') or '').strip()
    if alcance not in (ALCANCE_DOMICILIO, ALCANCE_OFICINA, ALCANCE_FUERA):
        alcance = ''
    qs = ingresos_operativos_qs()
    if alcance == ALCANCE_DOMICILIO:
        qs = qs.filter(a_domicilio='si')
    elif alcance == ALCANCE_OFICINA:
        qs = filtrar_equipos_en_oficina(qs)
    elif alcance == ALCANCE_FUERA:
        qs = filtrar_equipos_fuera_de_oficina(qs)
    qs = (qs
          .select_related('cliente', 'registrado_por', 'salida')
          .prefetch_related('abonos'))
    if es_admin(request.user):
        # Cuenta para el botón "Ver observaciones" de los equipos en reparación.
        qs = qs.prefetch_related('observaciones')

    if sede_filtro in ('guayaquil', 'quito'):
        qs = qs.filter(sede=sede_filtro)
    # si sede_filtro es 'todas' o vacío → no se filtra

    estados_salida_filtro = {
        'salida_pendiente_retiro': 'pendiente_retiro',
        'salida_entregado_cliente': 'retirado',
        'salida_cliente_no_acepta': 'cliente_no_acepta',
        'salida_no_reparable': 'no_reparable',
        'salida_garantia': 'garantia',
    }

    subestados_reparacion_filtro = {
        'reparacion_en_reparacion': 'en_reparacion',
        'espera_cliente': 'espera_cliente',
        'espera_repuesto': 'espera_repuesto',
    }

    if estado:
        if estado in subestados_reparacion_filtro:
            qs = qs.filter(
                estado='en_reparacion',
                subestado_reparacion=subestados_reparacion_filtro[estado],
            )
        elif estado == 'con_salida':
            qs = qs.filter(salida__isnull=False)
        elif estado == 'salida_entregado_cliente':
            qs = qs.filter(salida__fecha_retiro_real__isnull=False)
        elif estado in estados_salida_filtro:
            qs = qs.filter(salida__estado_reparacion=estados_salida_filtro[estado])
            if estado == 'salida_pendiente_retiro':
                qs = qs.filter(salida__fecha_retiro_real__isnull=True)
        else:
            qs = qs.filter(estado=estado)
    if tipo:
        qs = qs.filter(tipo_equipo=tipo)

    if valor == 'pendiente':
        qs = qs.filter(
            sede__in=['guayaquil', 'quito'],
            valor_acordado__isnull=True,
        ).exclude(estado='entregado')
    elif valor == 'con_valor':
        qs = qs.filter(valor_acordado__isnull=False)

    if firma == 'con_firma':
        qs = qs.filter(firma_cliente=True).exclude(firma_cliente_imagen='')
    elif firma == 'sin_firma':
        qs = qs.filter(Q(firma_cliente=False) | Q(firma_cliente_imagen=''))

    qs = aplicar_rango_fecha(qs, 'fecha_ingreso', fecha_desde, fecha_hasta)

    tecnico_filtro = (request.GET.get('tecnico') or '').strip()
    registrador_filtro = (request.GET.get('registrador') or '').strip()
    asesor_filtro = (request.GET.get('asesor') or '').strip()

    if tecnico_filtro.isdigit():
        qs = qs.filter(tecnico_encargado_id=tecnico_filtro)
    if registrador_filtro.isdigit():
        qs = qs.filter(registrado_por_id=registrador_filtro)
    if asesor_filtro:
        qs = qs.filter(asesor_comercial=asesor_filtro)

    qs = filtrar_objetos_normalizado(qs, q, texto_ingreso_busqueda)

    from django.contrib.auth import get_user_model
    User = get_user_model()
    usuarios_all = User.objects.filter(is_active=True).order_by('first_name', 'username')
    from .forms import _queryset_asesores
    asesores_qs = _queryset_asesores()
    asesores_choices = [f'{u.first_name} {u.last_name}'.strip() or u.username for u in asesores_qs]

    estados_filtro = [
        ('', '— Estado —'),
        ('ingresado', 'Ingresado / En diagnóstico'),
        ('en_reparacion', 'En reparación (Todos)'),
        ('reparacion_en_reparacion', '   ↳ En reparación'),
        ('espera_cliente', '   ↳ En reparación - Cliente'),
        ('espera_repuesto', '   ↳ En reparación - Repuestos'),
        ('entregado', 'Entregado al cliente (Ingreso)'),
        ('garantia', 'Garantía (Ingreso)'),
        ('con_salida', 'Equipo finalizado (Todos)'),
        ('salida_pendiente_retiro', '   ↳ Reparado - pendiente de retiro'),
        ('salida_entregado_cliente', '   ↳ Entregado / retirado por cliente'),
        ('salida_cliente_no_acepta', '   ↳ Cliente no quiso reparar'),
        ('salida_no_reparable', '   ↳ No se pudo reparar'),
        ('salida_garantia', '   ↳ Garantía finalizada'),
    ]

    total = total_resultados(qs)
    page_obj, querystring = paginar_resultados(request, qs)

    # Los equipos que siguen en el taller llevan los días que llevan ahí;
    # los ya entregados o finalizados muestran solo su fecha.
    hoy = date.today()
    ingresos = list(page_obj.object_list)
    for ingreso in ingresos:
        ingreso.fecha_con_dias_taller = (
            fecha_ingreso_con_dias(ingreso.fecha_ingreso, hoy)
            if sigue_en_taller(ingreso) else None
        )

    context = {
        'ingresos': ingresos,
        'page_obj': page_obj,
        'querystring': querystring,
        'q': q,
        'estado_filtro': estado,
        'tipo_filtro': tipo,
        'valor_filtro': valor,
        'firma_filtro': firma,
        'sede_filtro': sede_filtro,
        'sede_sesion': sede_sesion,
        'tecnico_filtro': tecnico_filtro,
        'registrador_filtro': registrador_filtro,
        'asesor_filtro': asesor_filtro,
        'usuarios_all': usuarios_all,
        'asesores_choices': asesores_choices,
        'estados': estados_filtro,
        'tipos': IngresoEquipo._meta.get_field('tipo_equipo').choices,
        'total': total,
        'alcance': alcance,
    }
    context.update(contexto_rango_fecha(
        fecha_desde,
        fecha_hasta,
        fecha_preset,
        etiqueta='Fecha ingreso',
    ))
    return render(request, 'ingresos/lista.html', context)


@tecnico_requerido
def ingreso_detalle(request, pk):
    """Vista de detalle de un ingreso con todas sus relaciones."""
    ingreso = get_object_or_404(
        IngresoEquipo.objects.select_related(
            'cliente',
            'registrado_por',
            'tecnico_encargado',
            'equipo_garantia',
            'valor_pendiente_reporte_por',
        ),
        pk=pk,
    )
    abonos = ingreso.abonos.all().order_by('-fecha', '-creado')
    salida = getattr(ingreso, 'salida', None)
    reparacion_check_fecha = timezone.localdate()
    usuario_bitacora_check = _usuario_reparacion_check_bitacora(request.user, ingreso)
    mostrar_check_reparacion = _ingreso_permite_reparacion_check(ingreso) and usuario_bitacora_check is not None
    reparacion_check_hecho = False
    if mostrar_check_reparacion:
        reparacion_check_hecho = _reparacion_check_ya_registrado(
            usuario_bitacora_check,
            ingreso,
            reparacion_check_fecha,
        )
    from .qr_utils import qr_data_uri_para_ingreso, url_hoja_movil
    simulacion = None
    if ingreso.sede != 'ventas' and ingreso.estado not in ('donado', 'equipo_a_comprar'):
        from .simulacion import construir_simulacion
        simulacion = construir_simulacion(ingreso)
    observaciones = list(ingreso.observaciones.select_related('autor'))
    puede_actualizar_observacion = _puede_actualizar_observacion(ingreso)
    popup_observacion_aplica = _popup_observacion_aplica(ingreso)
    mostrar_popup_observacion = (
        popup_observacion_aplica
        and _popup_observacion_pendiente(request, ingreso)
    )
    return render(request, 'ingresos/detalle.html', {
        'ingreso': ingreso,
        'abonos': abonos,
        'salida': salida,
        'qr_data_uri': qr_data_uri_para_ingreso(request, ingreso, box_size=6),
        'qr_url': url_hoja_movil(request, ingreso),
        'wa_link': whatsapp_link_hoja_ingreso(request, ingreso),
        'mostrar_check_reparacion': mostrar_check_reparacion,
        'reparacion_check_hecho': reparacion_check_hecho,
        'reparacion_check_fecha': reparacion_check_fecha.isoformat(),
        'reparacion_check_tecnico_nombre': nombre_corto_usuario(usuario_bitacora_check),
        'simulacion': simulacion,
        'observaciones': observaciones,
        'ultima_observacion': observaciones[0] if observaciones else None,
        'puede_actualizar_observacion': puede_actualizar_observacion,
        'popup_observacion_aplica': popup_observacion_aplica,
        'dias_en_reparacion': _dias_en_reparacion(ingreso),
        'mostrar_popup_observacion': mostrar_popup_observacion,
        'observacion_max_caracteres': IngresoEquipoForm.OBSERVACION_MAX_CARACTERES,
        'estado_observacion_texto': _estado_texto_observacion(ingreso),
    })


@tecnico_requerido
@require_POST
def ingreso_reparacion_check(request, pk):
    """Marca una vez al día que el técnico sigue reparando el equipo."""
    ingreso = get_object_or_404(
        IngresoEquipo.objects.select_related('cliente', 'tecnico_encargado'),
        pk=pk,
    )
    if not _ingreso_permite_reparacion_check(ingreso):
        return JsonResponse({
            'ok': False,
            'error': 'Este check solo aplica cuando el equipo está en En reparación -> En reparación o Garantía.',
        }, status=400)

    dia = timezone.localdate()
    usuario_bitacora = _usuario_reparacion_check_bitacora(request.user, ingreso)
    if usuario_bitacora is None:
        return JsonResponse({
            'ok': False,
            'error': 'No hay un técnico asignado para registrar este check.',
        }, status=400)

    dedupe_key = _reparacion_check_dedupe_key(usuario_bitacora, ingreso, dia)
    if _reparacion_check_ya_registrado(usuario_bitacora, ingreso, dia):
        return JsonResponse({
            'ok': True,
            'already': True,
            'message': 'Ya diste el check de hoy para este equipo.',
            'fecha': dia.isoformat(),
            'bitacora_total': construir_bitacora_usuario(usuario_bitacora)['total'],
        })

    evento = registrar_bitacora(
        usuario_bitacora,
        'estado',
        _texto_reparacion_check_bitacora(ingreso, usuario_bitacora),
        ingreso=ingreso,
        dedupe_key=dedupe_key,
        metadata={'accion': 'reparacion_check', 'dia': dia.isoformat()},
    )
    return JsonResponse({
        'ok': True,
        'already': False,
        'message': 'Check registrado en la bitácora de hoy.',
        'texto': evento.texto if evento else '',
        'fecha': dia.isoformat(),
        'bitacora_total': construir_bitacora_usuario(usuario_bitacora)['total'],
    })


# ── Observaciones del equipo ─────────────────────────────────────

# La ventana "¿Deseas actualizar la observación?" sale cuando el equipo lleva
# estos días o más En reparación.
DIAS_VENTANA_OBSERVACION = 5


def _estado_texto_observacion(ingreso):
    salida = avisos_revision.salida_en_revision(ingreso)
    if salida is not None and salida.subestado_revision:
        return f'Revisión — {salida.subestado_revision_texto}'
    return ingreso.subestado_visual_display or ingreso.estado_visual_display


def _puede_actualizar_observacion(ingreso):
    """El botón "Actualizar observación" está en el detalle de cualquier
    equipo, en cualquier estado (también finalizado). No aplica a ventas."""
    return ingreso.sede != 'ventas'


def _popup_observacion_aplica(ingreso):
    """La ventana "¿Deseas actualizar la observación?" solo sale En reparación
    (Reparación, Cliente o Repuestos) cuando el equipo ya lleva
    DIAS_VENTANA_OBSERVACION días o más desde que entró."""
    return (
        _puede_actualizar_observacion(ingreso)
        and ingreso.estado == 'en_reparacion'
        and _dias_en_reparacion(ingreso) >= DIAS_VENTANA_OBSERVACION
    )


@admin_requerido
def notificacion_revision_admin_ver(request, pk):
    """Admin: abre el equipo del aviso de Revisión y lo marca como visto."""
    notificacion = get_object_or_404(
        NotificacionRevisionAdmin.objects.select_related('salida'),
        pk=pk,
    )
    notificacion.marcar_vista()
    return redirect('econotec:ingreso_detalle', pk=notificacion.salida.ingreso_id)


@admin_requerido
@require_POST
def notificaciones_revision_admin_vistas(request):
    """Admin: marca como vistos todos los avisos de Revisión."""
    NotificacionRevisionAdmin.objects.filter(leida=False).update(
        leida=True,
        leida_en=timezone.now(),
    )
    messages.success(request, 'Avisos de revisión marcados como vistos.')
    destino = request.POST.get('next') or ''
    if not url_has_allowed_host_and_scheme(destino, allowed_hosts={request.get_host()}):
        destino = reverse('econotec:bienvenida')
    return redirect(destino)


def _guardar_observacion_formulario(ing_form, ingreso, user):
    """Guarda la observación marcada con "Sí" en el formulario de ingreso."""
    if ing_form.cleaned_data.get('agregar_observacion') != 'si':
        return None
    texto = ing_form.cleaned_data.get('observacion_nueva') or ''
    if not texto:
        return None
    observacion = ObservacionEquipo.objects.create(
        ingreso=ingreso,
        texto=texto,
        autor=user,
        estado_texto=_estado_texto_observacion(ingreso),
    )
    avisos_revision.avisar_observacion(observacion)
    avisar_cambio(user, 'observacion', f'Agregó una observación: {texto}', ingreso=ingreso)
    return observacion


def _dias_en_reparacion(ingreso):
    """Días desde que el equipo entró a En reparación (no se reinicia al pasar
    entre Reparación, Cliente y Repuestos)."""
    if ingreso.estado != 'en_reparacion' or not ingreso.fecha_inicio_reparacion:
        return 0
    return (date.today() - ingreso.fecha_inicio_reparacion).days


def _popup_observacion_pendiente(request, ingreso):
    """Una sola vez por persona en cada periodo En reparación: la primera vez
    que la abre después de cumplir los días, queda anotada como vista."""
    _vista, creada = VentanaObservacionVista.objects.get_or_create(
        usuario=request.user,
        ingreso=ingreso,
        desde=ingreso.fecha_inicio_reparacion,
    )
    return creada


@tecnico_requerido
@require_POST
def ingreso_observacion_agregar(request, pk):
    """Agrega una observación nueva (con fecha y autor) a un equipo."""
    ingreso = get_object_or_404(IngresoEquipo, pk=pk)
    if not _puede_actualizar_observacion(ingreso):
        messages.error(request, 'Las ventas no llevan observaciones de equipo.')
        return redirect('econotec:ingreso_detalle', pk=ingreso.pk)

    texto = (request.POST.get('texto') or '').strip()
    maximo = IngresoEquipoForm.OBSERVACION_MAX_CARACTERES
    if not texto:
        messages.error(request, 'Escribe la observación antes de guardarla.')
        return redirect('econotec:ingreso_detalle', pk=ingreso.pk)
    if len(texto) > maximo:
        messages.error(request, f'La observación no puede pasar de {maximo} caracteres.')
        return redirect('econotec:ingreso_detalle', pk=ingreso.pk)

    observacion = ObservacionEquipo.objects.create(
        ingreso=ingreso,
        texto=texto,
        autor=request.user,
        estado_texto=_estado_texto_observacion(ingreso),
    )
    avisos_revision.avisar_observacion(observacion)
    avisar_cambio(request.user, 'observacion', f'Agregó una observación: {texto}', ingreso=ingreso)
    momento = timezone.localtime(observacion.creado)
    messages.success(
        request,
        f'Observación del equipo {ingreso.codigo_equipo} guardada el '
        f'{momento:%d/%m/%Y} a las {momento:%H:%M}.',
    )
    return redirect('econotec:ingreso_detalle', pk=ingreso.pk)


@login_required
@require_GET
def ingreso_observaciones(request, pk):
    """Admin y asesoras: historial de observaciones de un equipo (se abre en una ventana)."""
    if not puede_ver_reparacion_demorada(request.user):
        messages.error(
            request,
            'No tienes permiso para esta acción. '
            'Solo los administradores y las asesoras pueden ver este historial.'
        )
        return redirect('econotec:bienvenida')
    ingreso = get_object_or_404(
        IngresoEquipo.objects.select_related('cliente', 'tecnico_encargado'),
        pk=pk,
    )
    return render(request, 'ingresos/_observaciones_lista.html', {
        'ingreso': ingreso,
        'observaciones': ingreso.observaciones.select_related('autor'),
        'estado_observacion_texto': _estado_texto_observacion(ingreso),
    })


@admin_requerido
@require_POST
def ingreso_eliminar(request, pk):
    """Solo admin: eliminar ingreso (con confirmación)."""
    ingreso = get_object_or_404(IngresoEquipo, pk=pk)
    numero = ingreso.numero_equipo
    if hasattr(ingreso, 'salida'):
        messages.error(
            request,
            f'No se puede eliminar el equipo #{numero}: ya está finalizado. '
            'Elimina primero la finalización.'
        )
        return redirect('econotec:ingreso_detalle', pk=ingreso.pk)
    if hasattr(ingreso, 'egreso_compra'):
        messages.error(
            request,
            f'No se puede eliminar el equipo #{numero}: tiene un egreso automático de compra. '
            'Conserva el registro para no perder el historial administrativo.'
        )
        return redirect('econotec:ingreso_detalle', pk=ingreso.pk)
    codigo = ingreso.codigo_equipo
    cliente = ingreso.cliente.nombres
    registrar_bitacora(
        request.user,
        'eliminacion',
        f'Equipo eliminado del sistema: #{codigo} de {cliente}.',
        ingreso=ingreso,
        codigo=codigo,
    )
    ingreso.delete()
    messages.success(request, f'Equipo #{numero} eliminado.')
    return redirect('econotec:ingreso_lista')


# ═════════════════════════════════════════════════════════════════
# Ventas de Productos
# ═════════════════════════════════════════════════════════════════

VENTA_INVENTARIO_UBICACIONES = [
    {'slug': 'guayaquil_norte', 'nombre': 'Guayaquil - Norte', 'sede': 'guayaquil'},
    {'slug': 'guayaquil_centro', 'nombre': 'Guayaquil - Centro', 'sede': 'guayaquil'},
    {'slug': 'quito', 'nombre': 'Quito', 'sede': 'quito'},
]


def _venta_inventario_ubicacion_nombre(slug, default):
    for opcion in VENTA_INVENTARIO_UBICACIONES:
        if opcion['slug'] == slug:
            return opcion['nombre']
    return default


def _venta_observacion_producto_limpia(valor):
    texto = str(valor or '').replace('\r\n', '\n').replace('\r', '\n').strip()
    if len(texto) > 500:
        raise ValueError('La observación del producto no puede superar 500 caracteres.')
    return texto


def _inventario_item_venta_json(item, cantidad=None, relacion_id=None, observacion=''):
    categoria_info = _inventario_categorias(item.linea).get(item.categoria, {})
    categoria_nombre = categoria_info.get('nombre', item.categoria)
    tipo_info = _inventario_tipo_por_slug(categoria_info, item.tipo) if categoria_info else None
    seleccionable = item.estado == 'disponible' and item.cantidad > 0
    try:
        observacion_venta = _venta_observacion_producto_limpia(observacion)
    except ValueError:
        observacion_venta = ''
    return {
        'relacion_id': relacion_id,
        'item_id': item.pk,
        'codigo': item.codigo,
        'producto': item.producto,
        'categoria': categoria_nombre,
        'tipo': (tipo_info or {}).get('nombre', item.tipo),
        'marca': item.marca,
        'modelo': item.modelo,
        'serie': item.serie,
        'sede': item.get_sede_display(),
        'ubicacion': _venta_inventario_ubicacion_nombre(item.ubicacion, item.get_ubicacion_display()),
        'cantidad': item.cantidad if cantidad is None else cantidad,
        'disponible': item.cantidad,
        'costo': f'{(item.costo or D("0.00")):.2f}',
        'observacion': observacion_venta,
        'observacion_inventario': item.observacion or '',
        'estado': item.estado,
        'estado_label': item.get_estado_display(),
        'causa_no_disponible': item.causa_no_disponible,
        'causa_no_disponible_label': item.get_causa_no_disponible_display() if item.causa_no_disponible else '',
        'seleccionable': seleccionable,
    }


def _venta_inventario_item_json(relacion):
    return _inventario_item_venta_json(
        relacion.inventario_item,
        cantidad=relacion.cantidad,
        relacion_id=relacion.pk,
        observacion=relacion.observacion,
    )


def _venta_inventario_categorias_json(linea='producto'):
    return [
        {
            'slug': slug,
            'nombre': info['nombre'],
            'tipos': [
                {'slug': tipo_slug, 'nombre': tipo_nombre}
                for tipo_slug, tipo_nombre in info['tipos']
            ],
        }
        for slug, info in _inventario_categorias(linea).items()
    ]


def _venta_inventario_selecciones(post_data):
    """Lee la selección temporal del formulario de nueva venta."""
    raw = (post_data.get('inventario_seleccionado') or '').strip()
    if not raw:
        return []
    try:
        datos = json.loads(raw)
    except (TypeError, ValueError):
        raise ValueError('La selección de inventario no es válida. Vuelve a intentarlo.')
    if not isinstance(datos, list):
        raise ValueError('La selección de inventario no es válida. Vuelve a intentarlo.')

    resultado = []
    vistos = set()
    for dato in datos:
        if not isinstance(dato, dict):
            raise ValueError('La selección de inventario no es válida. Vuelve a intentarlo.')
        try:
            item_id = int(dato.get('item_id'))
            cantidad = int(dato.get('cantidad'))
        except (TypeError, ValueError):
            raise ValueError('La cantidad seleccionada no es válida.')
        observacion = _venta_observacion_producto_limpia(dato.get('observacion'))
        if item_id in vistos or cantidad < 1:
            raise ValueError('No se puede repetir un producto ni seleccionar una cantidad inválida.')
        vistos.add(item_id)
        resultado.append((item_id, cantidad, observacion))
    return resultado


def _venta_inventario_contexto_desde_post(post_data):
    """Reconstruye la seleccion visible si el formulario vuelve con errores."""
    try:
        selecciones = _venta_inventario_selecciones(post_data)
    except ValueError:
        return []
    if not selecciones:
        return []
    items = InventarioItem.objects.in_bulk([item_id for item_id, _cantidad, _observacion in selecciones])
    contexto = []
    for item_id, cantidad, observacion in selecciones:
        item = items.get(item_id)
        if item:
            contexto.append(_inventario_item_venta_json(item, cantidad=cantidad, observacion=observacion))
    return contexto


def _venta_usa_valor_desde_inventario(post_data):
    return (post_data.get('venta_valor_desde_inventario') or '').strip() == 'si'


def _venta_total_desde_inventario(selecciones):
    items = InventarioItem.objects.in_bulk([item_id for item_id, _cantidad, _observacion in selecciones])
    total = D('0.00')
    for item_id, cantidad, _observacion in selecciones:
        item = items.get(item_id)
        if not item:
            continue
        total += (item.costo or D('0.00')) * D(cantidad)
    return total.quantize(D('0.01'))


def _resumen_venta_inventario(venta):
    relaciones = venta.productos_inventario.select_related('inventario_item').all()
    return ', '.join(
        f'{relacion.cantidad} x {relacion.inventario_item.producto}'
        for relacion in relaciones
    )


# Venta sin datos del cliente: se guarda a nombre de «Consumidor final».
CEDULA_CONSUMIDOR_FINAL = '9999999999999'

VENTA_LINEAS = {
    'producto': {
        'slug': 'producto',
        'titulo': 'Nueva Venta de Producto',
        'inventario': 'inventario',
        'unidad': 'producto',
        'unidades': 'productos',
    },
    'reacondicionado': {
        'slug': 'reacondicionado',
        'titulo': 'Nueva Venta de Equipo Reacondicionado',
        'inventario': 'inventario reacondicionado',
        'unidad': 'equipo',
        'unidades': 'equipos',
    },
}


def _venta_linea(linea):
    return VENTA_LINEAS.get(linea) or VENTA_LINEAS['producto']


def _venta_linea_de(venta):
    """De qué inventario salió una venta ya registrada."""
    es_reacondicionado = venta.productos_inventario.filter(
        inventario_item__linea='reacondicionado',
    ).exists()
    return 'reacondicionado' if es_reacondicionado else 'producto'


def _cliente_consumidor_final():
    cliente, _creado = Cliente.objects.get_or_create(
        cedula=CEDULA_CONSUMIDOR_FINAL,
        defaults={'nombres': 'Consumidor final'},
    )
    return cliente


def _es_consumidor_final(cliente):
    return bool(cliente and cliente.cedula == CEDULA_CONSUMIDOR_FINAL)


def _venta_aplica_cliente(post_data):
    """«¿Aplica dato del cliente?» Sí (por defecto) o No."""
    return (post_data.get('venta_aplica_cliente') or 'si').strip().lower() != 'no'


def _venta_opcion_cliente(request, aplica_cliente):
    """Opción marcada al volver a mostrar el formulario: si, no o equipo
    («Extraer de un equipo ingresado», que guarda igual que «Sí»)."""
    if not aplica_cliente:
        return 'no'
    if request.method == 'POST' and (request.POST.get('venta_aplica_cliente') or '').strip().lower() == 'equipo':
        return 'equipo'
    return 'si'


def _venta_form_cliente(post_data, cliente_actual=None):
    """Formulario del cliente de una venta cuando sí aplican sus datos.

    Si la cédula ya existe se actualiza ese cliente. Al editar se conserva el
    cliente de la venta, salvo que fuera «Consumidor final»: ese registro es
    compartido y nunca se edita desde una venta.
    """
    cedula = (post_data.get('cli-cedula') or '').strip()
    existente = Cliente.objects.filter(cedula=cedula).first() if cedula else None
    if cliente_actual and not _es_consumidor_final(cliente_actual):
        instancia = cliente_actual
    else:
        instancia = existente
    form = ClienteForm(post_data, prefix='cli', instance=instancia)
    if cedula == CEDULA_CONSUMIDOR_FINAL:
        form.add_error('cedula', 'Para «Consumidor final» elige «No» en ¿Aplica dato del cliente?')
    return form


def _aplicar_inventario_a_venta(venta, selecciones, linea='producto'):
    """Descuenta stock y crea las relaciones dentro de la transacción de venta."""
    for item_id, cantidad, observacion in selecciones:
        item = InventarioItem.objects.select_for_update().filter(pk=item_id).first()
        if not item:
            raise ValueError('Uno de los productos seleccionados ya no existe en inventario.')
        if item.linea != linea:
            raise ValueError(
                f'«{item.producto}» no pertenece al {_venta_linea(linea)["inventario"]}.'
            )
        if item.estado != 'disponible' or item.cantidad < cantidad:
            raise ValueError(
                f'No hay suficiente disponibilidad para «{item.producto}». '
                f'Solo quedan {item.cantidad} unidad(es).'
            )
        item.cantidad -= cantidad
        item.save(update_fields=['cantidad', 'actualizado'])
        VentaInventarioItem.objects.create(
            venta=venta,
            inventario_item=item,
            cantidad=cantidad,
            observacion=observacion,
        )


def _actualizar_observaciones_inventario_venta(venta, selecciones):
    """Actualiza solo las notas de productos ya vinculados a una venta."""
    relaciones = {
        relacion.inventario_item_id: relacion
        for relacion in VentaInventarioItem.objects.filter(venta=venta)
    }
    for item_id, _cantidad, observacion in selecciones:
        relacion = relaciones.get(item_id)
        if relacion and relacion.observacion != observacion:
            relacion.observacion = observacion
            relacion.save(update_fields=['observacion', 'actualizado'])


def _devolver_inventario_de_venta(venta, relacion_ids=None):
    """Devuelve al inventario las unidades de una relación o de toda la venta."""
    relaciones = VentaInventarioItem.objects.select_for_update().select_related('inventario_item').filter(
        venta=venta,
    )
    if relacion_ids is not None:
        relaciones = relaciones.filter(pk__in=relacion_ids)
    for relacion in relaciones:
        item = InventarioItem.objects.select_for_update().get(pk=relacion.inventario_item_id)
        item.cantidad += relacion.cantidad
        item.save(update_fields=['cantidad', 'actualizado'])
        relacion.delete()


@tecnico_requerido
@require_GET
def venta_inventario_catalogo(request):
    """Catálogo compacto para el selector de inventario de ventas."""
    q = ' '.join((request.GET.get('q') or '').strip().split())
    ubicacion = (request.GET.get('ubicacion') or '').strip()
    sede = (request.GET.get('sede') or '').strip()
    categoria = (request.GET.get('categoria') or '').strip()
    tipo = (request.GET.get('tipo') or '').strip()
    # Cada venta saca de un solo inventario: el de producto o el reacondicionado.
    linea = _venta_linea((request.GET.get('linea') or '').strip())['slug']
    items = InventarioItem.objects.filter(
        linea=linea,
        sede__in=['guayaquil', 'quito'],
    ).order_by('producto', 'marca', 'modelo')
    ubicaciones_validas = {opcion['slug'] for opcion in VENTA_INVENTARIO_UBICACIONES}
    if ubicacion in ubicaciones_validas:
        items = items.filter(ubicacion=ubicacion)
    elif sede in INVENTARIO_SEDES:
        items = items.filter(sede=sede)
    if categoria in INVENTARIO_CATEGORIAS:
        items = items.filter(categoria=categoria)
    if tipo:
        items = items.filter(tipo=tipo)
    if q:
        items = items.filter(
            Q(producto__icontains=q)
            | Q(codigo__icontains=q)
            | Q(categoria__icontains=q)
            | Q(tipo__icontains=q)
            | Q(marca__icontains=q)
            | Q(modelo__icontains=q)
            | Q(observacion__icontains=q)
            | Q(causa_no_disponible__icontains=q)
        )
    datos = [_inventario_item_venta_json(item) for item in items[:200]]
    return JsonResponse({'items': datos})


@tecnico_requerido
@require_POST
@transaction.atomic
def venta_inventario_agregar(request, pk):
    """Añade un producto a una venta ya creada y descuenta sus unidades."""
    venta = get_object_or_404(IngresoEquipo, pk=pk, sede='ventas')
    try:
        item_id = int(request.POST.get('item_id'))
        cantidad = int(request.POST.get('cantidad'))
    except (TypeError, ValueError):
        return JsonResponse({'ok': False, 'error': 'Selecciona una cantidad válida.'}, status=400)
    if cantidad < 1:
        return JsonResponse({'ok': False, 'error': 'La cantidad debe ser mayor que cero.'}, status=400)
    try:
        observacion = _venta_observacion_producto_limpia(request.POST.get('observacion'))
    except ValueError as exc:
        return JsonResponse({'ok': False, 'error': str(exc)}, status=400)

    item = get_object_or_404(InventarioItem.objects.select_for_update(), pk=item_id)
    if venta.productos_inventario.exists() and item.linea != _venta_linea_de(venta):
        return JsonResponse({
            'ok': False,
            'error': 'Una venta no puede mezclar productos y equipos reacondicionados.',
        }, status=400)
    if item.estado != 'disponible' or item.cantidad < cantidad:
        return JsonResponse({
            'ok': False,
            'error': f'Solo quedan {item.cantidad} unidad(es) disponibles de «{item.producto}».',
        }, status=409)

    relacion, creada = VentaInventarioItem.objects.select_for_update().get_or_create(
        venta=venta,
        inventario_item=item,
        defaults={'cantidad': cantidad, 'observacion': observacion},
    )
    if not creada:
        relacion.cantidad += cantidad
        update_fields = ['cantidad', 'actualizado']
        if observacion:
            relacion.observacion = observacion
            update_fields.append('observacion')
        relacion.save(update_fields=update_fields)
    item.cantidad -= cantidad
    item.save(update_fields=['cantidad', 'actualizado'])
    avisar_cambio(request.user, 'venta_editada', f'Agregó a la venta: {item.producto} ({cantidad} und.).', ingreso=venta)
    return JsonResponse({
        'ok': True,
        'producto': _venta_inventario_item_json(relacion),
        'disponible': item.cantidad,
    })


@tecnico_requerido
@require_POST
@transaction.atomic
def venta_inventario_actualizar_cantidad(request, pk, relacion_pk):
    """Actualiza la cantidad vendida y compensa la diferencia en inventario."""
    venta = get_object_or_404(IngresoEquipo, pk=pk, sede='ventas')
    relacion = get_object_or_404(
        VentaInventarioItem.objects.select_for_update(),
        pk=relacion_pk,
        venta=venta,
    )
    try:
        nueva_cantidad = int(request.POST.get('cantidad'))
    except (TypeError, ValueError):
        return JsonResponse({'ok': False, 'error': 'Selecciona una cantidad válida.'}, status=400)
    if nueva_cantidad < 1:
        return JsonResponse({'ok': False, 'error': 'La cantidad debe ser mayor que cero.'}, status=400)

    item = InventarioItem.objects.select_for_update().get(pk=relacion.inventario_item_id)
    cantidad_actual = relacion.cantidad
    diferencia = nueva_cantidad - cantidad_actual

    if diferencia > 0:
        if item.estado != 'disponible' or item.cantidad < diferencia:
            return JsonResponse({
                'ok': False,
                'error': f'Solo puedes aumentar {item.cantidad} unidad(es) adicionales de «{item.producto}».',
            }, status=409)
        item.cantidad -= diferencia
    elif diferencia < 0:
        item.cantidad += abs(diferencia)

    if diferencia:
        item.save(update_fields=['cantidad', 'actualizado'])
        relacion.cantidad = nueva_cantidad
        relacion.save(update_fields=['cantidad', 'actualizado'])
        avisar_cambio(
            request.user, 'venta_editada',
            f'Cambió en la venta la cantidad de {item.producto} de {cantidad_actual} a {nueva_cantidad}.',
            ingreso=venta,
        )

    return JsonResponse({
        'ok': True,
        'producto': _venta_inventario_item_json(relacion),
        'disponible': item.cantidad,
    })


@tecnico_requerido
@require_POST
@transaction.atomic
def venta_inventario_actualizar_observacion(request, pk, relacion_pk):
    """Actualiza la observación de un producto vendido sin mover stock."""
    venta = get_object_or_404(IngresoEquipo, pk=pk, sede='ventas')
    relacion = get_object_or_404(
        VentaInventarioItem.objects.select_for_update().select_related('inventario_item'),
        pk=relacion_pk,
        venta=venta,
    )
    try:
        observacion = _venta_observacion_producto_limpia(request.POST.get('observacion'))
    except ValueError as exc:
        return JsonResponse({'ok': False, 'error': str(exc)}, status=400)

    relacion.observacion = observacion
    relacion.save(update_fields=['observacion', 'actualizado'])
    avisar_cambio(
        request.user, 'venta_editada',
        f'Cambió en la venta la observación de {relacion.inventario_item.producto}.',
        ingreso=venta,
    )
    return JsonResponse({
        'ok': True,
        'producto': _venta_inventario_item_json(relacion),
    })


@tecnico_requerido
@require_POST
@transaction.atomic
def venta_inventario_quitar(request, pk, relacion_pk):
    """Quita un producto de una venta y devuelve sus unidades al inventario."""
    venta = get_object_or_404(IngresoEquipo, pk=pk, sede='ventas')
    relacion = get_object_or_404(
        VentaInventarioItem.objects.select_for_update(),
        pk=relacion_pk,
        venta=venta,
    )
    cantidad_devuelta = relacion.cantidad
    item = InventarioItem.objects.select_for_update().get(pk=relacion.inventario_item_id)
    item.cantidad += cantidad_devuelta
    item.save(update_fields=['cantidad', 'actualizado'])
    relacion.delete()
    avisar_cambio(
        request.user, 'venta_editada',
        f'Quitó de la venta: {item.producto} ({cantidad_devuelta} und.).',
        ingreso=venta,
    )
    return JsonResponse({'ok': True, 'cantidad_devuelta': cantidad_devuelta})

@tecnico_requerido
def venta_menu(request):
    """Menú de ventas: registrar nueva / ver lista."""
    ventas = list(IngresoEquipo.objects.filter(sede='ventas').prefetch_related('abonos'))
    total = len(ventas)
    total_parciales = sum(1 for venta in ventas if _venta_con_pago_parcial(venta))
    total_completas = total - total_parciales
    return render(request, 'ventas/menu.html', {
        'total': total,
        'total_parciales': total_parciales,
        'total_completas': total_completas,
    })


def _venta_con_pago_parcial(venta):
    """
    Una venta pertenece al flujo parcial si nació con abono inicial menor al
    valor total o si ya tiene abonos posteriores. Se mantiene en esa lista
    aunque luego el saldo quede pagado.
    """
    if venta.sede != 'ventas':
        return False
    valor = venta.valor_efectivo_a_cobrar or D('0.00')
    # El domicilio de la venta se paga completo al registrar: cuenta como pagado.
    anticipo = (venta.abono_anticipo or D('0.00')) + (venta.domicilio_cobrado or D('0.00'))
    return venta.abonos.exists() or (valor > D('0.00') and anticipo < valor)


def _preparar_post_venta(post_data):
    """
    Completa los campos del formulario de ingreso que no se muestran en ventas.
    Ventas reutiliza IngresoEquipoForm, pero omite diagnóstico/técnico/estado
    en la pantalla; sin estos defaults el formulario puede fallar en silencio.
    """
    defaults_si_falta = {
        'ing-marca': 'N/A',
        'ing-modelo_serie': 'N/A',
        'ing-serie': '',
        'ing-tipo_equipo': 'otro',
        'ing-tipo_equipo_otro': '',
        'ing-accesorios_entregados': 'Ninguno',
        'ing-abono_anticipo': '0.00',
        'ing-compra_metodo_pago': 'efectivo',
        'ing-compra_banco': '',
        'ing-compra_banco_otro': '',
        'ing-compra_tarjeta_app': '',
        'ing-compra_comprobante_url': '',
        'ing-compra_monto_1': '',
        'ing-compra_metodo_1': '',
        'ing-compra_banco_1': '',
        'ing-compra_banco_otro_1': '',
        'ing-compra_tarjeta_app_1': '',
        'ing-compra_monto_2': '',
        'ing-compra_metodo_2': '',
        'ing-compra_banco_2': '',
        'ing-compra_banco_otro_2': '',
        'ing-compra_tarjeta_app_2': '',
        'ing-anticipo_metodo': 'efectivo',
        'ing-anticipo_banco': '',
        'ing-anticipo_banco_otro': '',
        'ing-anticipo_tarjeta_app': '',
        'ing-anticipo_comprobante_url': '',
        'ing-anticipo_monto_1': '',
        'ing-anticipo_metodo_1': '',
        'ing-anticipo_banco_1': '',
        'ing-anticipo_monto_2': '',
        'ing-anticipo_metodo_2': '',
        'ing-anticipo_banco_2': '',
        'ing-equipo_garantia': '',
        'ing-equipo_garantia_manual': '',
        'ing-motivo_garantia': '',
        'ing-firma_cliente_opcion': 'no',
        'ing-firma_cliente_imagen': '',
    }
    for campo, valor in defaults_si_falta.items():
        if not post_data.get(campo):
            post_data[campo] = valor

    if _venta_usa_valor_desde_inventario(post_data):
        try:
            total_inventario = _venta_total_desde_inventario(_venta_inventario_selecciones(post_data))
        except ValueError:
            total_inventario = None
        if total_inventario is not None:
            post_data['ing-valor_acordado'] = f'{total_inventario:.2f}'

    # En ventas de producto el pago puede ser directo o por abono.
    # Pago directo: el abono inicial refleja el valor total a cobrar.
    # Pago por abono: se respeta el monto parcial ingresado por el usuario.
    valor_venta = (post_data.get('ing-valor_acordado') or '').strip()
    modalidad_pago = (post_data.get('venta_pago_modalidad') or 'directo').strip()
    if valor_venta and modalidad_pago != 'abono':
        post_data['ing-abono_anticipo'] = valor_venta.replace(',', '.')

    # El diagnóstico no aplica a ventas, pero IngresoEquipoForm exige el método.
    post_data['ing-diagnostico_inmediato'] = 'no'
    post_data['ing-valor_diagnostico'] = '0.00'
    post_data['ing-diagnostico_metodo'] = 'efectivo'
    post_data['ing-diagnostico_banco'] = ''
    post_data['ing-diagnostico_banco_otro'] = ''
    post_data['ing-diagnostico_tarjeta_app'] = ''
    post_data['ing-diagnostico_comprobante_url'] = ''
    post_data['ing-diagnostico_monto_1'] = ''
    post_data['ing-diagnostico_metodo_1'] = ''
    post_data['ing-diagnostico_banco_1'] = ''
    post_data['ing-diagnostico_monto_2'] = ''
    post_data['ing-diagnostico_metodo_2'] = ''
    post_data['ing-diagnostico_banco_2'] = ''

    # IngresoEquipoForm oculta la opción "entregado"; validamos como ingreso
    # normal y luego forzamos el estado final de venta antes de guardar.
    post_data['ing-estado'] = 'ingresado'
    post_data['ing-subestado_reparacion'] = ''
    post_data['ing-subestado_entregado'] = ''


def _configurar_form_venta(ing_form):
    ing_form.fields['tecnico_encargado'].required = True
    ing_form.fields['tecnico_encargado'].label = 'Técnico vendió'
    # El domicilio se paga con el mismo método: en mixto, las partes lo incluyen.
    if ing_form.is_bound:
        ing_form.domicilio_en_pago_mixto = _valor_domicilio_venta(ing_form.data)
    ing_form.fields['tecnico_encargado'].empty_label = '— Selecciona el técnico que vendió —'
    if 'equipo_garantia' in ing_form.fields:
        ing_form.fields['equipo_garantia'].required = False
    # En ventas el detalle se genera desde los productos elegidos en inventario.
    # El campo queda oculto para conservar listados, exportes y bitacora.
    ing_form.fields['problema_reportado'].required = False
    ing_form.fields['problema_reportado'].widget.attrs['placeholder'] = 'Ej.: 1 Tinta Epson Negra, 2 Cables USB'


def _venta_pago_contexto(post_data=None, venta=None):
    if post_data is not None:
        factura_realizada = (post_data.get('venta_factura_realizada') or 'no').strip()
        modalidad = (post_data.get('venta_pago_modalidad') or 'directo').strip()
        return {
            'modalidad': modalidad if modalidad in ('directo', 'abono') else 'directo',
            'valor_desde_inventario': _venta_usa_valor_desde_inventario(post_data),
            'factura_realizada': factura_realizada if factura_realizada in ('si', 'no') else 'no',
            'factura_nombres': (post_data.get('venta_factura_nombres') or '').strip(),
            'factura_cedula': (post_data.get('venta_factura_cedula') or '').strip(),
            'factura_correo': (post_data.get('venta_factura_correo') or '').strip(),
            'aplica_retencion': (
                'si' if (post_data.get('venta_aplica_retencion') or '').strip() == 'si' else 'no'
            ),
            'valor_con_retencion': (post_data.get('venta_valor_con_retencion') or '').strip(),
        }
    if venta is not None:
        valor = venta.valor_efectivo_a_cobrar or D('0.00')
        abono = (venta.abono_anticipo or D('0.00')) + (venta.domicilio_cobrado or D('0.00'))
        modalidad = 'abono' if (valor > D('0.00') and abono < valor) or venta.abonos.exists() else 'directo'
        return {
            'modalidad': modalidad,
            'valor_desde_inventario': False,
            'factura_realizada': venta.factura_realizada or 'no',
            'factura_nombres': venta.factura_nombres or '',
            'factura_cedula': venta.factura_cedula or '',
            'factura_correo': venta.factura_correo or '',
            'aplica_retencion': venta.aplica_retencion or 'no',
            'valor_con_retencion': venta.valor_con_retencion,
        }
    return {
        'modalidad': 'directo',
        'valor_desde_inventario': True,
        'factura_realizada': 'no',
        'factura_nombres': '',
        'factura_cedula': '',
        'factura_correo': '',
        'aplica_retencion': 'no',
        'valor_con_retencion': '',
    }


def _venta_domicilio_contexto(post_data=None, venta=None):
    """Bloque «¿Se hizo a domicilio?» de la venta: del POST, de la venta o vacío (No).

    El domicilio no tiene método propio: se cobra con el mismo método de la venta.
    """
    if post_data is not None:
        return {
            'a_domicilio': 'si' if (post_data.get('venta_a_domicilio') or '').strip() == 'si' else 'no',
            'valor': (post_data.get('venta_domicilio_valor') or '').strip(),
        }
    if venta is not None and venta.a_domicilio == 'si':
        valor = venta.valor_domicilio
        return {'a_domicilio': 'si', 'valor': '' if valor is None else f'{valor:.2f}'}
    return {'a_domicilio': 'no', 'valor': ''}


def _monto_venta(texto):
    """Monto escrito en la venta (mayor a $0.00); None si no es válido."""
    try:
        valor = D(str(texto or '').strip().replace(',', '.'))
    except (InvalidOperation, ValueError):
        return None
    if not valor.is_finite() or valor <= D('0.00') or valor >= D('100000000'):
        return None
    return valor.quantize(D('0.01'))


def _valor_domicilio_venta(post_data):
    """Valor a domicilio de la venta (None con «No» o si no es válido)."""
    dom = _venta_domicilio_contexto(post_data)
    if dom['a_domicilio'] != 'si':
        return None
    return _monto_venta(dom['valor'])


def _validar_domicilio_venta(post_data, ing_form):
    """Con «A domicilio: Sí», el valor es obligatorio (se paga con el método de la venta)."""
    dom = _venta_domicilio_contexto(post_data)
    if dom['a_domicilio'] == 'si' and _monto_venta(dom['valor']) is None:
        _agregar_error_pago_venta(ing_form, 'Ingresa el valor a domicilio (mayor a $0.00).')


def _venta_initial_pago_mixto(venta):
    """Al editar una venta mixta con domicilio, cada parte muestra producto + domicilio."""
    if venta.anticipo_metodo != 'mixto' or venta.domicilio_metodo != 'mixto':
        return {}
    initial = {}
    for numero in (1, 2):
        producto = getattr(venta, f'anticipo_monto_{numero}') or D('0.00')
        domicilio = getattr(venta, f'domicilio_monto_{numero}') or D('0.00')
        initial[f'anticipo_monto_{numero}'] = producto + domicilio
    return initial


def _aplicar_domicilio_venta(venta, post_data):
    """Guarda el domicilio de la venta con el mismo método de pago de la venta.

    Con «No» todo queda en $0.00, como antes. En pago mixto, las dos partes
    escritas cubren producto + domicilio; el domicilio se reparte entre las
    dos partes en proporción a lo que pagó cada una.
    """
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
    valor = _valor_domicilio_venta(post_data)
    if valor is None:
        venta.a_domicilio = 'no'
        venta.valor_domicilio = D('0.00')
        venta.domicilio_cobrado = D('0.00')
        venta.domicilio_metodo = 'efectivo'
        return

    # El domicilio se cobra completo al registrar, también en ventas por abono.
    venta.a_domicilio = 'si'
    venta.valor_domicilio = valor
    venta.domicilio_cobrado = valor
    venta.domicilio_metodo = venta.anticipo_metodo or 'efectivo'
    if venta.domicilio_metodo != 'mixto':
        venta.domicilio_banco = venta.anticipo_banco or ''
        venta.domicilio_banco_otro = venta.anticipo_banco_otro or ''
        venta.domicilio_tarjeta_app = venta.anticipo_tarjeta_app or ''
        venta.domicilio_comprobante_url = venta.anticipo_comprobante_url or ''
        return

    parte_1 = venta.anticipo_monto_1 or D('0.00')
    parte_2 = venta.anticipo_monto_2 or D('0.00')
    total = parte_1 + parte_2
    domicilio_1 = (valor * parte_1 / total).quantize(D('0.01'), rounding=ROUND_HALF_UP) if total else valor
    domicilio_2 = valor - domicilio_1
    venta.anticipo_monto_1 = parte_1 - domicilio_1
    venta.anticipo_monto_2 = parte_2 - domicilio_2
    venta.domicilio_monto_1 = domicilio_1
    venta.domicilio_metodo_1 = venta.anticipo_metodo_1 or ''
    venta.domicilio_banco_1 = venta.anticipo_banco_1 or ''
    venta.domicilio_monto_2 = domicilio_2
    venta.domicilio_metodo_2 = venta.anticipo_metodo_2 or ''
    venta.domicilio_banco_2 = venta.anticipo_banco_2 or ''


def _valor_retencion_venta(texto):
    """Convierte el valor con retención escrito en la venta; None si no es válido."""
    try:
        valor = D(str(texto or '').strip().replace(',', '.'))
    except (InvalidOperation, ValueError):
        return None
    if not valor.is_finite() or valor <= D('0.00') or valor >= D('100000000'):
        return None
    return valor.quantize(D('0.01'))


def _agregar_error_pago_venta(ing_form, mensaje):
    ing_form.add_error(None, mensaje)


def _validar_pago_venta(post_data, ing_form):
    valor = ing_form.cleaned_data.get('valor_acordado')
    if valor is None or valor <= D('0.00'):
        ing_form.add_error('valor_acordado', 'Ingresa el valor total de la venta.')
        return

    modalidad_pago = (post_data.get('venta_pago_modalidad') or 'directo').strip()
    if modalidad_pago not in ('directo', 'abono'):
        modalidad_pago = 'directo'

    abono_inicial = ing_form.cleaned_data.get('abono_anticipo') or D('0.00')
    if modalidad_pago == 'abono':
        if abono_inicial <= D('0.00'):
            ing_form.add_error('abono_anticipo', 'Ingresa el monto del abono inicial.')
        if abono_inicial >= valor:
            ing_form.add_error(
                'abono_anticipo',
                'Para pago por abono, el monto inicial debe ser menor al valor total de la venta.',
            )
    else:
        abono_inicial = valor

    # El domicilio se paga con el mismo método: el mixto cubre producto + domicilio.
    monto_a_validar = abono_inicial + (_valor_domicilio_venta(post_data) or D('0.00'))

    metodo = ing_form.cleaned_data.get('anticipo_metodo')
    metodos_validos = {codigo for codigo, _ in IngresoEquipo.METODOS_PAGO}
    if metodo not in metodos_validos:
        _agregar_error_pago_venta(ing_form, 'Selecciona el método de pago de la venta.')
        return

    banco = ing_form.cleaned_data.get('anticipo_banco')
    banco_otro = (ing_form.cleaned_data.get('anticipo_banco_otro') or '').strip()
    tarjeta_app = ing_form.cleaned_data.get('anticipo_tarjeta_app')

    if metodo == 'transferencia':
        if not banco:
            _agregar_error_pago_venta(ing_form, 'Indica el banco usado para la transferencia.')
        if banco == 'otro' and not banco_otro:
            _agregar_error_pago_venta(ing_form, 'Escribe el nombre del banco usado en la transferencia.')
    elif metodo == 'tarjeta':
        if not tarjeta_app:
            _agregar_error_pago_venta(ing_form, 'Selecciona la aplicación o tarjeta usada para el pago.')
    elif metodo == 'mixto':
        monto_1 = ing_form.cleaned_data.get('anticipo_monto_1') or D('0.00')
        monto_2 = ing_form.cleaned_data.get('anticipo_monto_2') or D('0.00')
        metodo_1 = ing_form.cleaned_data.get('anticipo_metodo_1')
        metodo_2 = ing_form.cleaned_data.get('anticipo_metodo_2')
        banco_1 = ing_form.cleaned_data.get('anticipo_banco_1')
        banco_2 = ing_form.cleaned_data.get('anticipo_banco_2')

        if monto_1 <= 0:
            _agregar_error_pago_venta(ing_form, 'Ingresa el primer monto del pago mixto.')
        if monto_2 <= 0:
            _agregar_error_pago_venta(ing_form, 'Ingresa el segundo monto del pago mixto.')
        if not metodo_1 or metodo_1 == 'mixto':
            _agregar_error_pago_venta(ing_form, 'Selecciona un método válido para la primera parte del pago mixto.')
        elif metodo_1 == 'transferencia' and not banco_1:
            _agregar_error_pago_venta(ing_form, 'Selecciona el banco de la primera transferencia.')
        if not metodo_2 or metodo_2 == 'mixto':
            _agregar_error_pago_venta(ing_form, 'Selecciona un método válido para la segunda parte del pago mixto.')
        elif metodo_2 == 'transferencia' and not banco_2:
            _agregar_error_pago_venta(ing_form, 'Selecciona el banco de la segunda transferencia.')
        if (monto_1 + monto_2) != monto_a_validar:
            _agregar_error_pago_venta(
                ing_form,
                f'La suma del pago mixto debe ser igual al monto cobrado ahora: ${monto_a_validar:.2f}.',
            )

    _validar_domicilio_venta(post_data, ing_form)

    factura = _venta_pago_contexto(post_data)
    if factura['factura_realizada'] == 'si':
        if not factura['factura_nombres']:
            _agregar_error_pago_venta(ing_form, 'Completa los nombres o razón social para la factura.')
        if not factura['factura_cedula']:
            _agregar_error_pago_venta(ing_form, 'Completa la cédula o RUC para la factura.')
        if not factura['factura_correo']:
            _agregar_error_pago_venta(ing_form, 'Completa el correo para la factura.')
        else:
            try:
                validate_email(factura['factura_correo'])
            except ValidationError:
                _agregar_error_pago_venta(ing_form, 'Ingresa un correo válido para la factura.')
        if (
            factura['aplica_retencion'] == 'si'
            and _valor_retencion_venta(factura['valor_con_retencion']) is None
        ):
            _agregar_error_pago_venta(ing_form, 'Ingresa el valor con retención (mayor a $0.00).')


def _limpiar_pago_venta(venta):
    metodo = venta.anticipo_metodo
    if metodo == 'efectivo':
        venta.anticipo_banco = ''
        venta.anticipo_banco_otro = ''
        venta.anticipo_tarjeta_app = ''
        venta.anticipo_comprobante_url = ''
    elif metodo == 'transferencia':
        venta.anticipo_tarjeta_app = ''
    elif metodo == 'tarjeta':
        venta.anticipo_banco = ''
        venta.anticipo_banco_otro = ''
        venta.anticipo_comprobante_url = ''

    if metodo != 'mixto':
        venta.anticipo_monto_1 = None
        venta.anticipo_metodo_1 = ''
        venta.anticipo_banco_1 = ''
        venta.anticipo_monto_2 = None
        venta.anticipo_metodo_2 = ''
        venta.anticipo_banco_2 = ''
    else:
        venta.anticipo_banco = ''
        venta.anticipo_banco_otro = ''
        venta.anticipo_tarjeta_app = ''
        venta.anticipo_comprobante_url = ''


def _aplicar_pago_venta(venta, post_data):
    modalidad_pago = (post_data.get('venta_pago_modalidad') or 'directo').strip()
    if modalidad_pago != 'abono':
        venta.abono_anticipo = venta.valor_acordado or D('0.00')
    _limpiar_pago_venta(venta)
    _aplicar_domicilio_venta(venta, post_data)

    factura = _venta_pago_contexto(post_data)
    venta.factura_realizada = factura['factura_realizada']
    if factura['factura_realizada'] == 'si':
        venta.factura_nombres = factura['factura_nombres']
        venta.factura_cedula = factura['factura_cedula']
        venta.factura_correo = factura['factura_correo']
    else:
        venta.factura_nombres = ''
        venta.factura_cedula = ''
        venta.factura_correo = ''

    if factura['factura_realizada'] == 'si' and factura['aplica_retencion'] == 'si':
        venta.aplica_retencion = 'si'
        venta.valor_con_retencion = _valor_retencion_venta(factura['valor_con_retencion'])
    else:
        venta.aplica_retencion = 'no'
        venta.valor_con_retencion = None


@tecnico_requerido
@transaction.atomic
def venta_registrar(request, linea='producto'):
    """Registra una nueva venta: de producto o de equipo reacondicionado."""
    linea_info = _venta_linea(linea)
    aplica_cliente = True
    if request.method == 'POST':
        post_data = request.POST.copy()
        _preparar_post_venta(post_data)

        aplica_cliente = _venta_aplica_cliente(post_data)
        ing_form = IngresoEquipoForm(post_data, prefix='ing')
        _configurar_form_venta(ing_form)

        cliente = None
        venta = None

        if aplica_cliente:
            cli_form = _venta_form_cliente(post_data)
            cliente_ok = cli_form.is_valid()
        else:
            # Sin datos del cliente: la venta va a nombre de «Consumidor final».
            cli_form = ClienteForm(prefix='cli')
            cliente_ok = True

        if cliente_ok and ing_form.is_valid():
            _validar_pago_venta(post_data, ing_form)

        if cliente_ok and ing_form.is_valid():
            try:
                selecciones = _venta_inventario_selecciones(post_data)
                if not selecciones:
                    raise ValueError(
                        f'Selecciona al menos un {linea_info["unidad"]} del '
                        f'{linea_info["inventario"]} para registrar la venta.'
                    )
                with transaction.atomic():
                    cliente = cli_form.save() if aplica_cliente else _cliente_consumidor_final()
                    venta = ing_form.save(commit=False)
                    venta.cliente = cliente
                    venta.sede = 'ventas'
                    venta.registrado_por = request.user
                    venta.estado = 'entregado'
                    venta.subestado_entregado = 'con_solucion'
                    _aplicar_pago_venta(venta, post_data)
                    venta.save()
                    _aplicar_inventario_a_venta(venta, selecciones, linea_info['slug'])
                    if selecciones and not (venta.problema_reportado or '').strip():
                        venta.problema_reportado = _resumen_venta_inventario(venta)
                        venta.save(update_fields=['problema_reportado', 'actualizado'])
            except ValueError as exc:
                ing_form.add_error(None, str(exc))
                cliente = None
                venta = None
            else:
                registrar_bitacora(
                    request.user,
                    'venta_producto',
                    _texto_venta_bitacora(venta),
                    ingreso=venta,
                    dedupe_key=f'venta:{venta.pk}:creada',
                )

                messages.success(request, f'Venta {venta.codigo_equipo} registrada para {cliente.nombres}.')
                if _venta_con_pago_parcial(venta):
                    return redirect('econotec:venta_lista_parciales')
                return redirect('econotec:venta_lista')
            
    else:
        cli_form = ClienteForm(prefix='cli')
        initial = {
            'fecha_ingreso': date.today(),
            'estado': 'entregado',
            'subestado_entregado': 'con_solucion', # Asumimos la venta está finalizada y entregada
            'diagnostico_inmediato': 'no',
            'accesorios_entregados': 'Ninguno',
            'marca': 'N/A',
            'modelo_serie': 'N/A',
            'serie': '',
            'tipo_equipo': 'otro',
            'firma_cliente_opcion': 'no',
        }
        if es_tecnico(request.user):
            initial['tecnico_encargado'] = request.user
        ing_form = IngresoEquipoForm(prefix='ing', initial=initial)
        _configurar_form_venta(ing_form)

    from .models import SEDE_PREFIJOS
    siguiente_numero = IngresoEquipo.siguiente_numero_equipo('ventas')
    siguiente_codigo = f"{siguiente_numero:03d}"
    inventario_seleccionados_json = (
        _venta_inventario_contexto_desde_post(request.POST)
        if request.method == 'POST' else []
    )

    return render(request, 'ventas/form.html', {
        'cli_form': cli_form,
        'ing_form': ing_form,
        'venta': None,
        'inventario_seleccionados_json': inventario_seleccionados_json,
        'venta_inventario_sedes_json': VENTA_INVENTARIO_UBICACIONES,
        'venta_inventario_categorias_json': _venta_inventario_categorias_json(linea_info['slug']),
        'venta_pago_form': _venta_pago_contexto(request.POST if request.method == 'POST' else None),
        'venta_domicilio_form': _venta_domicilio_contexto(request.POST if request.method == 'POST' else None),
        'modo': 'registrar',
        'venta_linea': linea_info,
        'venta_aplica_cliente': _venta_opcion_cliente(request, aplica_cliente),
        'titulo': linea_info['titulo'],
        'siguiente_numero': siguiente_numero,
        'siguiente_codigo': siguiente_codigo,
    })

@tecnico_requerido
@transaction.atomic
def venta_editar(request, pk):
    """Edita una venta existente."""
    venta = get_object_or_404(IngresoEquipo, pk=pk, sede='ventas')

    if request.method == 'POST':
        post_data = request.POST.copy()
        _preparar_post_venta(post_data)
            
        aplica_cliente = _venta_aplica_cliente(post_data)
        cliente_anterior = venta.cliente
        if aplica_cliente:
            cli_form = _venta_form_cliente(post_data, cliente_actual=cliente_anterior)
            cliente_ok = cli_form.is_valid()
        else:
            cli_form = ClienteForm(prefix='cli')
            cliente_ok = True
        ing_form = IngresoEquipoForm(
            post_data, prefix='ing', instance=venta, initial=_venta_initial_pago_mixto(venta),
        )
        _configurar_form_venta(ing_form)
        selecciones = []

        if cliente_ok and ing_form.is_valid():
            _validar_pago_venta(post_data, ing_form)
            try:
                selecciones = _venta_inventario_selecciones(post_data)
            except ValueError as exc:
                ing_form.add_error(None, str(exc))

        if cliente_ok and ing_form.is_valid():
            campos_cambiados = set(ing_form.changed_data or [])
            if aplica_cliente:
                campos_cambiados |= set(cli_form.changed_data or [])
                cliente_venta = cli_form.save()
            else:
                cliente_venta = _cliente_consumidor_final()
            if cliente_venta.pk != cliente_anterior.pk:
                campos_cambiados.add('cliente')
            venta = ing_form.save(commit=False)
            venta.cliente = cliente_venta
            venta.sede = 'ventas'
            venta.estado = 'entregado'
            venta.subestado_entregado = 'con_solucion'
            _aplicar_pago_venta(venta, post_data)
            venta.save()
            _actualizar_observaciones_inventario_venta(venta, selecciones)
            if campos_cambiados:
                registrar_bitacora(
                    request.user,
                    'venta_editada',
                    f'Venta de producto actualizada: #{venta.codigo_equipo} para {venta.cliente.nombres}.',
                    ingreso=venta,
                )
            messages.success(request, f'Venta {venta.codigo_equipo} actualizada.')
            if _venta_con_pago_parcial(venta):
                return redirect('econotec:venta_lista_parciales')
            return redirect('econotec:venta_lista')
    else:
        aplica_cliente = not _es_consumidor_final(venta.cliente)
        cli_form = (
            ClienteForm(prefix='cli', instance=venta.cliente)
            if aplica_cliente else ClienteForm(prefix='cli')
        )
        ing_form = IngresoEquipoForm(prefix='ing', instance=venta, initial=_venta_initial_pago_mixto(venta))

    _configurar_form_venta(ing_form)

    relaciones_inventario = venta.productos_inventario.select_related('inventario_item').all()

    return render(request, 'ventas/form.html', {
        'cli_form': cli_form,
        'ing_form': ing_form,
        'venta': venta,
        'inventario_seleccionados_json': [
            _venta_inventario_item_json(relacion) for relacion in relaciones_inventario
        ],
        'venta_inventario_sedes_json': VENTA_INVENTARIO_UBICACIONES,
        'venta_inventario_categorias_json': _venta_inventario_categorias_json(_venta_linea_de(venta)),
        'venta_pago_form': _venta_pago_contexto(request.POST if request.method == 'POST' else None, venta),
        'venta_domicilio_form': _venta_domicilio_contexto(
            request.POST if request.method == 'POST' else None, venta,
        ),
        'modo': 'editar',
        'venta_linea': _venta_linea(_venta_linea_de(venta)),
        'venta_aplica_cliente': _venta_opcion_cliente(request, aplica_cliente),
        'titulo': f'Editar Venta {venta.codigo_equipo}',
        'siguiente_numero': venta.numero_equipo,
        'siguiente_codigo': venta.codigo_equipo,
    })

@admin_requerido
@require_POST
def venta_eliminar(request, pk):
    """Elimina una venta."""
    venta = get_object_or_404(IngresoEquipo, pk=pk, sede='ventas')
    codigo = venta.codigo_equipo
    cliente = venta.cliente.nombres
    descripcion = _texto_limpio_bitacora(venta.problema_reportado, max_len=120)
    registrar_bitacora(
        request.user,
        'eliminacion',
        f'Venta de producto eliminada: {descripcion} #{codigo} de {cliente}.',
        ingreso=venta,
        codigo=codigo,
    )
    with transaction.atomic():
        _devolver_inventario_de_venta(venta)
        venta.delete()
    messages.success(request, 'Venta eliminada correctamente.')
    return redirect('econotec:venta_lista')

@tecnico_requerido
def venta_export(request):
    """Exportar ventas a Excel."""
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from io import BytesIO
    q = (request.GET.get('q') or '').strip()
    tecnico_vendio_filtro = (request.GET.get('tecnico_vendio') or '').strip()
    registrador_filtro = (request.GET.get('registrador') or '').strip()
    pago_filtro = (request.GET.get('pago') or '').strip()

    wb = Workbook()
    ws = wb.active
    ws.title = 'Ventas Econotec'

    headers = ['Código', 'Fecha', 'Cliente', 'Cédula', 'Descripción', 'Técnico vendió', 'Registrado por', 'Valor']
    for col, h in enumerate(headers, start=1):
        c = ws.cell(row=1, column=col, value=h)
        c.font = Font(bold=True, color='FFFFFF')
        c.fill = PatternFill('solid', fgColor='F97618')
        c.alignment = Alignment(horizontal='center')

    ventas = (
        IngresoEquipo.objects
        .select_related('cliente', 'tecnico_encargado', 'registrado_por')
        .prefetch_related('abonos')
        .filter(sede='ventas')
        .order_by('-fecha_ingreso', '-pk')
    )
    if tecnico_vendio_filtro.isdigit():
        ventas = ventas.filter(tecnico_encargado_id=tecnico_vendio_filtro)
    if registrador_filtro.isdigit():
        ventas = ventas.filter(registrado_por_id=registrador_filtro)
    ventas = filtrar_objetos_normalizado(ventas, q, texto_ingreso_busqueda)
    ventas = list(ventas)
    if pago_filtro == 'parcial':
        ventas = [v for v in ventas if _venta_con_pago_parcial(v)]
    elif pago_filtro != 'todos':
        ventas = [v for v in ventas if not _venta_con_pago_parcial(v)]

    for row, v in enumerate(ventas, start=2):
        ws.cell(row=row, column=1, value=v.codigo_equipo)
        ws.cell(row=row, column=2, value=v.fecha_ingreso.strftime('%d/%m/%Y'))
        ws.cell(row=row, column=3, value=v.cliente.nombres)
        ws.cell(row=row, column=4, value=v.cliente.cedula)
        ws.cell(row=row, column=5, value=v.problema_reportado)
        tecnico_vendio = f"{v.tecnico_encargado.first_name} {v.tecnico_encargado.last_name}".strip() if v.tecnico_encargado else 'N/A'
        tecnico_vendio = tecnico_vendio or (v.tecnico_encargado.username if v.tecnico_encargado else 'N/A')
        ws.cell(row=row, column=6, value=tecnico_vendio)
        registrador = f"{v.registrado_por.first_name} {v.registrado_por.last_name}".strip() if v.registrado_por else 'N/A'
        registrador = registrador or (v.registrado_por.username if v.registrado_por else 'N/A')
        ws.cell(row=row, column=7, value=registrador)
        ws.cell(row=row, column=8, value=v.valor_acordado)

    for col in range(1, 9):
        ws.column_dimensions[chr(64 + col)].width = 22

    buf = BytesIO()
    wb.save(buf)
    buf.seek(0)

    response = HttpResponse(
        buf.getvalue(),
        content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
    )
    response['Content-Disposition'] = 'attachment; filename="ventas_econotec.xlsx"'
    return response


@tecnico_requerido
def venta_lista(request):
    """Listado de ventas pagadas completas."""
    return _render_venta_lista(request, filtro_pago='completo')


@tecnico_requerido
def venta_lista_parciales(request):
    """Listado exclusivo de ventas que se registraron con pago parcial."""
    return _render_venta_lista(request, filtro_pago='parcial')


def _render_venta_lista(request, filtro_pago='completo'):
    """Renderiza lista de ventas completa o filtrada por pago parcial."""
    q = (request.GET.get('q') or '').strip()
    tecnico_vendio_filtro = (request.GET.get('tecnico_vendio') or '').strip()
    registrador_filtro = (request.GET.get('registrador') or '').strip()

    qs = (IngresoEquipo.objects
          .select_related('cliente', 'tecnico_encargado', 'registrado_por')
          .prefetch_related('abonos')
          .filter(sede='ventas')
          .order_by('-fecha_ingreso', '-pk'))

    if tecnico_vendio_filtro.isdigit():
        qs = qs.filter(tecnico_encargado_id=tecnico_vendio_filtro)
    if registrador_filtro.isdigit():
        qs = qs.filter(registrado_por_id=registrador_filtro)

    qs = filtrar_objetos_normalizado(qs, q, texto_ingreso_busqueda)

    from django.contrib.auth import get_user_model
    User = get_user_model()
    usuarios_all = User.objects.filter(is_active=True).order_by('first_name', 'username')
    from .forms import _queryset_tecnicos
    tecnicos_solo = _queryset_tecnicos()
    ventas = list(qs)
    if filtro_pago == 'parcial':
        ventas = [venta for venta in ventas if _venta_con_pago_parcial(venta)]
    else:
        ventas = [venta for venta in ventas if not _venta_con_pago_parcial(venta)]
    total = len(ventas)
    page_obj, querystring = paginar_resultados(request, ventas)
    for venta in page_obj.object_list:
        venta.wa_venta_link = whatsapp_link_venta_producto(venta)

    export_params = request.GET.copy()
    export_params.pop('pagina', None)
    if filtro_pago == 'parcial':
        export_params['pago'] = 'parcial'
    else:
        export_params['pago'] = 'completo'

    return render(request, 'ventas/lista.html', {
        'ingresos': page_obj.object_list,
        'page_obj': page_obj,
        'querystring': querystring,
        'q': q,
        'tecnico_vendio_filtro': tecnico_vendio_filtro,
        'registrador_filtro': registrador_filtro,
        'usuarios_all': usuarios_all,
        'tecnicos_solo': tecnicos_solo,
        'total': total,
        'lista_pago_parcial': filtro_pago == 'parcial',
        'lista_pago_completo': filtro_pago != 'parcial',
        'export_querystring': export_params.urlencode(),
    })


# ═════════════════════════════════════════════════════════════════
# Salida de Equipos
# ═════════════════════════════════════════════════════════════════

@tecnico_requerido
def salida_menu(request):
    """Menú de salidas."""
    # Los equipos a domicilio van aparte (ver ALCANCE_DOMICILIO).
    salidas_oficina = SalidaEquipo.objects.exclude(ingreso__a_domicilio='si')
    salidas_domicilio = SalidaEquipo.objects.filter(ingreso__a_domicilio='si')
    total = salidas_oficina.filter(fecha_retiro_real__isnull=True).count()
    listos_para_entregar = salidas_oficina.filter(
        estado_reparacion='pendiente_retiro',
        fecha_retiro_real__isnull=True,
    ).count()
    facturas_realizadas = SalidaEquipo.objects.filter(
        factura_realizada='si',
    ).count()
    return render(request, 'salidas/menu.html', {
        'total': total,
        'listos_para_entregar': listos_para_entregar,
        'total_domicilio': salidas_domicilio.count(),
        'domicilio_en_oficina': salidas_domicilio.filter(fecha_retiro_real__isnull=True).count(),
        'facturas_realizadas': facturas_realizadas,
    })


@tecnico_requerido
def salida_lista(request, solo_fuera_oficina=False):
    """Lista separada de equipos en oficina o con salida física confirmada."""
    if solo_fuera_oficina and not puede_confirmar_salida_fisica(request.user):
        # El técnico llega hasta «equipo finalizado»; la salida es de la asesora.
        messages.info(
            request,
            'Las salidas de la oficina las gestionan las asesoras y el administrador.',
        )
        return redirect('econotec:salida_lista')
    # Los equipos a domicilio tienen su propia lista (en casa del cliente o
    # llevados a la oficina); las listas de siempre no los muestran.
    alcance = alcance_domicilio(request)
    lista_domicilio = alcance == ALCANCE_DOMICILIO
    if lista_domicilio and solo_fuera_oficina:
        return redirect(f"{reverse('econotec:salida_lista')}?alcance={ALCANCE_DOMICILIO}")
    q = (request.GET.get('q') or '').strip()
    estado = (request.GET.get('estado') or '').strip()
    sede_filtro = (request.GET.get('sede') or '').strip().lower()
    tecnico_registro_filtro = (request.GET.get('tecnico_registro') or '').strip()
    tecnico_salida_filtro = (request.GET.get('tecnico_salida') or '').strip()
    # «Mis salidas de retiro» (perfil de la asesora) y el ranking del admin:
    # solo aplica a la lista de salidas físicas confirmadas.
    confirmo_filtro = (request.GET.get('confirmo') or '').strip()
    if not (solo_fuera_oficina and confirmo_filtro.isdigit()):
        confirmo_filtro = ''
    fecha_desde, fecha_hasta, fecha_preset = obtener_rango_fecha(request)
    # "Ver detalle" del ranking filtra los equipos fuera de oficina por la
    # fecha de finalización, la misma con la que el ranking los cuenta.
    por_finalizacion = (
        solo_fuera_oficina
        and request.GET.get('fecha_por') == 'finalizacion'
    )

    # Cada lista ofrece únicamente estados coherentes con su etapa física.
    # Dentro de la oficina se conservan los resultados de finalización;
    # fuera de la oficina solo corresponde el estado de salida confirmada.
    if lista_domicilio:
        estados_filtro = [
            *[
                (f'{ALCANCE_DOMICILIO}:{clave}', etiqueta)
                for clave, _estado, etiqueta in SalidaEquipo.ESTADOS_DOMICILIO
            ],
            ('oficina', '🏢 Llevado a la oficina'),
        ]
    elif solo_fuera_oficina:
        estados_filtro = [
            e for e in SalidaEquipo.ESTADO_REPARACION
            if e[0] == 'retirado'
        ]
    else:
        estados_filtro = [
            e for e in SalidaEquipo.ESTADO_REPARACION
            if e[0] not in ('retirado', 'chatarrerizacion')
        ]
    estados_validos = {valor for valor, _etiqueta in estados_filtro}
    if estado not in estados_validos:
        estado = ''

    qs = filtrar_alcance_domicilio(
        SalidaEquipo.objects.select_related(
            'ingreso', 'ingreso__cliente', 'registrado_por', 'tecnico_reparo',
            'retiro_confirmado_por', 'factura_asesora',
        ),
        alcance,
        campo='ingreso__a_domicilio',
    )
    if lista_domicilio:
        qs = qs.order_by('-fecha_salida', '-creado')
        campo_fecha_filtro = 'fecha_salida'
        etiqueta_fecha_filtro = 'Fecha de finalización'
        if estado == 'oficina':
            qs = qs.filter(finalizado_a_domicilio=False)
        elif estado:
            estados_domicilio = {
                f'{ALCANCE_DOMICILIO}:{clave}': est
                for clave, est, _etiqueta in SalidaEquipo.ESTADOS_DOMICILIO
            }
            qs = qs.filter(
                finalizado_a_domicilio=True,
                estado_reparacion=estados_domicilio[estado],
            )
    elif solo_fuera_oficina:
        qs = qs.filter(fecha_retiro_real__isnull=False).order_by(
            '-fecha_retiro_real', '-fecha_salida', '-creado',
        )
        if por_finalizacion:
            campo_fecha_filtro = 'fecha_salida'
            etiqueta_fecha_filtro = 'Fecha de finalización'
        else:
            campo_fecha_filtro = 'fecha_retiro_real'
            etiqueta_fecha_filtro = 'Fecha de salida física'
    else:
        qs = qs.filter(fecha_retiro_real__isnull=True).order_by(
            '-fecha_salida', '-creado',
        )
        campo_fecha_filtro = 'fecha_salida'
        etiqueta_fecha_filtro = 'Fecha de finalización'

    if estado and not lista_domicilio and not (solo_fuera_oficina and estado == 'retirado'):
        qs = qs.filter(estado_reparacion=estado)
    if sede_filtro in ('guayaquil', 'quito'):
        qs = qs.filter(ingreso__sede=sede_filtro)
    if tecnico_registro_filtro:
        qs = qs.filter(registrado_por_id=tecnico_registro_filtro)
    if tecnico_salida_filtro:
        qs = qs.filter(tecnico_reparo_id=tecnico_salida_filtro)
    if confirmo_filtro:
        qs = qs.filter(retiro_confirmado_por_id=confirmo_filtro)

    qs = aplicar_rango_fecha(qs, campo_fecha_filtro, fecha_desde, fecha_hasta)

    qs = filtrar_objetos_normalizado(qs, q, texto_salida_busqueda)

    from django.contrib.auth import get_user_model
    User = get_user_model()
    confirmo_usuario = (
        User.objects.filter(pk=confirmo_filtro).first() if confirmo_filtro else None
    )
    tecnicos_all = User.objects.filter(is_active=True).order_by('first_name', 'username')
    from .forms import _queryset_tecnicos
    tecnicos_solo = _queryset_tecnicos()

    total = total_resultados(qs)
    page_obj, querystring = paginar_resultados(request, qs)

    # Apartado automático «Hoy / Ayer / Este mes»: solo el número de equipos de
    # ese período (siempre el total del período, sin depender de los filtros
    # puestos). «Ver detalle» abre esta misma lista con la tabla filtrada
    # únicamente por esas fechas. Cada lista cuenta lo suyo:
    #   · fuera de la oficina → equipos con salida física confirmada;
    #   · dentro de la oficina → equipos finalizados que todavía no salen.
    # El período del mes va del día 1 a hoy: al cambiar de mes el rango se
    # recalcula y el contador arranca otra vez desde cero.
    hoy = timezone.localdate()
    ayer = hoy - timedelta(days=1)
    inicio_mes = hoy.replace(day=1)
    salidas_alcance = filtrar_alcance_domicilio(
        SalidaEquipo.objects.all(), alcance, campo='ingreso__a_domicilio',
    )
    if lista_domicilio:
        resumen_tipo = 'domicilio'
        resumen_titulo = 'Equipos finalizados a domicilio'
        resumen_nota = 'Equipos a domicilio finalizados en casa del cliente o llevados a la oficina.'
        resumen_base = salidas_alcance
        campo_resumen = 'fecha_salida'
        url_base = reverse('econotec:salida_lista')
    elif solo_fuera_oficina:
        resumen_tipo = 'salidas'
        resumen_titulo = 'Salidas de la oficina'
        resumen_nota = 'Equipos que ya salieron físicamente de la oficina.'
        resumen_base = salidas_alcance.filter(fecha_retiro_real__isnull=False)
        campo_resumen = 'fecha_retiro_real'
        url_base = reverse('econotec:salida_retiros_lista')
    else:
        resumen_tipo = 'finalizados'
        resumen_titulo = 'Equipos finalizados en la oficina'
        resumen_nota = 'Reparaciones terminadas que todavía no salen de la oficina.'
        resumen_base = salidas_alcance.filter(fecha_retiro_real__isnull=True)
        campo_resumen = 'fecha_salida'
        url_base = reverse('econotec:salida_lista')
    periodos = (
        ('hoy', 'Hoy', hoy, hoy, date_format(hoy, 'd/m/Y')),
        ('ayer', 'Ayer', ayer, ayer, date_format(ayer, 'd/m/Y')),
        (
            'este_mes', 'Este mes', inicio_mes, hoy,
            capfirst(date_format(hoy, 'F Y')),
        ),
    )
    resumen_salidas_dia = []
    for clave, etiqueta, desde_periodo, hasta_periodo, texto_periodo in periodos:
        parametros = QueryDict(mutable=True)
        if alcance:
            parametros['alcance'] = alcance
        parametros.update({
            'fecha_preset': clave,
            'fecha_desde': desde_periodo.isoformat(),
            'fecha_hasta': hasta_periodo.isoformat(),
        })
        resumen_salidas_dia.append({
            'clave': clave,
            'etiqueta': etiqueta,
            'fecha': desde_periodo,
            'periodo': texto_periodo,
            'total': resumen_base.filter(**{
                f'{campo_resumen}__gte': desde_periodo,
                f'{campo_resumen}__lte': hasta_periodo,
            }).count(),
            'url': f'{url_base}?{parametros.urlencode()}',
            'activo': (
                not por_finalizacion
                and fecha_desde == desde_periodo
                and fecha_hasta == hasta_periodo
                # El día 1 «Hoy» y «Este mes» son el mismo rango: manda el
                # preset con el que se abrió el detalle.
                and (not fecha_preset or fecha_preset == clave)
            ),
        })

    context = {
        'resumen_salidas_dia': resumen_salidas_dia,
        'resumen_tipo': resumen_tipo,
        'resumen_titulo': resumen_titulo,
        'resumen_nota': resumen_nota,
        'salidas': page_obj.object_list,
        'page_obj': page_obj,
        'querystring': querystring,
        'q': q,
        'estado_filtro': estado,
        'sede_filtro': sede_filtro,
        'tecnico_registro_filtro': tecnico_registro_filtro,
        'tecnico_salida_filtro': tecnico_salida_filtro,
        'confirmo_filtro': confirmo_filtro,
        'confirmo_usuario': confirmo_usuario,
        'tecnicos_all': tecnicos_all,
        'tecnicos_solo': tecnicos_solo,
        'estados': estados_filtro,
        'total': total,
        'lista_salidas_confirmadas': solo_fuera_oficina,
        'lista_domicilio': lista_domicilio,
        'alcance': alcance,
        'fecha_por_finalizacion': por_finalizacion,
        # La asesora no ve la fecha de finalización en las salidas físicas
        # confirmadas: para ella la fecha que cuenta es la de salida de la oficina.
        'ocultar_fecha_finalizacion': (
            solo_fuera_oficina
            and es_asesor(request.user)
            and not es_admin(request.user)
        ),
    }
    context.update(contexto_rango_fecha(
        fecha_desde,
        fecha_hasta,
        fecha_preset,
        etiqueta=etiqueta_fecha_filtro,
    ))
    return render(request, 'salidas/lista.html', context)


@tecnico_requerido
@transaction.atomic
def salida_registrar(request, ingreso_pk):
    """Registrar la salida de un equipo (cierre del ciclo de reparación)."""
    ingreso = get_object_or_404(IngresoEquipo, pk=ingreso_pk)

    if ingreso.estado in ('donado', 'equipo_a_comprar'):
        messages.warning(
            request,
            f'El equipo {ingreso.codigo_equipo} está en "{ingreso.get_estado_display()}" '
            'y se gestiona directamente desde el Registro Administrativo. No usa la finalización de reparación.'
        )
        return redirect('econotec:ingreso_detalle', pk=ingreso.pk)

    if hasattr(ingreso, 'salida'):
        messages.info(
            request,
            f'El equipo {ingreso.codigo_equipo} ya está finalizado. '
            'Puedes editarla aquí.'
        )
        return redirect('econotec:salida_editar', pk=ingreso.salida.pk)

    if ingreso.valor_acordado is None:
        messages.warning(
            request,
            'Por favor registra un valor acordado para finalizar el equipo.'
        )
        return redirect('econotec:ingreso_detalle', pk=ingreso.pk)

    if request.method == 'POST':
        salida_inst = SalidaEquipo(ingreso=ingreso)
        form = SalidaEquipoForm(request.POST, instance=salida_inst, estados_domicilio=True, pedir_asesora_factura=True, pedir_repuestos=True, pedir_reporte=True)
        if form.is_valid():
            salida = form.save(commit=False)
            salida.registrado_por = request.user
            salida.save()
            _sincronizar_notificacion_asesora(form, salida, request.user)
            _sincronizar_aviso_factura(request, form, salida)
            avisos_revision.avisar_subcategoria(salida, request.user)
            registrar_bitacora(
                request.user,
                'salida',
                _texto_salida_bitacora(salida),
                ingreso=ingreso,
                salida=salida,
                dedupe_key=f'salida:{salida.pk}:creada',
            )
            messages.success(
                request,
                f'Equipo {ingreso.codigo_equipo} finalizado como '
                f'"{salida.get_estado_reparacion_display()}".'
            )
            # La pantalla siguiente confirma, una sola vez, si el equipo sigue
            # dentro de la oficina o si su salida física ya ocurrió.
            request.session['confirmar_ubicacion_salida_id'] = salida.pk
            programar_sonido(request, 'equipo_finalizado')
            return redirect('econotec:salida_listo_aviso', pk=salida.pk)
    else:
        # Saldo pendiente sugerido como valor a cobrar
        saldo = ingreso.diferencia
        estado_salida_inicial = 'cortesia' if ingreso.estado == 'cortesia' else 'pendiente_retiro'
        # Desde la hoja del técnico con «No quiso reparar» se abre en «Revisión —
        # Cliente no quiso reparar», para que elija Sí o No en el valor adicional.
        if ingreso.estado != 'cortesia' and request.GET.get('estado') == 'revision:cliente_no_acepta':
            estado_salida_inicial = 'revision:cliente_no_acepta'
        metodo_salida_inicial = 'cortesia' if ingreso.estado == 'cortesia' else 'efectivo'
        salida_inst = SalidaEquipo(ingreso=ingreso)
        form = SalidaEquipoForm(instance=salida_inst, estados_domicilio=True, pedir_asesora_factura=True, pedir_repuestos=True, pedir_reporte=True, initial={
            'fecha_salida': date.today(),
            'estado_reparacion': estado_salida_inicial,
            'metodo_pago_final': metodo_salida_inicial,
            'valor_final_cobrado': 0,
            'tecnico_reparo': request.user if es_tecnico(request.user) else None,
        })

    return render(request, 'salidas/form.html', {
        'form': form,
        'ingreso': ingreso,
        'modo': 'registrar',
        'titulo': f'Finalizar Equipo — {ingreso.codigo_equipo}',
    })


@tecnico_requerido
@transaction.atomic
def salida_editar(request, pk):
    salida = get_object_or_404(
        SalidaEquipo.objects.select_related('ingreso', 'ingreso__cliente'),
        pk=pk,
    )
    if request.method == 'POST':
        estado_anterior = salida.estado_reparacion
        subestado_revision_anterior = salida.subestado_revision
        tecnico_anterior = salida.tecnico_reparo_id
        valor_anterior = salida.valor_final_cobrado
        form = SalidaEquipoForm(request.POST, instance=salida, estados_domicilio=True, pedir_asesora_factura=True, pedir_repuestos=True, pedir_reporte=True)
        if form.is_valid():
            salida = form.save()
            _sincronizar_notificacion_asesora(form, salida, request.user)
            _sincronizar_aviso_factura(request, form, salida)
            if (
                salida.estado_reparacion != estado_anterior
                or salida.subestado_revision != subestado_revision_anterior
            ):
                avisos_revision.avisar_subcategoria(salida, request.user)
            if (
                salida.estado_reparacion != estado_anterior
                or salida.tecnico_reparo_id != tecnico_anterior
                or salida.valor_final_cobrado != valor_anterior
                or form.changed_data
            ):
                registrar_bitacora(
                    request.user,
                    'salida_editada',
                    f'Finalización actualizada en #{salida.ingreso.codigo_equipo}: {salida.get_estado_reparacion_display()}.',
                    ingreso=salida.ingreso,
                    salida=salida,
                )
            messages.success(request, 'Finalización actualizada correctamente.')
            request.session['confirmar_ubicacion_salida_id'] = salida.pk
            return redirect('econotec:salida_listo_aviso', pk=salida.pk)
    else:
        form = SalidaEquipoForm(instance=salida, estados_domicilio=True, pedir_asesora_factura=True, pedir_repuestos=True, pedir_reporte=True)
    return render(request, 'salidas/form.html', {
        'form': form,
        'ingreso': salida.ingreso,
        'salida': salida,
        'modo': 'editar',
        'titulo': f'Editar Finalización — Equipo {salida.ingreso.codigo_equipo}',
        # Si la salida ya está marcada como positiva (retirado/garantía/parcial)
        # y el cliente tiene WhatsApp, generamos el link para reenviar el aviso
        # junto con el PDF de la hoja de salida.
        'wa_link': whatsapp_link_equipo_listo(salida),
    })


@login_required
def notificaciones_asesora(request):
    admin_mode = es_admin(request.user)
    if not (admin_mode or es_asesor(request.user)):
        messages.warning(request, 'No tienes acceso a las notificaciones de asesoras.')
        return redirect('econotec:bienvenida')

    qs = (
        NotificacionAsesora.objects
        .select_related('ingreso', 'ingreso__cliente', 'salida', 'asesora', 'creado_por')
    )
    asesora_filtro_id = None
    asesoras_filtro = []

    if admin_mode:
        from django.contrib.auth import get_user_model

        ids_asesoras = (
            NotificacionAsesora.objects
            .exclude(asesora_id__isnull=True)
            .values_list('asesora_id', flat=True)
            .distinct()
        )
        asesoras_filtro = (
            get_user_model().objects
            .filter(pk__in=ids_asesoras)
            .order_by('first_name', 'last_name', 'username')
        )

        asesora_param = (request.GET.get('asesora') or '').strip()
        if asesora_param and asesora_param != 'todas':
            try:
                asesora_filtro_id = int(asesora_param)
            except (TypeError, ValueError):
                asesora_filtro_id = None
            if asesora_filtro_id:
                qs = qs.filter(asesora_id=asesora_filtro_id)
    else:
        qs = qs.filter(asesora=request.user)

    total_bandeja = qs.count()
    total_pendientes = qs.filter(leida=False).count()
    total_vistas = qs.filter(leida=True).count()

    estado = (request.GET.get('estado') or 'pendientes').strip()
    if estado == 'vistas':
        qs = qs.filter(leida=True)
    elif estado != 'todas':
        estado = 'pendientes'
        qs = qs.filter(leida=False)

    return render(request, 'notificaciones/asesoras.html', {
        'notificaciones': qs,
        'estado_filtro': estado,
        'total_notificaciones': total_resultados(qs),
        'total_bandeja': total_bandeja,
        'total_pendientes': total_pendientes,
        'total_vistas': total_vistas,
        'admin_notificaciones': admin_mode,
        'asesoras_filtro': asesoras_filtro,
        'asesora_filtro_id': asesora_filtro_id,
    })


@login_required
@require_POST
def notificacion_asesora_marcar_vista(request, pk):
    admin_mode = es_admin(request.user)
    if not (admin_mode or es_asesor(request.user)):
        messages.warning(request, 'No tienes acceso a las notificaciones de asesoras.')
        return redirect('econotec:bienvenida')

    qs = NotificacionAsesora.objects.all() if admin_mode else NotificacionAsesora.objects.filter(asesora=request.user)
    notificacion = get_object_or_404(qs, pk=pk)
    notificacion.leida = True
    notificacion.leida_en = timezone.now()
    notificacion.save(update_fields=['leida', 'leida_en', 'actualizado'])
    if admin_mode:
        messages.success(request, 'Notificación marcada como gestionada.')
    else:
        messages.success(request, 'Notificación marcada como vista.')

    next_url = request.POST.get('next') or ''
    if next_url and url_has_allowed_host_and_scheme(
        next_url,
        allowed_hosts={request.get_host()},
        require_https=request.is_secure(),
    ):
        return redirect(next_url)
    return redirect('econotec:notificaciones_asesora')


@login_required
@require_POST
def salida_notificar_tecnico(request, pk):
    """La asesora pide al técnico revisar un equipo con saldo pendiente.

    Le deja un aviso en su cuenta (campanita) y le envía un correo.
    """
    if not puede_confirmar_salida_fisica(request.user):
        return JsonResponse({'ok': False, 'mensaje': 'No tienes permiso para esta acción.'}, status=403)

    salida = get_object_or_404(
        SalidaEquipo.objects.select_related(
            'ingreso', 'ingreso__cliente', 'tecnico_reparo', 'ingreso__tecnico_encargado',
        ),
        pk=pk,
    )
    ingreso = salida.ingreso
    tecnico = salida.tecnico_reparo or ingreso.tecnico_encargado
    if tecnico is None or not tecnico.is_active:
        return JsonResponse({
            'ok': False,
            'mensaje': f'El equipo {ingreso.codigo_equipo} no tiene un técnico responsable activo a quien notificar.',
        })

    nombre_tecnico = tecnico.get_full_name() or tecnico.username
    reciente = NotificacionTecnico.objects.filter(
        salida=salida, tecnico=tecnico, leida=False,
        creado__gte=timezone.now() - timedelta(minutes=10),
    ).exists()
    if reciente:
        return JsonResponse({
            'ok': True,
            'mensaje': f'{nombre_tecnico} ya fue notificado hace un momento sobre el equipo {ingreso.codigo_equipo}.',
        })

    saldo = ingreso.diferencia
    quien = request.user.get_full_name() or request.user.username
    notificacion = NotificacionTecnico.objects.create(
        salida=salida,
        ingreso=ingreso,
        tecnico=tecnico,
        creado_por=request.user,
        saldo_pendiente=saldo if saldo > 0 else D('0.00'),
        mensaje=(
            f'Por favor revisar el equipo {ingreso.codigo_equipo} '
            f'({ingreso.tipo_equipo_display} — {ingreso.marca}) del cliente {ingreso.cliente.nombres}. '
            f'Consta con un saldo pendiente de ${saldo:.2f} y no puede salir de la oficina. '
            f'Confirma con {quien} si el cliente ya pagó.'
        ),
    )
    correo_enviado = enviar_correo_notificacion_tecnico_seguro(
        notificacion.pk,
        request.build_absolute_uri(reverse('econotec:ingreso_detalle', kwargs={'pk': ingreso.pk})),
    )
    if correo_enviado:
        detalle = f'Se le dejó el aviso en su cuenta y se envió un correo a {tecnico.email}.'
    elif (tecnico.email or '').strip():
        detalle = 'Se le dejó el aviso en su cuenta, pero no se pudo enviar el correo.'
    else:
        detalle = 'Se le dejó el aviso en su cuenta. No tiene correo registrado, así que no se envió correo.'
    return JsonResponse({
        'ok': True,
        'correo_enviado': correo_enviado,
        'mensaje': f'{nombre_tecnico} fue notificado sobre el equipo {ingreso.codigo_equipo}. {detalle}',
    })


@login_required
def notificaciones_tecnico(request):
    """Bandeja del técnico: avisos de las asesoras. El admin ve la de todos."""
    admin_mode = es_admin(request.user)
    if not (admin_mode or es_tecnico(request.user)):
        messages.warning(request, 'No tienes acceso a las notificaciones de técnicos.')
        return redirect('econotec:bienvenida')

    qs = NotificacionTecnico.objects.select_related(
        'ingreso', 'ingreso__cliente', 'salida', 'tecnico', 'creado_por',
    )
    if not admin_mode:
        qs = qs.filter(tecnico=request.user)

    total_pendientes = qs.filter(leida=False).count()
    total_vistas = qs.filter(leida=True).count()
    estado = (request.GET.get('estado') or 'pendientes').strip()
    if estado == 'vistas':
        qs = qs.filter(leida=True)
    elif estado != 'todas':
        estado = 'pendientes'
        qs = qs.filter(leida=False)

    return render(request, 'notificaciones/tecnico.html', {
        'notificaciones': qs[:200],
        'estado_filtro': estado,
        'total_pendientes': total_pendientes,
        'total_vistas': total_vistas,
        'admin_notificaciones': admin_mode,
    })


@login_required
@require_POST
def notificacion_tecnico_marcar_vista(request, pk):
    admin_mode = es_admin(request.user)
    if not (admin_mode or es_tecnico(request.user)):
        messages.warning(request, 'No tienes acceso a las notificaciones de técnicos.')
        return redirect('econotec:bienvenida')

    qs = NotificacionTecnico.objects.all() if admin_mode else NotificacionTecnico.objects.filter(tecnico=request.user)
    notificacion = get_object_or_404(qs, pk=pk)
    if not notificacion.leida:
        notificacion.leida = True
        notificacion.leida_en = timezone.now()
        notificacion.save(update_fields=['leida', 'leida_en'])
    messages.success(request, 'Notificación marcada como vista.')
    return redirect('econotec:notificaciones_tecnico')


@login_required
@require_POST
def notificacion_asesora_limpiar_bandeja(request):
    if not es_asesor(request.user):
        messages.warning(request, 'No tienes acceso a las notificaciones de asesoras.')
        return redirect('econotec:bienvenida')

    total, _ = NotificacionAsesora.objects.filter(asesora=request.user).delete()
    if total:
        messages.success(request, f'Bandeja limpiada. Se eliminaron {total} notificación(es).')
    else:
        messages.info(request, 'La bandeja ya estaba vacía.')
    return redirect('econotec:notificaciones_asesora')


@admin_requerido
@require_POST
def salida_eliminar(request, pk):
    salida = get_object_or_404(SalidaEquipo, pk=pk)
    ingreso = salida.ingreso
    salida.delete()
    # Volver el equipo al estado anterior
    ingreso.estado = 'en_reparacion'
    ingreso.save(update_fields=['estado'])
    messages.success(
        request,
        f'Finalización del equipo {ingreso.codigo_equipo} eliminada. '
        'El equipo vuelve a estado "Pendiente de retiro".'
    )
    return redirect('econotec:salida_lista')


# ═════════════════════════════════════════════════════════════════
# Clientes
# ═════════════════════════════════════════════════════════════════

@tecnico_requerido
def cliente_lista(request):
    q = (request.GET.get('q') or '').strip()
    sede_filtro = (request.GET.get('sede') or '').strip().lower()

    qs = Cliente.objects.prefetch_related('ingresos').annotate(
        equipos_total=Count('ingresos'),
    ).order_by('nombres')

    if sede_filtro in ('guayaquil', 'quito'):
        qs = qs.filter(ingresos__sede=sede_filtro).distinct()

    qs = filtrar_objetos_normalizado(qs, q, texto_cliente_busqueda)
    total = total_resultados(qs)
    page_obj, querystring = paginar_resultados(request, qs)
    return render(request, 'clientes/lista.html', {
        'clientes': page_obj.object_list,
        'page_obj': page_obj,
        'querystring': querystring,
        'q': q,
        'sede_filtro': sede_filtro,
        'total': total,
    })


@tecnico_requerido
def cliente_top_recurrentes(request):
    """Ranking de clientes recurrentes separados por sede (Top 10 cada una)."""
    clientes_guayaquil = (
        Cliente.objects
        .annotate(total_ingresos=Count(
            'ingresos',
            filter=Q(ingresos__sede='guayaquil'),
            distinct=True,
        ))
        .filter(total_ingresos__gt=0)
        .order_by('-total_ingresos', 'nombres')[:10]
    )
    clientes_quito = (
        Cliente.objects
        .annotate(total_ingresos=Count(
            'ingresos',
            filter=Q(ingresos__sede='quito'),
            distinct=True,
        ))
        .filter(total_ingresos__gt=0)
        .order_by('-total_ingresos', 'nombres')[:10]
    )

    return render(request, 'clientes/top.html', {
        'clientes_guayaquil': clientes_guayaquil,
        'clientes_quito': clientes_quito,
    })


@tecnico_requerido
def cliente_detalle(request, pk):
    cliente = get_object_or_404(Cliente, pk=pk)
    ingresos = (cliente.ingresos
                .select_related('cliente')
                .prefetch_related('abonos', 'salida')
                .order_by('-fecha_ingreso'))

    total_pagado = sum((ing.total_abonado for ing in ingresos), 0)
    total_acordado = sum((ing.valor_acordado or 0 for ing in ingresos), 0)

    return render(request, 'clientes/detalle.html', {
        'cliente': cliente,
        'ingresos': ingresos,
        'total_equipos': ingresos.count(),
        'total_pagado': total_pagado,
        'total_acordado': total_acordado,
    })


@tecnico_requerido
def cliente_export(request):
    """Exportar clientes a Excel."""
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill

    wb = Workbook()
    ws = wb.active
    ws.title = 'Clientes Econotec'

    headers = ['Cédula/RUC', 'Nombres', 'WhatsApp', 'Correo', 'Sector', 'Equipos', 'Registrado']
    for col, h in enumerate(headers, start=1):
        c = ws.cell(row=1, column=col, value=h)
        c.font = Font(bold=True, color='FFFFFF')
        c.fill = PatternFill('solid', fgColor='F97618')
        c.alignment = Alignment(horizontal='center')

    clientes = Cliente.objects.annotate(
        equipos_total=Count('ingresos'),
    ).order_by('nombres')

    for row, cli in enumerate(clientes, start=2):
        ws.cell(row=row, column=1, value=cli.cedula)
        ws.cell(row=row, column=2, value=cli.nombres)
        ws.cell(row=row, column=3, value=cli.whatsapp)
        ws.cell(row=row, column=4, value=cli.correo)
        ws.cell(row=row, column=5, value=cli.sector_display)
        ws.cell(row=row, column=6, value=cli.equipos_total)
        ws.cell(row=row, column=7, value=cli.creado.strftime('%d/%m/%Y'))

    for col in range(1, 8):
        ws.column_dimensions[chr(64 + col)].width = 22

    buf = BytesIO()
    wb.save(buf)
    buf.seek(0)

    response = HttpResponse(
        buf.getvalue(),
        content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
    )
    response['Content-Disposition'] = 'attachment; filename="clientes_econotec.xlsx"'
    return response


# ═════════════════════════════════════════════════════════════════
# Ranking de Técnicos (totales por técnico)
# ═════════════════════════════════════════════════════════════════

from django.utils.formats import date_format

from .caja import dinero_de_salida
from .date_filters import _month_bounds, _parse_date
from .permisos import (
    puede_ver_valores_ranking as _puede_ver_valores_ranking,
    ranking_requerido as _ranking_requerido,
)


def _periodo_anterior_ranking(desde, hasta):
    """
    Período con el que se compara el ranking para ver quién está mejorando.

    Un mes calendario completo se compara con el mes anterior; cualquier otro
    rango, con los mismos días justo antes. Sin un rango completo no hay
    comparación y se devuelve None.
    """
    inicio = _parse_date(desde)
    fin = _parse_date(hasta)
    if not inicio or not fin or inicio > fin:
        return None
    if inicio.day == 1 and fin == _month_bounds(inicio)[1]:
        return _month_bounds(inicio - timedelta(days=1))
    fin_anterior = inicio - timedelta(days=1)
    return fin_anterior - (fin - inicio), fin_anterior


def _etiquetas_periodo_anterior(inicio, fin):
    """Nombre del período anterior: el mes ("septiembre 2026") o sus fechas."""
    if inicio.day == 1 and fin == _month_bounds(inicio)[1]:
        etiqueta = date_format(inicio, 'F Y')
        etiqueta_corta = date_format(inicio, 'F')
    else:
        etiqueta = f'{inicio:%d/%m/%Y} – {fin:%d/%m/%Y}'
        etiqueta_corta = 'período anterior'
    return {
        'desde': inicio,
        'hasta': fin,
        'etiqueta': etiqueta,
        'etiqueta_corta': etiqueta_corta,
    }


# Formas de elegir el período del ranking: (valor del filtro, texto).
_MODOS_PERIODO_RANKING = (
    ('mes', 'Mes'),
    ('meses', 'Varios meses'),
    ('anio', 'Año'),
    ('rango', 'Rango de fechas'),
)
_CANTIDADES_MESES_RANKING = (2, 3, 4)


def _sumar_meses(dia, meses):
    """Primer día del mes que queda `meses` meses después del mes de `dia`."""
    indice = dia.year * 12 + (dia.month - 1) + meses
    return date(indice // 12, indice % 12 + 1, 1)


def _entero_en_rango(valor, minimo, maximo, por_defecto):
    try:
        numero = int(valor)
    except (TypeError, ValueError):
        return por_defecto
    return min(max(numero, minimo), maximo)


def _periodo_ranking(parametros, hoy=None):
    """
    Período que se eligió en el filtro del ranking.

    - mes: un solo mes, sin compararlo con otro.
    - meses: de 2 a 4 meses seguidos; se muestra el total y cada mes.
    - anio: el total del año, del 1 de enero al 31 de diciembre.
    - rango: Desde/Hasta libres (también los enlaces con desde/hasta sin
      `periodo`); es el único que se compara con el período anterior.

    Sin parámetros se abre el mes en curso. Devuelve las fechas `desde` y
    `hasta` en formato ISO ('' = sin límite), los meses del período cuando
    son varios y los valores con los que se vuelve a dibujar el filtro.
    """
    hoy = hoy or timezone.localdate()
    modo = parametros.get('periodo')
    if modo not in dict(_MODOS_PERIODO_RANKING):
        modo = 'rango' if ('desde' in parametros or 'hasta' in parametros) else 'mes'

    hace_dos_meses = _sumar_meses(hoy, -2)
    periodo = {
        'modo': modo,
        'mes': _entero_en_rango(parametros.get('mes'), 1, 12, hoy.month),
        'mes_anio': _entero_en_rango(parametros.get('mes_anio'), 2000, 2100, hoy.year),
        # Por defecto, los últimos tres meses contando el actual.
        'inicio_mes': _entero_en_rango(parametros.get('inicio_mes'), 1, 12, hace_dos_meses.month),
        'inicio_anio': _entero_en_rango(parametros.get('inicio_anio'), 2000, 2100, hace_dos_meses.year),
        'cantidad_meses': _entero_en_rango(
            parametros.get('cantidad_meses'),
            _CANTIDADES_MESES_RANKING[0],
            _CANTIDADES_MESES_RANKING[-1],
            3,
        ),
        'anio': _entero_en_rango(parametros.get('anio'), 2000, 2100, hoy.year),
        'meses': [],
    }

    if modo == 'rango':
        inicio = _parse_date(parametros.get('desde'))
        fin = _parse_date(parametros.get('hasta'))
        if inicio and fin:
            etiqueta = f'{inicio:%d/%m/%Y} – {fin:%d/%m/%Y}'
        elif inicio:
            etiqueta = f'desde el {inicio:%d/%m/%Y}'
        elif fin:
            etiqueta = f'hasta el {fin:%d/%m/%Y}'
        else:
            etiqueta = 'todo el historial'
    elif modo == 'mes':
        inicio, fin = _month_bounds(date(periodo['mes_anio'], periodo['mes'], 1))
        etiqueta = date_format(inicio, 'F Y')
    elif modo == 'meses':
        primero = date(periodo['inicio_anio'], periodo['inicio_mes'], 1)
        periodo['meses'] = [
            _month_bounds(_sumar_meses(primero, numero))
            for numero in range(periodo['cantidad_meses'])
        ]
        inicio, fin = periodo['meses'][0][0], periodo['meses'][-1][1]
        etiqueta = f"{date_format(inicio, 'F Y')} – {date_format(fin, 'F Y')}"
    else:
        inicio, fin = date(periodo['anio'], 1, 1), date(periodo['anio'], 12, 31)
        etiqueta = f"año {periodo['anio']}"

    periodo.update({
        'desde': inicio.isoformat() if inicio else '',
        'hasta': fin.isoformat() if fin else '',
        'etiqueta': etiqueta,
    })
    return periodo


# Cómo cuenta cada resultado de salida en el ranking: (clave, etiqueta,
# efecto, estados de SalidaEquipo). El efecto sigue el signo de los puntos
# de gamificacion.PUNTOS_POR_ESTADO_SALIDA: reparado (+3) y cliente no quiso
# reparar (+1) suman; no se pudo reparar (−1) y las garantías (−4) restan
# (se cuentan al técnico que reparó el equipo original, aunque se haya escrito
# su código a mano; si el original no está en el sistema, al técnico de la
# salida de la garantía: SalidaEquipo.tecnico_puntos); lo que vale 0 no afecta.
_RESULTADOS_RANKING = (
    ('reparado', 'Finalizado y reparado', 'suma', ('pendiente_retiro', 'retirado')),
    ('cliente_no_acepta', 'Cliente no quiso reparar', 'suma', ('cliente_no_acepta',)),
    ('garantia', 'Garantía finalizada', 'resta', ('garantia',)),
    (
        'garantia_fallos_adicionales',
        'Garantía + fallos adicionales',
        'resta',
        ('garantia_fallos_adicionales',),
    ),
    ('no_reparable', 'No se pudo reparar', 'resta', ('no_reparable',)),
    (
        'revision_no_reparable',
        'Revisión — No se pudo reparar',
        'resta',
        ('revision:no_reparable',),
    ),
    (
        'revision_cliente_no_acepta',
        'Revisión — Cliente no quiso reparar',
        'suma',
        ('revision:cliente_no_acepta',),
    ),
    ('revision', 'Revisión — Equipo en prueba (test)', 'neutro', ('revision',)),
    # Falta de repuesto: no suma ni resta, pero se ve aparte en cada técnico.
    (
        'revision_sin_repuesto',
        'Revisión — No se pudo reparar por falta de repuesto',
        'neutro',
        ('revision:sin_repuesto',),
    ),
    ('cortesia', 'Cortesía', 'neutro', ('cortesia',)),
    ('chatarrerizacion', 'Chatarrización', 'neutro', ('chatarrerizacion',)),
)
_GRUPOS_RANKING = (
    ('suma', 'Suman'),
    ('resta', 'Restan'),
    ('neutro', 'No afectan'),
)
_RESULTADO_POR_ESTADO = {
    estado: clave
    for clave, _etiqueta, _efecto, estados in _RESULTADOS_RANKING
    for estado in estados
}
# «revision:<subcategoría>» vale lo mismo que esa subcategoría.
_PUNTOS_POR_RESULTADO = {
    clave: PUNTOS_POR_ESTADO_SALIDA.get(estados[0].split(':')[-1], 0)
    for clave, _etiqueta, _efecto, estados in _RESULTADOS_RANKING
}
_ETIQUETA_POR_RESULTADO = {
    clave: etiqueta
    for clave, etiqueta, _efecto, _estados in _RESULTADOS_RANKING
}


def _estado_ranking(salida):
    """Clave de _RESULTADO_POR_ESTADO: en Revisión con «No se pudo reparar»,
    «No se pudo reparar por falta de repuesto» o «Cliente no quiso reparar»
    se cuenta aparte (revision:<subcategoría>); Equipo de prueba y las
    revisiones sin subcategoría quedan en 'revision'."""
    clave_revision = f'revision:{salida.subestado_revision}'
    if salida.estado_reparacion == 'revision' and clave_revision in _RESULTADO_POR_ESTADO:
        return clave_revision
    return salida.estado_reparacion


def _registros_salidas_ranking(desde, hasta, mostrar_valores_monetarios):
    """
    Una entrada por cada salida del rango con lo que el ranking cuenta.

    Se lee cada salida una sola vez; el ranking por técnico, los meses y las
    tarjetas de arriba se suman a partir de esta misma lista, así que sus
    totales siempre coinciden.

    Acordado es lo que se le cobra al cliente por el servicio (incluye el
    valor adicional y el valor de revisión, sin domicilio ni bodegaje). El
    resto del dinero sale de las mismas propiedades que usa Pagos (ver
    `caja.dinero_de_salida`) y solo se calcula para el administrador.
    """
    salidas = SalidaEquipo.objects.select_related('ingreso', 'tecnico_reparo', 'tecnico_garantia_original')
    if desde:
        salidas = salidas.filter(fecha_salida__gte=desde)
    if hasta:
        salidas = salidas.filter(fecha_salida__lte=hasta)
    if mostrar_valores_monetarios:
        salidas = salidas.select_related('ingreso__cliente').prefetch_related('ingreso__abonos')

    registros = []
    for salida in salidas.order_by('pk'):
        registro = {
            # En una garantía cuenta para el técnico del equipo original.
            'tecnico_id': salida.tecnico_puntos_id,
            'nombre': salida.tecnico_puntos_nombre or '— Sin asignar —',
            'fecha_salida': salida.fecha_salida,
            # La ubicación física se determina por la fecha real de retiro.
            # El resultado de reparación puede tener otros valores válidos
            # (revisión, no reparable, cortesía, etc.) y no debe confundirse
            # con que el equipo continúe o no dentro de la oficina.
            'fuera_de_oficina': salida.fecha_retiro_real is not None,
            # Los equipos a domicilio van aparte en Ubicación (en casa del
            # cliente o llevados a la oficina), igual que en sus listas.
            'a_domicilio': salida.ingreso.a_domicilio == 'si',
            'resultado': _RESULTADO_POR_ESTADO.get(_estado_ranking(salida)),
            # Días desde que entró el equipo hasta que se finalizó.
            'dias_hasta_finalizar': max((salida.fecha_salida - salida.ingreso.fecha_ingreso).days, 0),
        }
        if mostrar_valores_monetarios:
            registro.update(dinero_de_salida(salida))
            registro['resultado_texto'] = _ETIQUETA_POR_RESULTADO.get(registro['resultado'], '—')
        registros.append(registro)
    return registros


def _resumir_salidas(registros, mostrar_valores_monetarios):
    """
    Totales de un grupo de salidas: ubicación, cada resultado por separado,
    lo que suma, resta o no afecta, la efectividad y el dinero.

    Efectividad = suman / (suman + restan). Puntos = cada resultado por sus
    puntos (las ventas de producto se agregan por técnico en el ranking).
    El dinero es el mismo de Pagos: Recaudado es lo que el cliente pagó sin
    contar el bodegaje y Por cobrar, su saldo pendiente. Siempre se cumple
    Acordado + Domicilio + A favor = Recaudado + Por cobrar. El bodegaje es un
    plus: se suma aparte y no cambia ninguno de esos valores.
    """
    # Ubicación: fuera de oficina + en oficina + a domicilio = equipos finalizados.
    resumen = {
        'num_equipos': len(registros),
        'a_domicilio': sum(1 for registro in registros if registro['a_domicilio']),
        'entregados': sum(
            1 for registro in registros
            if registro['fuera_de_oficina'] and not registro['a_domicilio']
        ),
        'resultados': {clave: 0 for clave, *_ in _RESULTADOS_RANKING},
    }
    resumen['pendientes'] = resumen['num_equipos'] - resumen['entregados'] - resumen['a_domicilio']
    # Tiempo promedio: días desde el ingreso hasta la finalización, de todas sus salidas.
    dias = [registro['dias_hasta_finalizar'] for registro in registros if 'dias_hasta_finalizar' in registro]
    resumen['dias_promedio'] = round(sum(dias) / len(dias), 1) if dias else None
    for registro in registros:
        if registro['resultado']:
            resumen['resultados'][registro['resultado']] += 1

    totales = {efecto: 0 for efecto, _titulo in _GRUPOS_RANKING}
    partes = {efecto: [] for efecto, _titulo in _GRUPOS_RANKING}
    for clave, etiqueta, efecto, _estados in _RESULTADOS_RANKING:
        cantidad = resumen['resultados'][clave]
        totales[efecto] += cantidad
        partes[efecto].append({
            'clave': clave,
            'etiqueta': etiqueta,
            'cantidad': cantidad,
            'puntos': _PUNTOS_POR_RESULTADO[clave],
        })
    resumen['reparados'] = resumen['resultados']['reparado']
    resumen['ventas_producto'] = 0
    resumen['reacondicionados'] = 0
    resumen['puntos'] = sum(
        cantidad * _PUNTOS_POR_RESULTADO[clave]
        for clave, cantidad in resumen['resultados'].items()
    )
    resumen['puntos_detalle'] = [
        {
            'etiqueta': etiqueta,
            'cantidad': resumen['resultados'][clave],
            'unitario': _PUNTOS_POR_RESULTADO[clave],
            'subtotal': resumen['resultados'][clave] * _PUNTOS_POR_RESULTADO[clave],
        }
        for clave, etiqueta, _efecto, _estados in _RESULTADOS_RANKING
        if _PUNTOS_POR_RESULTADO[clave] and resumen['resultados'][clave]
    ]
    resumen['salidas_positivas'] = totales['suma']
    resumen['salidas_negativas'] = totales['resta']
    resumen['salidas_neutras'] = totales['neutro']
    resumen['grupos'] = [
        {
            'efecto': efecto,
            'titulo': titulo,
            'total': totales[efecto],
            'porcentaje': round(
                totales[efecto] / resumen['num_equipos'] * 100,
                1,
            ) if resumen['num_equipos'] else 0,
            'partes': partes[efecto],
        }
        for efecto, titulo in _GRUPOS_RANKING
    ]

    base_efectividad = totales['suma'] + totales['resta']
    resumen['efectividad'] = round(
        totales['suma'] / base_efectividad * 100,
        1,
    ) if base_efectividad else None

    if mostrar_valores_monetarios:
        def suma(clave):
            return sum((registro[clave] for registro in registros), D('0.00'))

        acordado = suma('acordado')
        domicilio = suma('domicilio')
        recaudado = suma('cobrado')
        a_cobrar = acordado + domicilio
        resumen.update({
            'total_acordado': acordado,
            'total_domicilio': domicilio,
            'total_a_cobrar': a_cobrar,
            'total_recaudado': recaudado,
            'total_por_cobrar': suma('por_cobrar'),
            'total_a_favor': suma('a_favor'),
            'total_diagnostico_inmediato': suma('diagnostico'),
            'total_bodegaje_cobrado': suma('bodegaje_cobrado'),
            'total_bodegaje_pendiente': suma('bodegaje_pendiente'),
            'total_bodegaje_perdonado': suma('bodegaje_perdonado'),
            # Lo pagado de más en un equipo no cubre lo que deben otros.
            'porcentaje_recaudado': max(
                round(float((a_cobrar - suma('por_cobrar')) / a_cobrar * 100), 1),
                0.0,
            ) if a_cobrar > 0 else None,
            # Lo que se cobra por equipos que no se repararon (no se pudo o
            # el cliente no quiso): diagnóstico, revisión o valor adicional.
            'acordado_no_reparados': sum(
                (
                    registro['acordado'] for registro in registros
                    if registro['resultado'] in ('no_reparable', 'cliente_no_acepta')
                ),
                D('0.00'),
            ),
        })
    return resumen


def _asignar_puestos(filas):
    """
    Puesto de cada técnico en la competencia; `filas` ya viene de mayor a menor.

    Quien empata en puntos y en efectividad comparte el puesto y el
    siguiente salta (1, 1, 3). Las salidas sin técnico que reparó no
    compiten: no tienen puesto. La barra compara los puntos de cada
    técnico con los del primero.
    """
    competidores = [fila for fila in filas if not fila['sin_asignar']]
    puntos_primero = competidores[0]['puntos'] if competidores else 0
    for indice, fila in enumerate(competidores):
        anterior = competidores[indice - 1] if indice else None
        empata = anterior is not None and (
            (fila['puntos'], fila['efectividad'])
            == (anterior['puntos'], anterior['efectividad'])
        )
        fila['puesto'] = anterior['puesto'] if empata else indice + 1
        fila['empate'] = empata
        if empata:
            anterior['empate'] = True
        fila['detras_del_primero'] = puntos_primero - fila['puntos']
        fila['barra_primero'] = round(
            max(fila['puntos'], 0) / puntos_primero * 100,
            1,
        ) if puntos_primero > 0 else 0
    for fila in filas:
        if fila['sin_asignar']:
            fila.update({'puesto': None, 'empate': False})


def _ventas_producto_ranking(desde, hasta):
    """Ventas de producto del rango por técnico: {tecnico_id: (cantidad, nombre)}.
    Cada venta vale gamificacion.PUNTOS_VENTA_PRODUCTO, igual que en el perfil."""
    ventas = IngresoEquipo.objects.filter(sede='ventas', tecnico_encargado__isnull=False)
    ventas = aplicar_rango_fecha(ventas, 'fecha_ingreso', desde, hasta)
    resultado = {}
    for venta in ventas.select_related('tecnico_encargado').only(
        'tecnico_encargado__first_name',
        'tecnico_encargado__last_name',
        'tecnico_encargado__username',
    ):
        cantidad, _nombre = resultado.get(venta.tecnico_encargado_id, (0, ''))
        resultado[venta.tecnico_encargado_id] = (cantidad + 1, venta.tecnico_encargado_nombre)
    return resultado


def _reacondicionados_ranking(desde, hasta):
    """Equipos reacondicionados del rango por técnico: {tecnico_id: (cantidad, nombre)}.
    Solo los del botón «Reacondicionar» (técnico elegido en su ventana). Cada
    uno vale gamificacion.PUNTOS_EQUIPO_REACONDICIONADO, igual que en el perfil."""
    equipos = IngresoEquipo.objects.filter(
        tecnico_reacondicionado__isnull=False,
        fecha_reacondicionado__isnull=False,
    )
    equipos = aplicar_rango_fecha(equipos, 'fecha_reacondicionado__date', desde, hasta)
    resultado = {}
    for equipo in equipos.select_related('tecnico_reacondicionado').only(
        'tecnico_reacondicionado__first_name',
        'tecnico_reacondicionado__last_name',
        'tecnico_reacondicionado__username',
    ):
        tecnico = equipo.tecnico_reacondicionado
        cantidad, _nombre = resultado.get(tecnico.pk, (0, ''))
        nombre = f'{tecnico.first_name} {tecnico.last_name}'.strip() or tecnico.username
        resultado[tecnico.pk] = (cantidad + 1, nombre)
    return resultado


def _ajustes_puntaje_ranking(desde, hasta):
    """Puntos sumados o restados a mano por el administrador («Puntajes»), por
    técnico y según su fecha: {tecnico_id: (lista de ajustes, nombre)}. Cada
    ajuste se muestra aparte en el Ranking, con su fecha y su motivo."""
    ajustes = aplicar_rango_fecha(AjustePuntaje.objects.all(), 'fecha', desde, hasta)
    resultado = {}
    for ajuste in ajustes.select_related('tecnico').order_by('fecha', 'creado'):
        tecnico = ajuste.tecnico
        nombre = f'{tecnico.first_name} {tecnico.last_name}'.strip() or tecnico.username
        resultado.setdefault(tecnico.pk, ([], nombre))[0].append(ajuste)
    return resultado


def _reparados_extra(equipos_reacondicionados, ajustes_tecnico):
    """Equipos reparados que no vienen de una salida: cada reacondicionado
    (botón «Reacondicionar») y cada ajuste de Puntajes marcado «Cuenta como
    equipo reparado»."""
    return equipos_reacondicionados + sum(1 for ajuste in ajustes_tecnico if ajuste.cuenta_como_reparado)


def _total_reparados_extra(reacondicionados, ajustes):
    """Reparados extra de todo el taller en el rango (ver _reparados_extra)."""
    return (
        sum(cantidad for cantidad, _nombre in reacondicionados.values())
        + sum(_reparados_extra(0, lista) for lista, _nombre in ajustes.values())
    )


def _aplicar_reparados_extra(resumen, cantidad):
    """Cuenta `cantidad` equipos como «Finalizado y reparado» en un resumen ya
    hecho: suben Reparados, Suman, equipos finalizados y la efectividad. No
    toca los puntos (cada uno ya suma los suyos aparte), ni Ubicación ni Dinero.
    """
    if not cantidad:
        return resumen
    resumen['reparados_extra'] = resumen.get('reparados_extra', 0) + cantidad
    resumen['num_equipos'] += cantidad
    resumen['resultados']['reparado'] += cantidad
    resumen['reparados'] += cantidad
    resumen['salidas_positivas'] += cantidad
    for grupo in resumen['grupos']:
        if grupo['efecto'] == 'suma':
            grupo['total'] += cantidad
            for parte in grupo['partes']:
                if parte['clave'] == 'reparado':
                    parte['cantidad'] += cantidad
    for grupo in resumen['grupos']:
        grupo['porcentaje'] = round(
            grupo['total'] / resumen['num_equipos'] * 100, 1,
        ) if resumen['num_equipos'] else 0
    base_efectividad = resumen['salidas_positivas'] + resumen['salidas_negativas']
    resumen['efectividad'] = round(
        resumen['salidas_positivas'] / base_efectividad * 100, 1,
    ) if base_efectividad else None
    return resumen


def _ranking_salidas_por_tecnico(
    registros, mostrar_valores_monetarios, ventas_producto=None, reacondicionados=None,
    ajustes=None,
):
    """
    Salidas agrupadas por el técnico que reparó, ordenadas de quien más
    puntos tiene a quien menos (la efectividad desempata). Con
    `ventas_producto` se suman los puntos de sus ventas, con
    `reacondicionados` los de sus equipos reacondicionados y con `ajustes`
    los que el administrador sumó o restó a mano. Las salidas sin técnico que
    reparó van al final porque no compiten.
    """
    ventas_producto = ventas_producto or {}
    reacondicionados = reacondicionados or {}
    ajustes = ajustes or {}
    por_tecnico = {}
    for registro in registros:
        por_tecnico.setdefault(registro['tecnico_id'], []).append(registro)
    for tid in ventas_producto:
        por_tecnico.setdefault(tid, [])
    for tid in reacondicionados:
        por_tecnico.setdefault(tid, [])
    for tid in ajustes:
        por_tecnico.setdefault(tid, [])

    filas = []
    for tid, registros_tecnico in por_tecnico.items():
        fila = _resumir_salidas(registros_tecnico, mostrar_valores_monetarios)
        ventas, nombre_ventas = ventas_producto.get(tid, (0, ''))
        if ventas:
            fila['ventas_producto'] = ventas
            fila['puntos'] += ventas * PUNTOS_VENTA_PRODUCTO
            fila['puntos_detalle'].append({
                'etiqueta': 'Venta de producto',
                'cantidad': ventas,
                'unitario': PUNTOS_VENTA_PRODUCTO,
                'subtotal': ventas * PUNTOS_VENTA_PRODUCTO,
            })
        equipos_rea, nombre_rea = reacondicionados.get(tid, (0, ''))
        if equipos_rea:
            fila['reacondicionados'] = equipos_rea
            fila['puntos'] += equipos_rea * PUNTOS_EQUIPO_REACONDICIONADO
            fila['puntos_detalle'].append({
                'etiqueta': 'Equipo reacondicionado (cuenta como reparado)',
                'cantidad': equipos_rea,
                'unitario': PUNTOS_EQUIPO_REACONDICIONADO,
                'subtotal': equipos_rea * PUNTOS_EQUIPO_REACONDICIONADO,
            })
        ajustes_tecnico, nombre_ajuste = ajustes.get(tid, ([], ''))
        if ajustes_tecnico:
            puntos_ajuste = sum(ajuste.puntos_con_signo for ajuste in ajustes_tecnico)
            fila['ajuste_manual'] = puntos_ajuste
            fila['puntos'] += puntos_ajuste
            # Una línea por ajuste, con su fecha y su motivo, para saber el porqué.
            fila['puntos_detalle'].extend(
                {
                    'etiqueta': 'Ajuste del administrador',
                    'cantidad': 1,
                    # Cada ajuste vale distinto: no hay valor por unidad.
                    'unitario': None,
                    'subtotal': ajuste.puntos_con_signo,
                    'fecha': ajuste.fecha,
                    'motivo': ajuste.motivo,
                    'cuenta_como_reparado': ajuste.cuenta_como_reparado,
                }
                for ajuste in ajustes_tecnico
            )
        _aplicar_reparados_extra(fila, _reparados_extra(equipos_rea, ajustes_tecnico))
        fila.update({
            'tecnico_id': tid,
            'nombre': (
                registros_tecnico[0]['nombre'] if registros_tecnico
                else nombre_ventas or nombre_rea or nombre_ajuste
            ),
            'sin_asignar': tid is None,
        })
        if mostrar_valores_monetarios:
            fila['equipos'] = sorted(
                registros_tecnico,
                key=lambda registro: (registro['fecha_salida'], registro['ingreso_id']),
                reverse=True,
            )
        filas.append(fila)

    def orden(fila):
        efectividad = fila['efectividad'] if fila['efectividad'] is not None else -1
        return (
            fila['sin_asignar'],
            -fila['puntos'],
            -efectividad,
            fila['nombre'].lower(),
        )

    filas = sorted(filas, key=orden)
    _asignar_puestos(filas)
    return filas


def _comprobaciones_totales(resumen, filas, meses_resumen, mostrar_valores_monetarios):
    """
    Cuentas que muestran en la Guía de los totales que todo cuadra: cada
    tarjeta de arriba es la suma de los técnicos, sus partes suman el total de
    equipos finalizados y, con varios meses, los meses suman el período.
    """
    from django.utils.formats import number_format

    from .templatetags.econotec_extras import dinero_signo

    comprobaciones = []

    def comprobar(titulo, partes, total, formato=str):
        cuenta = ' + '.join(f'{etiqueta}: {formato(valor)}' for etiqueta, valor in partes)
        comprobaciones.append({
            'titulo': titulo,
            'cuenta': f'{cuenta or formato(0)} = {formato(total)}',
            'cuadra': sum(valor for _etiqueta, valor in partes) == total,
        })

    def por_tecnico(clave):
        return [(fila['nombre'], fila[clave]) for fila in filas]

    def por_mes(clave):
        return [(mes['etiqueta'], mes['resumen'][clave]) for mes in meses_resumen]

    total = resumen['num_equipos']
    comprobar('Equipos finalizados = suma de los técnicos', por_tecnico('num_equipos'), total)
    comprobar(
        'Equipos finalizados positivos = suma de los técnicos',
        por_tecnico('salidas_positivas'),
        resumen['salidas_positivas'],
    )
    comprobar(
        'Suman + Restan + No afectan = equipos finalizados',
        [
            ('Suman', resumen['salidas_positivas']),
            ('Restan', resumen['salidas_negativas']),
            ('No afectan', resumen['salidas_neutras']),
        ],
        total,
    )
    partes_ubicacion = [
        ('Fuera de oficina', resumen['entregados']),
        ('En oficina', resumen['pendientes']),
        ('A domicilio', resumen.get('a_domicilio', 0)),
    ]
    if resumen.get('reparados_extra'):
        # Reacondicionados y ajustes marcados como equipo reparado: no tienen
        # salida de la oficina, por eso van aparte.
        partes_ubicacion.append(('Reacondicionados / manuales', resumen['reparados_extra']))
    comprobar(
        'Fuera de oficina + En oficina + A domicilio = equipos finalizados',
        partes_ubicacion,
        total,
    )

    suman, restan = resumen['salidas_positivas'], resumen['salidas_negativas']
    efectividad = round(suman / (suman + restan) * 100, 1) if suman + restan else None
    comprobaciones.append({
        'titulo': 'Efectividad total = Suman ÷ (Suman + Restan)',
        'cuenta': (
            f'{suman} ÷ ({suman} + {restan}) = {number_format(efectividad, 1)} %'
            if efectividad is not None else 'Sin equipos que sumen o resten'
        ),
        'cuadra': efectividad == resumen['efectividad'],
    })

    if mostrar_valores_monetarios:
        for titulo, clave in (
            ('Total acordado', 'total_acordado'),
            ('Domicilio', 'total_domicilio'),
            ('Total recaudado', 'total_recaudado'),
            ('Por cobrar', 'total_por_cobrar'),
            ('Saldo a favor', 'total_a_favor'),
            ('Diagnóstico (No reparados)', 'acordado_no_reparados'),
            ('Bodegaje cobrado', 'total_bodegaje_cobrado'),
            ('Bodegaje sin cobrar', 'total_bodegaje_pendiente'),
            ('Bodegaje perdonado', 'total_bodegaje_perdonado'),
        ):
            comprobar(f'{titulo} = suma de los técnicos', por_tecnico(clave), resumen[clave], dinero_signo)
        comprobar(
            'Total recaudado + Por cobrar = Acordado + Domicilio + A favor',
            [('Recaudado', resumen['total_recaudado']), ('Por cobrar', resumen['total_por_cobrar'])],
            resumen['total_acordado'] + resumen['total_domicilio'] + resumen['total_a_favor'],
            dinero_signo,
        )

    if meses_resumen:
        comprobar('Equipos finalizados = suma de los meses', por_mes('num_equipos'), total)
        comprobar(
            'Equipos finalizados positivos = suma de los meses',
            por_mes('salidas_positivas'),
            resumen['salidas_positivas'],
        )
        if mostrar_valores_monetarios:
            for titulo, clave in (
                ('Total acordado', 'total_acordado'),
                ('Total recaudado', 'total_recaudado'),
                ('Por cobrar', 'total_por_cobrar'),
                ('Bodegaje cobrado', 'total_bodegaje_cobrado'),
            ):
                comprobar(f'{titulo} = suma de los meses', por_mes(clave), resumen[clave], dinero_signo)
    return comprobaciones


def _agregar_nivel_ranking(filas):
    """Nivel de cada técnico: el mismo de Mi perfil (puntos acumulados)."""
    usuarios_ranking = {
        usuario.pk: usuario
        for usuario in get_user_model().objects.filter(
            pk__in=[fila['tecnico_id'] for fila in filas if fila['tecnico_id']],
        )
    }
    for fila in filas:
        usuario = usuarios_ranking.get(fila['tecnico_id'])
        fila['perfil'] = None
        if usuario is not None:
            perfil = puntaje_tecnico(usuario)
            perfil['porcentaje'] = round(
                100 * (perfil['total'] - perfil['desde']) / (perfil['proximo'] - perfil['desde'])
            ) if perfil['proximo'] else 100
            perfil['faltan'] = perfil['proximo'] - perfil['total'] if perfil['proximo'] else 0
            perfil['siguiente'] = nivel_por_puntos(perfil['proximo'])['nivel'] if perfil['proximo'] else ''
            fila['perfil'] = perfil


def ranking_con_dinero(desde, hasta):
    """El Ranking de Técnicos con todo su dinero, para el Registro Administrativo."""
    registros = _registros_salidas_ranking(desde, hasta, True)
    reacondicionados = _reacondicionados_ranking(desde, hasta)
    ajustes = _ajustes_puntaje_ranking(desde, hasta)
    filas = _ranking_salidas_por_tecnico(
        registros, True,
        _ventas_producto_ranking(desde, hasta),
        reacondicionados,
        ajustes,
    )
    _agregar_nivel_ranking(filas)
    resumen = _aplicar_reparados_extra(
        _resumir_salidas(registros, True), _total_reparados_extra(reacondicionados, ajustes),
    )
    return registros, filas, resumen


def resumir_salidas_con_dinero(registros):
    return _resumir_salidas(registros, True)


@_ranking_requerido
def salida_totales(request):
    """
    Ranking de técnicos por salidas: cuenta al técnico que reparó el equipo,
    registrado en `SalidaEquipo.tecnico_reparo`.

    El período se elige por mes, varios meses, año o rango de fechas (ver
    `_periodo_ranking`). Sin filtro se abre el mes en curso, que es el
    período del abono mensual; "Limpiar" envía los campos vacíos para ver
    todo el historial. Toda la página usa el mismo período.
    """
    from decimal import Decimal as D
    from django.db.models import Min
    from django.utils.dates import MONTHS

    periodo_filtro = _periodo_ranking(request.GET)
    desde, hasta = periodo_filtro['desde'], periodo_filtro['hasta']
    mostrar_valores_monetarios = _puede_ver_valores_ranking(request.user)

    # Base de ingresos de equipos. Las ventas de productos no pertenecen al
    # ranking de técnicos responsables de un ingreso de reparación.
    qs_ing = IngresoEquipo.objects.filter(
        sede__in=SEDES_EQUIPOS,
    ).select_related('tecnico_encargado')
    if desde:
        qs_ing = qs_ing.filter(fecha_ingreso__gte=desde)
    if hasta:
        qs_ing = qs_ing.filter(fecha_ingreso__lte=hasta)

    total_ingresos_ranking = qs_ing.count()
    ranking_ingresos_qs = (
        qs_ing
        .order_by()
        .values(
            'tecnico_encargado_id',
            'tecnico_encargado__first_name',
            'tecnico_encargado__last_name',
            'tecnico_encargado__username',
        )
        .annotate(
            num_ingresos=Count('id'),
            sin_salida=Count('id', filter=Q(salida__isnull=True)),
            con_salida=Count('id', filter=Q(salida__isnull=False)),
        )
    )
    if mostrar_valores_monetarios:
        ranking_ingresos_qs = ranking_ingresos_qs.annotate(
            total_acordado=Sum('valor_acordado'),
            total_anticipo=Sum('abono_anticipo'),
        ).order_by('-num_ingresos', '-total_acordado')
    else:
        ranking_ingresos_qs = ranking_ingresos_qs.order_by(
            '-num_ingresos',
            'tecnico_encargado__username',
        )
    ranking_ingresos = []
    for posicion, row in enumerate(ranking_ingresos_qs, start=1):
        tid = row['tecnico_encargado_id']
        nombre = (
            f"{row['tecnico_encargado__first_name'] or ''} "
            f"{row['tecnico_encargado__last_name'] or ''}"
        ).strip() or row['tecnico_encargado__username'] or '— Sin asignar —'
        item_ranking_ingreso = {
            'posicion': posicion,
            'tecnico_id': tid,
            'nombre': nombre,
            'sin_asignar': tid is None,
            'num_ingresos': row['num_ingresos'],
            'sin_salida': row['sin_salida'],
            'con_salida': row['con_salida'],
            'participacion': round(
                (row['num_ingresos'] / total_ingresos_ranking) * 100,
                1,
            ) if total_ingresos_ranking else 0,
        }
        if mostrar_valores_monetarios:
            item_ranking_ingreso.update({
                'total_acordado': row['total_acordado'] or D('0.00'),
                'total_anticipo': row['total_anticipo'] or D('0.00'),
            })
        ranking_ingresos.append(item_ranking_ingreso)

    # Base del ranking: salidas en el rango. La productividad se atribuye al
    # técnico que reparó en la salida, no al técnico encargado del ingreso.
    # Las tarjetas de arriba y los meses se suman de los mismos registros.
    registros = _registros_salidas_ranking(desde, hasta, mostrar_valores_monetarios)
    reacondicionados_periodo = _reacondicionados_ranking(desde, hasta)
    ajustes_periodo = _ajustes_puntaje_ranking(desde, hasta)
    ranking_list = _ranking_salidas_por_tecnico(
        registros,
        mostrar_valores_monetarios,
        _ventas_producto_ranking(desde, hasta),
        reacondicionados_periodo,
        ajustes_periodo,
    )
    # Los reacondicionados y los ajustes marcados como equipo reparado cuentan
    # como «Finalizado y reparado» también en las tarjetas de arriba.
    resumen_salidas = _aplicar_reparados_extra(
        _resumir_salidas(registros, mostrar_valores_monetarios),
        _total_reparados_extra(reacondicionados_periodo, ajustes_periodo),
    )

    _agregar_nivel_ranking(ranking_list)

    # Varios meses: además del total, cada mes por separado (para el equipo
    # completo y para cada técnico).
    meses_resumen = []
    for inicio_mes, fin_mes in periodo_filtro['meses']:
        registros_mes = [
            registro for registro in registros
            if inicio_mes <= registro['fecha_salida'] <= fin_mes
        ]
        reacondicionados_mes = _reacondicionados_ranking(inicio_mes, fin_mes)
        ajustes_mes = _ajustes_puntaje_ranking(inicio_mes, fin_mes)
        meses_resumen.append({
            'etiqueta': date_format(inicio_mes, 'F Y'),
            'resumen': _aplicar_reparados_extra(
                _resumir_salidas(registros_mes, mostrar_valores_monetarios),
                _total_reparados_extra(reacondicionados_mes, ajustes_mes),
            ),
            'por_tecnico': {
                fila['tecnico_id']: fila
                for fila in _ranking_salidas_por_tecnico(
                    registros_mes, mostrar_valores_monetarios,
                    reacondicionados=reacondicionados_mes, ajustes=ajustes_mes,
                )
            },
        })
    for fila in ranking_list:
        fila['por_mes'] = [
            {
                'etiqueta': mes['etiqueta'],
                'resumen': mes['por_tecnico'].get(fila['tecnico_id'])
                or _resumir_salidas([], mostrar_valores_monetarios),
            }
            for mes in meses_resumen
        ]

    # Solo el rango de fechas se compara con el período anterior: el mes,
    # los varios meses y el año muestran únicamente su propio período.
    periodo_anterior = (
        _periodo_anterior_ranking(desde, hasta)
        if periodo_filtro['modo'] == 'rango' else None
    )
    if periodo_anterior:
        anteriores = {
            fila['tecnico_id']: fila
            for fila in _ranking_salidas_por_tecnico(
                _registros_salidas_ranking(*periodo_anterior, False),
                False,
                reacondicionados=_reacondicionados_ranking(*periodo_anterior),
                ajustes=_ajustes_puntaje_ranking(*periodo_anterior),
            )
        }
        for fila in ranking_list:
            anterior = anteriores.get(fila['tecnico_id'])
            positivas_anterior = anterior['reparados'] if anterior else 0
            efectividad_anterior = anterior['efectividad'] if anterior else None
            fila['positivas_anterior'] = positivas_anterior
            fila['delta_positivas'] = fila['reparados'] - positivas_anterior
            fila['efectividad_anterior'] = efectividad_anterior
            fila['delta_efectividad'] = round(
                fila['efectividad'] - efectividad_anterior,
                1,
            ) if fila['efectividad'] is not None and efectividad_anterior is not None else None

    # Totales globales
    total_equipos = qs_ing.count()

    # Top tipos de equipo trabajados
    por_tipo = qs_ing.values('tipo_equipo').annotate(num=Count('id'))
    if mostrar_valores_monetarios:
        por_tipo = por_tipo.annotate(suma=Sum('valor_acordado'))
    por_tipo = por_tipo.order_by('-num')

    map_tipos = dict(IngresoEquipo._meta.get_field('tipo_equipo').choices)
    por_tipo_list = []
    for tipo in por_tipo:
        item_tipo = {
            'tipo': map_tipos.get(tipo['tipo_equipo'], tipo['tipo_equipo']),
            'num': tipo['num'],
        }
        if mostrar_valores_monetarios:
            item_tipo['suma'] = tipo['suma'] or D('0.00')
        por_tipo_list.append(item_tipo)

    comprobaciones = _comprobaciones_totales(
        resumen_salidas,
        ranking_list,
        meses_resumen,
        mostrar_valores_monetarios,
    )

    # Años para el filtro: desde el primer registro hasta el año actual.
    primeras_fechas = [
        SalidaEquipo.objects.aggregate(primera=Min('fecha_salida'))['primera'],
        IngresoEquipo.objects.aggregate(primera=Min('fecha_ingreso'))['primera'],
    ]
    anio_actual = timezone.localdate().year
    anios_elegidos = (periodo_filtro['mes_anio'], periodo_filtro['inicio_anio'], periodo_filtro['anio'])
    primer_anio = min([fecha.year for fecha in primeras_fechas if fecha] + [anio_actual, *anios_elegidos])
    ultimo_anio = max(anio_actual, *anios_elegidos)

    contexto = {
        'ranking_ingresos': ranking_ingresos,
        'ranking': ranking_list,
        # La tabla de posiciones aparece cuando compiten dos técnicos o más.
        'competidores': [fila for fila in ranking_list if not fila['sin_asignar']],
        'por_tipo': por_tipo_list,
        'total_equipos': total_equipos,
        # Iguales a la suma de todos los técnicos del ranking.
        'total_salidas_global': resumen_salidas['num_equipos'],
        'total_positivas_global': resumen_salidas['salidas_positivas'],
        'efectividad_global': resumen_salidas['efectividad'],
        'dias_promedio_global': resumen_salidas['dias_promedio'],
        'meses_resumen': meses_resumen,
        'resumen_salidas': resumen_salidas,
        'comprobaciones': comprobaciones,
        'todo_cuadra': all(comprobacion['cuadra'] for comprobacion in comprobaciones),
        'mostrar_valores_monetarios': mostrar_valores_monetarios,
        'filtros': {'desde': desde, 'hasta': hasta},
        'periodo_filtro': periodo_filtro,
        'modos_periodo': _MODOS_PERIODO_RANKING,
        'cantidades_meses': _CANTIDADES_MESES_RANKING,
        'meses_del_anio': sorted(MONTHS.items()),
        'anios_filtro': list(range(ultimo_anio, primer_anio - 1, -1)),
        'comparacion': _etiquetas_periodo_anterior(*periodo_anterior) if periodo_anterior else None,
    }
    if mostrar_valores_monetarios:
        contexto.update({
            'total_acordado_global': resumen_salidas['total_acordado'],
            'total_recaudado_global': resumen_salidas['total_recaudado'],
            'total_por_cobrar_global': resumen_salidas['total_por_cobrar'],
            'total_diag_no_reparado': resumen_salidas['acordado_no_reparados'],
        })
        # La Caja se ve en el Registro Administrativo, en el mes donde termina el período.
        contexto['mes_caja'] = _parse_date(hasta) or timezone.localdate()

    return render(request, 'salidas/totales.html', contexto)


# ═════════════════════════════════════════════════════════════════
# Vistas de Alertas (demora en taller + bodegaje post-salida)
# ═════════════════════════════════════════════════════════════════

@login_required
def alertas_demora(request):
    """
    Lista completa de equipos demorados en diagnóstico (4+ días sin diagnosticar).
    Muestra dos secciones: activos y silenciados.
    """
    es_admin_user = request.user.is_superuser or request.user.groups.filter(
        name__in=['Administradores', 'Admin']
    ).exists()

    qs_activos = equipos_demorados_qs(usuario=None)

    # Silenciados: mismo filtro de estado pero con diagnostico_silenciado=True
    from datetime import timedelta as _td
    fecha_limite = date.today() - _td(days=UMBRAL_DIAS_DIAGNOSTICO)
    qs_silenciados = (
        IngresoEquipo.objects
        .select_related('cliente', 'tecnico_encargado')
        .filter(fecha_ingreso__lte=fecha_limite)
        .filter(estado='ingresado')
        .filter(salida__isnull=True)
        .filter(diagnostico_silenciado=True)
        .order_by('fecha_ingreso', 'numero_equipo')
    )
    # Todos ven todo

    hoy = date.today()

    def _build(qs):
        return [{
            'ingreso': ing,
            'dias': dias_en_taller(ing, hoy=hoy),
            'wa_link': whatsapp_link_demora(ing),
        } for ing in qs]

    items = _build(qs_activos)
    items_silenciados = _build(qs_silenciados)

    return render(request, 'alertas_demora.html', {
        'items': items,
        'total': len(items),
        'items_silenciados': items_silenciados,
        'total_silenciados': len(items_silenciados),
        'umbral_dias': UMBRAL_DIAS_DIAGNOSTICO,
        'es_admin_view': es_admin_user,
    })


@login_required
def alertas_bodegaje(request):
    """
    Lista completa de salidas con bodegaje pendiente
    (5+ días sin que el cliente venga a retirar).

    Muestra dos secciones:
      - Activos: alertas visibles
      - Silenciados: alertas que el usuario marcó como "no molestar"
    """
    es_admin_user = request.user.is_superuser or request.user.groups.filter(
        name__in=['Administradores', 'Admin']
    ).exists()

    qs_activos = salidas_bodegaje_qs(usuario=None)

    # Para los silenciados: incluimos todos los del usuario/admin que estén silenciados
    from django.db.models import Q as _Q
    from datetime import timedelta as _td
    fecha_limite = date.today() - _td(days=UMBRAL_DIAS_BODEGAJE)
    qs_silenciados = (
        filtrar_plazo_bodegaje_vencido(SalidaEquipo.objects, fecha_limite)
        .select_related('ingreso', 'ingreso__cliente', 'ingreso__tecnico_encargado', 'tecnico_reparo')
        .filter(fecha_retiro_real__isnull=True)
        .filter(bodegaje_silenciado=True)
        .order_by('fecha_salida')
    )
    # Todos ven todo

    hoy = date.today()

    def _build_items(qs):
        out = []
        total = D('0.00')
        for sal in qs:
            bod = sal.calcular_bodegaje(hoy=hoy)
            out.append({
                'salida': sal,
                'ingreso': sal.ingreso,
                'dias_desde_salida': dias_desde_inicio_bodegaje(sal, hoy=hoy),
                'bodegaje_dias': bod['dias'],
                'bodegaje_monto': bod['monto'],
                'wa_link': whatsapp_link_bodegaje(sal),
            })
            total += bod['monto']
        return out, total

    items, total_acumulado = _build_items(qs_activos)
    items_silenciados, total_silenciados = _build_items(qs_silenciados)

    return render(request, 'alertas_bodegaje.html', {
        'items': items,
        'total': len(items),
        'total_acumulado': total_acumulado,
        'items_silenciados': items_silenciados,
        'total_silenciados': len(items_silenciados),
        'total_acumulado_silenciado': total_silenciados,
        'umbral_dias': UMBRAL_DIAS_BODEGAJE,
        'costo_dia': COSTO_BODEGAJE_DIA,
        'es_admin_view': es_admin_user,
    })


@tecnico_requerido
def salida_listo_aviso(request, pk):
    """
    Pantalla post-salida positiva: muestra el botón "Avisar al cliente
    por WhatsApp que su equipo está listo".
    """
    salida = get_object_or_404(
        SalidaEquipo.objects.select_related('ingreso', 'ingreso__cliente'),
        pk=pk,
    )
    confirmacion_pendiente = request.session.pop(
        'confirmar_ubicacion_salida_id',
        None,
    )
    actividad, _ = UsuarioActividad.objects.get_or_create(user=request.user)
    return render(request, 'salidas/listo_aviso.html', {
        'salida': salida,
        'ingreso': salida.ingreso,
        'wa_link': whatsapp_link_equipo_listo(salida),
        'mostrar_guia_saldo_pendiente': not actividad.ocultar_guia_saldo_pendiente,
        # Después de cada Guardar se muestra una confirmación una sola vez.
        # Si el equipo ya salió, la plantilla informa ese estado en lugar de
        # volver a preguntar algo que podría contradecir la fecha de retiro.
        'mostrar_confirmacion_guardado': confirmacion_pendiente == salida.pk,
        'salida_ya_confirmada': salida.cliente_ya_retiro,
    })


@tecnico_requerido
@require_POST
def salida_ocultar_guia_saldo_pendiente(request):
    """Guarda, para el usuario actual, que la guía no debe mostrarse otra vez."""
    actividad, _ = UsuarioActividad.objects.get_or_create(user=request.user)
    if not actividad.ocultar_guia_saldo_pendiente:
        actividad.ocultar_guia_saldo_pendiente = True
        actividad.save(update_fields=['ocultar_guia_saldo_pendiente'])
    return JsonResponse({'ok': True})


@tecnico_requerido
@require_POST
def salida_enviar_correo_finalizacion(request, pk):
    """Envía el acta cuando el usuario confirma el aviso de finalización."""
    salida = get_object_or_404(
        SalidaEquipo.objects.select_related('ingreso', 'ingreso__cliente'),
        pk=pk,
    )
    destino = (salida.ingreso.cliente.correo or '').strip()
    if not destino:
        return JsonResponse({
            'ok': False,
            'codigo': 'sin_correo',
            'mensaje': 'El cliente no tiene un correo registrado.',
        })
    if not getattr(settings, 'SALIDA_EMAIL_AUTOMATICO', True):
        return JsonResponse({
            'ok': False,
            'codigo': 'desactivado',
            'mensaje': 'El envío automático de finalización está desactivado.',
        })

    enviado = enviar_correo_finalizacion_seguro(salida.pk)
    if not enviado:
        return JsonResponse({
            'ok': False,
            'codigo': 'fallo_envio',
            'mensaje': 'No se pudo enviar el correo. La finalización quedó guardada correctamente.',
        })
    return JsonResponse({
        'ok': True,
        'mensaje': f'Acta enviada correctamente a {destino}.',
    })


def _url_retorno_salida(request, nombre_default):
    """Respeta `next` solo cuando apunta al propio sistema."""
    next_url = request.POST.get('next') or request.GET.get('next') or ''
    if next_url and url_has_allowed_host_and_scheme(
        next_url,
        allowed_hosts={request.get_host()},
        require_https=request.is_secure(),
    ):
        return next_url
    return reverse(f'econotec:{nombre_default}')


def _programar_correo_salida_fisica(request, salida, abono_pks=()):
    """Programa el acta de salida tras el commit sin arriesgar la operación."""
    if not getattr(settings, 'SALIDA_EMAIL_AUTOMATICO', True):
        return

    destino = (salida.ingreso.cliente.correo or '').strip()
    if not destino:
        messages.warning(
            request,
            'La salida quedó confirmada, pero no se envió correo porque el cliente '
            'no tiene uno registrado.',
        )
        return

    pks = tuple(abono_pks)
    transaction.on_commit(
        lambda salida_pk=salida.pk, abonos=pks: enviar_correo_salida_fisica_seguro(
            salida_pk,
            abonos,
        )
    )
    messages.info(
        request,
        f'El acta de salida actualizada será enviada a {destino}.',
    )


BODEGAJE_PERSONALIZADO_CAMPO = 'bodegaje_monto_personalizado'


def _bodegaje_personalizado(datos):
    """Valor de bodegaje que el usuario escribió a mano al confirmar la salida.

    Devuelve (monto, error). Sin valor escrito: (None, '') y se cobra el acumulado.
    """
    texto = (datos.get(BODEGAJE_PERSONALIZADO_CAMPO) or '').strip().replace(',', '.')
    if not texto:
        return None, ''
    try:
        monto = D(texto)
    except (InvalidOperation, ValueError):
        return None, 'El valor de bodegaje escrito no es un número válido.'
    if not monto.is_finite() or monto <= 0:
        return None, 'El valor de bodegaje debe ser mayor a $0.00.'
    monto = monto.quantize(D('0.01'))
    if monto <= 0 or monto >= D('100000000'):
        return None, 'El valor de bodegaje debe ser mayor a $0.00.'
    return monto, ''


def _crear_abonos_bodegaje(salida, pago, monto_bodegaje, dias_bodegaje, usuario, monto_acumulado=None):
    """Registra uno o dos abonos según el método elegido para el bodegaje."""
    if monto_acumulado is not None and monto_acumulado != monto_bodegaje:
        detalle_cobro = (
            f'Cobro de bodegaje con valor puesto por el usuario (acumulado ${monto_acumulado:.2f} '
            f'por {dias_bodegaje} día(s)) al retirar el equipo.'
        )
    else:
        detalle_cobro = f'Cobro por {dias_bodegaje} día(s) de bodegaje al retirar el equipo.'
    metodo = pago['pago_bod_metodo']
    if metodo == 'mixto':
        partes = [
            {
                'monto': pago['pago_bod_monto_1'],
                'metodo': pago['pago_bod_metodo_1'],
                'banco': pago.get('pago_bod_banco_1') or '',
                'banco_otro': pago.get('pago_bod_banco_otro_1') or '',
                'tarjeta_app': pago.get('pago_bod_tarjeta_app_1') or '',
                'comprobante_url': pago.get('pago_bod_comprobante_url_1') or '',
            },
            {
                'monto': pago['pago_bod_monto_2'],
                'metodo': pago['pago_bod_metodo_2'],
                'banco': pago.get('pago_bod_banco_2') or '',
                'banco_otro': pago.get('pago_bod_banco_otro_2') or '',
                'tarjeta_app': pago.get('pago_bod_tarjeta_app_2') or '',
                'comprobante_url': pago.get('pago_bod_comprobante_url_2') or '',
            },
        ]
    else:
        partes = [{
            'monto': monto_bodegaje,
            'metodo': metodo,
            'banco': pago.get('pago_bod_banco') or '',
            'banco_otro': pago.get('pago_bod_banco_otro') or '',
            'tarjeta_app': pago.get('pago_bod_tarjeta_app') or '',
            'comprobante_url': pago.get('pago_bod_comprobante_url') or '',
        }]

    abonos = []
    total_partes = len(partes)
    for indice, parte in enumerate(partes, start=1):
        metodo_parte = parte['metodo']
        detalle_mixto = (
            f' Pago mixto (parte {indice} de {total_partes}).'
            if total_partes > 1
            else ''
        )
        abono = Abono.objects.create(
            ingreso=salida.ingreso,
            monto=parte['monto'],
            fecha=date.today(),
            metodo=metodo_parte,
            banco=parte['banco'] if metodo_parte == 'transferencia' else '',
            banco_otro=(
                parte['banco_otro']
                if metodo_parte == 'transferencia' and parte['banco'] == 'otro'
                else ''
            ),
            tarjeta_app=parte['tarjeta_app'] if metodo_parte == 'tarjeta' else '',
            comprobante_url=(
                parte['comprobante_url'] if metodo_parte == 'transferencia' else ''
            ),
            observaciones=f'{detalle_cobro}{detalle_mixto}',
            bodegaje_decision='si' if indice == 1 else 'na',
            bodegaje_monto_aplicado=(
                monto_bodegaje if indice == 1 else D('0.00')
            ),
            registrado_por=usuario,
        )
        registrar_bitacora(
            usuario,
            'abono',
            (
                f'Cobro de bodegaje {abono.numero_recibo} por ${abono.monto:.2f} '
                f'en #{salida.ingreso.codigo_equipo}.'
            ),
            ingreso=salida.ingreso,
            salida=salida,
            abono=abono,
            dedupe_key=f'abono:{abono.pk}:bodegaje-salida',
        )
        abonos.append(abono)
    return abonos


@tecnico_requerido
@require_POST
@transaction.atomic
def salida_marcar_retirada(request, pk):
    """
    Marca la salida como "Cliente ya retiró", congelando el bodegaje
    acumulado hasta hoy. Esto cierra el caso.

    Si en el POST viene `aplicar_bodegaje=on`, valida y registra el pago
    del bodegaje antes de cerrar el expediente.
    """
    salida = get_object_or_404(
        SalidaEquipo.objects.select_related('ingreso', 'ingreso__cliente'),
        pk=pk,
    )

    if salida.cliente_ya_retiro:
        messages.info(
            request,
            f'El equipo {salida.ingreso.codigo_equipo} ya consta fuera de la oficina.'
        )
        return redirect('econotec:salida_retiros_lista')

    if not puede_confirmar_salida_fisica(request.user):
        messages.error(
            request,
            'No tienes permiso para confirmar la salida de la oficina. '
            'La confirma una asesora o un administrador.'
        )
        return redirect(_url_retorno_salida(request, 'salida_lista'))

    # La salida le cuenta a la asesora elegida («¿A quién pertenece esta salida?»).
    asesora, error_asesora = salida_asesora.asesora_de_la_salida(request)
    if error_asesora:
        messages.error(request, f'No se confirmó la salida: {error_asesora}')
        return redirect(_url_retorno_salida(request, 'salida_lista'))

    saldo_pendiente = salida.ingreso.diferencia
    if saldo_pendiente > 0:
        messages.error(
            request,
            f'El equipo {salida.ingreso.codigo_equipo} tiene un saldo pendiente de '
            f'${saldo_pendiente:.2f}. Debe pagarse antes de confirmar la salida de la oficina.'
        )
        return redirect('econotec:salida_listo_aviso', pk=salida.pk)

    bod = salida.calcular_bodegaje()
    aplicar = request.POST.get('aplicar_bodegaje') == 'on'
    # Si el bodegaje ya se cobró o perdonó en un abono, se respeta esa decisión:
    # no se vuelve a cobrar ni se marca como perdonado lo que ya se cobró.
    bodegaje_ya_decidido = bool(bod.get('cerrado'))
    if bodegaje_ya_decidido:
        aplicar = salida.bodegaje_aplicado_al_pago
    # Lo que se cobra: el acumulado, o el valor que el usuario escribió a mano.
    monto_cobro = bod['monto']

    pago_bodegaje = None
    if bod['monto'] > 0 and aplicar and not bodegaje_ya_decidido:
        monto_personalizado, error_personalizado = _bodegaje_personalizado(request.POST)
        if error_personalizado:
            messages.error(
                request,
                f'No se confirmó la salida: {error_personalizado}',
            )
            return redirect(_url_retorno_salida(request, 'salida_lista'))
        if monto_personalizado is not None:
            monto_cobro = monto_personalizado
        pago_bodegaje = CobroBodegajeForm(
            request.POST,
            monto_esperado=monto_cobro,
        )
        if not pago_bodegaje.is_valid():
            errores = ' '.join(
                str(error)
                for lista_errores in pago_bodegaje.errors.values()
                for error in lista_errores
            )
            messages.error(
                request,
                f'No se confirmó la salida: revisa el pago de bodegaje. {errores}',
            )
            return redirect(_url_retorno_salida(request, 'salida_lista'))

    salida.fecha_retiro_real = date.today()
    salida.retiro_confirmado_por = asesora
    # La fecha confirma la ubicación física. Los resultados negativos deben
    # conservarse para no convertir un equipo sin reparar en uno reparado.
    if salida.estado_reparacion == 'pendiente_retiro':
        salida.estado_reparacion = 'retirado'
    salida.bodegaje_dias_congelado = bod['dias']
    salida.bodegaje_monto_congelado = monto_cobro
    salida.bodegaje_aplicado_al_pago = aplicar
    salida.save(update_fields=[
        'fecha_retiro_real',
        'retiro_confirmado_por',
        'estado_reparacion',
        'bodegaje_dias_congelado',
        'bodegaje_monto_congelado',
        'bodegaje_aplicado_al_pago',
    ])

    avisar_cambio(
        request.user, 'salida_fisica',
        f'Confirmó la salida de la oficina (salida de {salida_asesora.nombre(asesora)}).',
        ingreso=salida.ingreso,
    )
    messages.info(request, f'Salida de retiro registrada a nombre de {salida_asesora.nombre(asesora)}.')

    abonos_bodegaje = []
    if pago_bodegaje is not None:
        abonos_bodegaje = _crear_abonos_bodegaje(
            salida,
            pago_bodegaje.cleaned_data,
            monto_cobro,
            bod['dias'],
            request.user,
            monto_acumulado=bod['monto'],
        )

    _programar_correo_salida_fisica(
        request,
        salida,
        [abono.pk for abono in abonos_bodegaje],
    )

    if bodegaje_ya_decidido and bod['monto'] > 0:
        messages.success(
            request,
            f'Salida de la oficina confirmada para el equipo {salida.ingreso.codigo_equipo}. '
            + (
                f'El bodegaje de ${bod["monto"]} ya se había cobrado en un abono.'
                if aplicar
                else f'El bodegaje de ${bod["monto"]} ya se había perdonado en un abono.'
            )
        )
    elif bod['monto'] > 0:
        if aplicar and monto_cobro != bod['monto']:
            messages.success(
                request,
                f'Salida de la oficina confirmada para el equipo {salida.ingreso.codigo_equipo}. '
                f'Se cobraron ${monto_cobro} de bodegaje (valor puesto por ti; '
                f'acumulado ${bod["monto"]} por {bod["dias"]} días).'
            )
        elif aplicar:
            messages.success(
                request,
                f'Salida de la oficina confirmada para el equipo {salida.ingreso.codigo_equipo}. '
                f'Se cobraron ${bod["monto"]} de bodegaje ({bod["dias"]} días).'
            )
        else:
            messages.success(
                request,
                f'Salida de la oficina confirmada para el equipo {salida.ingreso.codigo_equipo}. '
                f'Bodegaje de ${bod["monto"]} ({bod["dias"]} días) NO cobrado al cliente.'
            )
    else:
        messages.success(
            request,
            f'Salida de la oficina confirmada para el equipo {salida.ingreso.codigo_equipo}.'
        )

    return redirect(_url_retorno_salida(request, 'salida_retiros_lista'))


@admin_requerido
@require_POST
def salida_deshacer_retiro(request, pk):
    """
    Deshace el retiro físico de un equipo. Solo para administradores.
    """
    salida = get_object_or_404(SalidaEquipo, pk=pk)

    if not salida.cliente_ya_retiro:
        messages.info(
            request,
            f'El equipo {salida.ingreso.codigo_equipo} no tenía confirmada la salida de la oficina.'
        )
        return redirect('econotec:salida_lista')

    if salida.finalizado_a_domicilio:
        # Nunca estuvo en la oficina: para llevarlo allá se edita la finalización.
        messages.info(
            request,
            f'El equipo {salida.ingreso.codigo_equipo} se finalizó a domicilio y no tiene una '
            'salida de la oficina que deshacer. Para llevarlo a la oficina, edita su finalización.'
        )
        return redirect(f"{reverse('econotec:salida_lista')}?alcance={ALCANCE_DOMICILIO}")

    salida.fecha_retiro_real = None
    salida.retiro_confirmado_por = None
    if salida.estado_reparacion == 'retirado':
        salida.estado_reparacion = 'pendiente_retiro'
    salida.bodegaje_dias_congelado = None
    salida.bodegaje_monto_congelado = None
    salida.bodegaje_aplicado_al_pago = False
    salida.save(update_fields=[
        'fecha_retiro_real',
        'retiro_confirmado_por',
        'estado_reparacion',
        'bodegaje_dias_congelado',
        'bodegaje_monto_congelado',
        'bodegaje_aplicado_al_pago',
    ])
    messages.success(
        request,
        f'Deshecho: el equipo {salida.ingreso.codigo_equipo} vuelve a constar dentro de la oficina.'
    )
    return redirect('econotec:salida_lista')


@tecnico_requerido
@require_POST
def salida_bodegaje_silenciar(request, pk):
    """
    Activa/desactiva el modo 'no molestar' para la alerta de bodegaje
    de un equipo específico. El bodegaje sigue acumulándose; solo se
    oculta del banner del dashboard.

    El parámetro POST `accion` puede ser 'silenciar' o 'reactivar'.
    Si no viene, hace toggle.
    """
    salida = get_object_or_404(SalidaEquipo, pk=pk)
    accion = (request.POST.get('accion') or '').strip().lower()

    if accion == 'silenciar':
        salida.bodegaje_silenciado = True
    elif accion == 'reactivar':
        salida.bodegaje_silenciado = False
    else:
        # Toggle
        salida.bodegaje_silenciado = not salida.bodegaje_silenciado

    salida.save(update_fields=['bodegaje_silenciado', 'actualizado'])
    avisar_cambio(
        request.user, 'alerta',
        f'{"Silenció" if salida.bodegaje_silenciado else "Reactivó"} la alerta de bodegaje.',
        ingreso=salida.ingreso,
    )

    codigo = salida.ingreso.codigo_equipo
    if salida.bodegaje_silenciado:
        messages.success(
            request,
            f'🔕 Alerta silenciada para el equipo {codigo}. '
            f'El bodegaje sigue acumulándose, pero no aparecerá en el dashboard.'
        )
    else:
        messages.success(
            request,
            f'🔔 Alerta reactivada para el equipo {codigo}.'
        )

    # Volver a donde venía: alerta detallada o dashboard
    next_url = request.POST.get('next', '')
    if url_has_allowed_host_and_scheme(next_url, allowed_hosts={request.get_host()}, require_https=request.is_secure()):
        return redirect(next_url)
    return redirect('econotec:bienvenida')


@tecnico_requerido
@require_POST
def ingreso_diagnostico_silenciar(request, pk):
    """
    Activa/desactiva el modo 'no molestar' para la alerta de diagnóstico
    pendiente de un equipo específico. El equipo sigue pendiente; solo
    se oculta del banner del dashboard.

    Se reactiva automáticamente cuando el estado del equipo cambia
    (lógica implementada en IngresoEquipo.save()).

    El parámetro POST `accion` puede ser 'silenciar' o 'reactivar'.
    Si no viene, hace toggle.
    """
    ingreso = get_object_or_404(IngresoEquipo, pk=pk)
    accion = (request.POST.get('accion') or '').strip().lower()

    if accion == 'silenciar':
        ingreso.diagnostico_silenciado = True
    elif accion == 'reactivar':
        ingreso.diagnostico_silenciado = False
    else:
        # Toggle
        ingreso.diagnostico_silenciado = not ingreso.diagnostico_silenciado

    ingreso.save(update_fields=['diagnostico_silenciado', 'actualizado'])
    avisar_cambio(
        request.user, 'alerta',
        f'{"Silenció" if ingreso.diagnostico_silenciado else "Reactivó"} la alerta de diagnóstico.',
        ingreso=ingreso,
    )

    codigo = ingreso.codigo_equipo
    if ingreso.diagnostico_silenciado:
        messages.success(
            request,
            f'🔕 Alerta silenciada para el equipo {codigo}. '
            f'Se reactivará automáticamente cuando cambie el estado del equipo.'
        )
    else:
        messages.success(
            request,
            f'🔔 Alerta de diagnóstico reactivada para el equipo {codigo}.'
        )

    next_url = request.POST.get('next', '')
    if url_has_allowed_host_and_scheme(next_url, allowed_hosts={request.get_host()}, require_https=request.is_secure()):
        return redirect(next_url)
    return redirect('econotec:bienvenida')


# ═════════════════════════════════════════════════════════════════
# API Perfil (Gamificación)
# ═════════════════════════════════════════════════════════════════

COLORES_PERFIL_ASESOR = {
    '#0d47a1': 'Azul',
    '#ec4899': 'Rosa',
    '#c62828': 'Rojo',
    '#f97618': 'Naranja',
    '#2e7d32': 'Verde',
    '#f9c74f': 'Amarillo',
}


def _hora_bitacora(dt):
    local = timezone.localtime(dt)
    hora = local.hour % 12 or 12
    return f'{hora}:{local.minute:02d}'


def _periodo_bitacora(dt):
    return 'AM' if timezone.localtime(dt).hour < 12 else 'PM'


def _texto_evento_bitacora_para_copiar(texto):
    texto = (texto or '').strip()
    marcador_detalles = '. Detalles: '
    if marcador_detalles not in texto:
        return texto

    base, detalles_txt = texto.split(marcador_detalles, 1)
    detalles = [
        detalle.strip().rstrip('.')
        for detalle in detalles_txt.rstrip('.').split(';')
        if detalle.strip()
    ]
    if not detalles:
        return texto

    lineas_detalles = '\n'.join(f'  - {detalle}.' for detalle in detalles)
    return f'{base.strip()}.\nDetalles:\n{lineas_detalles}'


def _linea_bitacora_para_copiar(evento):
    hora = f'{_hora_bitacora(evento["momento"])} {_periodo_bitacora(evento["momento"])}'
    return f'*{hora}* - {_texto_evento_bitacora_para_copiar(evento["texto"])}'


def _texto_limpio_bitacora(texto, max_len=170):
    texto = ' '.join((texto or '').split())
    if len(texto) <= max_len:
        return texto
    return texto[:max_len - 1].rstrip() + '…'


def _equipo_bitacora(ingreso):
    partes = [
        ingreso.tipo_equipo_display,
        ingreso.marca,
        ingreso.modelo_serie_detalle,
    ]
    return ' '.join(p for p in partes if p).strip()


def _texto_ingreso_bitacora(ingreso):
    equipo = _equipo_bitacora(ingreso)
    return f'Ingreso de equipo registrado: {equipo} #{ingreso.codigo_equipo} para {ingreso.cliente.nombres}.'


def _texto_venta_bitacora(venta):
    descripcion = _texto_limpio_bitacora(venta.problema_reportado, max_len=120)
    if not descripcion:
        descripcion = _equipo_bitacora(venta) or 'producto'
    valor = venta.valor_acordado or D('0.00')
    domicilio = venta.valor_domicilio_aplicable
    if domicilio > 0:
        return (
            f'Venta de producto registrada: {descripcion} #{venta.codigo_equipo} para {venta.cliente.nombres} '
            f'por ${valor:.2f} + domicilio ${domicilio:.2f} (total ${valor + domicilio:.2f}).'
        )
    return f'Venta de producto registrada: {descripcion} #{venta.codigo_equipo} para {venta.cliente.nombres} por ${valor:.2f}.'


def _texto_estado_ingreso_bitacora(ingreso):
    estado = ingreso.estado_visual_display
    subestado = ingreso.subestado_visual_display
    detalle = f'{estado} - {subestado}' if subestado and subestado != estado else estado
    return f'Cambio de estado en {_equipo_bitacora(ingreso)} #{ingreso.codigo_equipo}: {detalle}.'


_LABELS_CAMPOS_BITACORA = {
    'cedula': 'Cédula / RUC',
    'nombres': 'Cliente',
    'whatsapp': 'WhatsApp',
    'correo': 'Correo',
    'sector': 'Sector',
    'sector_otro': 'Sector otro',
    'numero_factura': 'Factura N°',
    'asesor_comercial': 'Asesora comercial',
    'tecnico_encargado': 'Técnico recibido',
    'fecha_ingreso': 'Fecha de ingreso',
    'tipo_equipo': 'Tipo de equipo',
    'tipo_equipo_otro': 'Tipo especificado',
    'marca': 'Marca',
    'modelo_serie': 'Modelo',
    'serie': 'Serie',
    'accesorios_entregados': 'Accesorios',
    'problema_reportado': 'Problema reportado',
    'firma_cliente': 'Firma del cliente',
    'firma_cliente_opcion': 'Firma del cliente',
    'firma_cliente_imagen': 'Imagen de firma',
    'diagnostico_inmediato': 'Diagnóstico inmediato',
    'valor_diagnostico': 'Valor diagnóstico',
    'valor_acordado': 'Valor acordado',
    'valor_acordado_estado': 'Estado del valor acordado',
    'abono_anticipo': 'Anticipo',
    'diagnostico_metodo': 'Método diagnóstico',
    'diagnostico_banco': 'Banco diagnóstico',
    'diagnostico_banco_otro': 'Banco diagnóstico otro',
    'diagnostico_tarjeta_app': 'Tarjeta/App diagnóstico',
    'diagnostico_comprobante_url': 'Comprobante diagnóstico',
    'diagnostico_monto_1': 'Monto diagnóstico 1',
    'diagnostico_metodo_1': 'Método diagnóstico 1',
    'diagnostico_banco_1': 'Banco diagnóstico 1',
    'diagnostico_monto_2': 'Monto diagnóstico 2',
    'diagnostico_metodo_2': 'Método diagnóstico 2',
    'diagnostico_banco_2': 'Banco diagnóstico 2',
    'anticipo_metodo': 'Método anticipo',
    'anticipo_banco': 'Banco anticipo',
    'anticipo_banco_otro': 'Banco anticipo otro',
    'anticipo_tarjeta_app': 'Tarjeta/App anticipo',
    'anticipo_comprobante_url': 'Comprobante anticipo',
    'anticipo_monto_1': 'Monto anticipo 1',
    'anticipo_metodo_1': 'Método anticipo 1',
    'anticipo_banco_1': 'Banco anticipo 1',
    'anticipo_monto_2': 'Monto anticipo 2',
    'anticipo_metodo_2': 'Método anticipo 2',
    'anticipo_banco_2': 'Banco anticipo 2',
    'estado': 'Estado del equipo',
    'subestado_reparacion': 'Detalle de reparación',
    'subestado_entregado': 'Detalle de entrega',
    'equipo_garantia': 'Equipo de garantía',
    'equipo_garantia_manual': 'Equipo garantía manual',
    'motivo_garantia': 'Motivo de garantía',
}

_ORDEN_CAMPOS_BITACORA = [
    'estado', 'subestado_reparacion', 'subestado_entregado',
    'tipo_equipo', 'tipo_equipo_otro', 'marca', 'modelo_serie', 'serie',
    'tecnico_encargado', 'asesor_comercial', 'fecha_ingreso', 'numero_factura',
    'problema_reportado', 'accesorios_entregados',
    'valor_acordado_estado', 'valor_acordado', 'diagnostico_inmediato',
    'valor_diagnostico', 'abono_anticipo',
    'diagnostico_metodo', 'diagnostico_banco', 'diagnostico_banco_otro',
    'diagnostico_tarjeta_app', 'diagnostico_comprobante_url',
    'diagnostico_monto_1', 'diagnostico_metodo_1', 'diagnostico_banco_1',
    'diagnostico_monto_2', 'diagnostico_metodo_2', 'diagnostico_banco_2',
    'anticipo_metodo', 'anticipo_banco', 'anticipo_banco_otro',
    'anticipo_tarjeta_app', 'anticipo_comprobante_url',
    'anticipo_monto_1', 'anticipo_metodo_1', 'anticipo_banco_1',
    'anticipo_monto_2', 'anticipo_metodo_2', 'anticipo_banco_2',
    'equipo_garantia', 'equipo_garantia_manual', 'motivo_garantia',
    'firma_cliente', 'firma_cliente_opcion', 'firma_cliente_imagen',
    'cedula', 'nombres', 'whatsapp', 'correo', 'sector', 'sector_otro',
]

_CAMPOS_DINERO_BITACORA = {
    'valor_diagnostico', 'valor_acordado', 'abono_anticipo',
    'diagnostico_monto_1', 'diagnostico_monto_2',
    'anticipo_monto_1', 'anticipo_monto_2',
}

_CAMPOS_AUXILIARES_NO_BITACORA = {
    'valor_acordado_estado',
    'firma_cliente_opcion',
}


def _snapshot_form_original(form):
    instancia = getattr(form, 'instance', None)
    valores = {}
    for campo in form.fields:
        if instancia is not None and hasattr(instancia, campo):
            valores[campo] = getattr(instancia, campo)
        else:
            valores[campo] = (getattr(form, 'initial', {}) or {}).get(campo)
    return valores


def _label_cambio_bitacora(form, campo):
    if campo in _LABELS_CAMPOS_BITACORA:
        return _LABELS_CAMPOS_BITACORA[campo]
    field = form.fields.get(campo)
    if field and field.label:
        return str(field.label)
    modelo = getattr(getattr(form, '_meta', None), 'model', None)
    if modelo:
        try:
            return str(modelo._meta.get_field(campo).verbose_name).capitalize()
        except Exception:
            pass
    return campo.replace('_', ' ').capitalize()


def _display_cambio_bitacora(form, campo, valor):
    if campo in ('tecnico_encargado',):
        return nombre_corto_usuario(valor) if valor else '—'
    if campo == 'equipo_garantia':
        return valor.codigo_equipo if valor else '—'
    if campo in ('firma_cliente',):
        return 'Sí' if bool(valor) else 'No'
    if campo in ('firma_cliente_imagen',):
        return 'Guardada' if valor else 'Sin imagen'
    if valor in (None, ''):
        return '—'
    if campo in _CAMPOS_DINERO_BITACORA:
        try:
            return f'${D(str(valor)):.2f}'
        except Exception:
            return str(valor)
    if isinstance(valor, date):
        return valor.strftime('%d/%m/%Y')

    modelo = getattr(getattr(form, '_meta', None), 'model', None)
    if modelo:
        try:
            model_field = modelo._meta.get_field(campo)
            if model_field.choices:
                choices = dict(model_field.flatchoices)
                return str(choices.get(valor, choices.get(str(valor), valor)))
        except Exception:
            pass

    field = form.fields.get(campo)
    choices = getattr(field, 'choices', None)
    if choices and campo != 'tecnico_encargado':
        try:
            choices_dict = dict(choices)
            return str(choices_dict.get(valor, choices_dict.get(str(valor), valor)))
        except Exception:
            pass

    return _texto_limpio_bitacora(str(valor), max_len=90)


def _campos_ordenados_bitacora(campos):
    orden = {campo: idx for idx, campo in enumerate(_ORDEN_CAMPOS_BITACORA)}
    return sorted(campos, key=lambda campo: (orden.get(campo, 999), campo))


def _detalles_cambios_form_bitacora(form, campos, valores_antes):
    detalles = []
    for campo in _campos_ordenados_bitacora(campos):
        if campo in _CAMPOS_AUXILIARES_NO_BITACORA:
            continue
        if campo not in form.fields:
            continue
        antes = _display_cambio_bitacora(form, campo, valores_antes.get(campo))
        despues = _display_cambio_bitacora(form, campo, form.cleaned_data.get(campo))
        if antes == despues:
            continue
        detalles.append(f'{_label_cambio_bitacora(form, campo)}: {antes} -> {despues}')
    return detalles


def _texto_actualizacion_ingreso_bitacora(
    ingreso,
    cli_form,
    ing_form,
    campos_cliente,
    campos_ingreso,
    valores_cliente_antes,
    valores_ingreso_antes,
):
    detalles = []
    detalles.extend(_detalles_cambios_form_bitacora(
        ing_form,
        campos_ingreso,
        valores_ingreso_antes,
    ))
    detalles.extend(_detalles_cambios_form_bitacora(
        cli_form,
        campos_cliente,
        valores_cliente_antes,
    ))

    texto = f'Datos actualizados en {_equipo_bitacora(ingreso)} #{ingreso.codigo_equipo} para {ingreso.cliente.nombres}.'
    if detalles:
        texto += f' Detalles: {"; ".join(detalles)}.'
    return texto


def _ingreso_permite_reparacion_check(ingreso):
    return (
        (
            ingreso.estado == 'en_reparacion'
            and ingreso.subestado_reparacion == 'en_reparacion'
        )
        or ingreso.estado == 'garantia'
    )


def _usuario_reparacion_check_bitacora(user, ingreso):
    if es_tecnico(user):
        return user
    if ingreso.tecnico_encargado_id:
        return ingreso.tecnico_encargado
    return None


def _reparacion_check_dedupe_key(user, ingreso, dia):
    return f'reparacion-check:{dia.isoformat()}:{user.pk}:{ingreso.pk}'


def _reparacion_check_ya_registrado(user, ingreso, dia):
    return BitacoraTecnico.objects.filter(
        dedupe_key=_reparacion_check_dedupe_key(user, ingreso, dia)
    ).exists()


def _texto_reparacion_check_bitacora(ingreso, user):
    tecnico = nombre_corto_usuario(user)
    equipo = _equipo_bitacora(ingreso) or 'equipo'
    problema = _texto_limpio_bitacora(ingreso.problema_reportado, max_len=150)
    accesorios = _texto_limpio_bitacora(ingreso.accesorios_entregados, max_len=90)
    cliente = _texto_limpio_bitacora(ingreso.cliente.nombres, max_len=80)
    garantia_ref = _texto_limpio_bitacora(ingreso.equipo_garantia_referencia, max_len=90)
    motivo_garantia = _texto_limpio_bitacora(ingreso.motivo_garantia, max_len=150)

    partes = [
        f'El técnico {tecnico} aún sigue reparando este equipo: {equipo} #{ingreso.codigo_equipo}',
    ]
    if cliente:
        partes.append(f'cliente {cliente}')
    if problema and problema.strip(' .').lower() not in ('no', 'n/a', 'na', 'ninguno', 'ninguna', '-'):
        partes.append(f'problema reportado: {problema}')
    if accesorios:
        partes.append(f'accesorios: {accesorios}')
    if ingreso.estado == 'garantia':
        if garantia_ref:
            partes.append(f'garantía de {garantia_ref}')
        if motivo_garantia:
            partes.append(f'motivo de garantía: {motivo_garantia}')
        partes.append('estado confirmado: Garantía')
    else:
        partes.append('estado confirmado: En reparación -> En reparación')
    return '. '.join(partes) + '.'


def _texto_salida_bitacora(salida):
    ingreso = salida.ingreso
    equipo = _equipo_bitacora(ingreso)
    reporte = _texto_limpio_bitacora(ingreso.reporte_tecnico)

    if reporte:
        base = reporte.rstrip('.')
    else:
        base = f'Trabajo registrado en {equipo}'.strip()

    if salida.estado_reparacion in ('pendiente_retiro', 'retirado'):
        return f'{base} #{ingreso.codigo_equipo} lista, cliente notificado.'
    if salida.estado_reparacion in ('garantia', 'garantia_fallos_adicionales'):
        return f'{base} #{ingreso.codigo_equipo} salida por garantía.'
    if salida.estado_reparacion == 'cortesia':
        return f'{base} #{ingreso.codigo_equipo} salida de cortesía, sin cobro.'
    if salida.estado_reparacion == 'cliente_no_acepta':
        return f'{base} #{ingreso.codigo_equipo} cliente no quiso reparar.'
    if salida.estado_reparacion == 'no_reparable':
        return f'{base} #{ingreso.codigo_equipo} no se pudo reparar.'
    if salida.estado_reparacion == 'revision':
        return f'{base} #{ingreso.codigo_equipo} salió en revisión.'
    return f'{base} #{ingreso.codigo_equipo} {salida.get_estado_reparacion_display()}.'


def _eventos_bitacora_usuario(user, dia=None):
    dia = dia or timezone.localdate()
    eventos = []
    eventos_guardados = (
        BitacoraTecnico.objects
        .select_related('ingreso', 'salida', 'abono')
        .filter(user=user, momento__date=dia)
        .order_by('momento', 'pk')
    )
    ingresos_con_evento_por_tipo = {}
    salidas_con_evento = set()
    abonos_con_evento = set()

    for evento in eventos_guardados:
        if evento.ingreso_id:
            ingresos_con_evento_por_tipo.setdefault(evento.tipo, set()).add(evento.ingreso_id)
        if evento.salida_id:
            salidas_con_evento.add(evento.salida_id)
        if evento.abono_id:
            abonos_con_evento.add(evento.abono_id)

        eventos.append({
            'momento': evento.momento,
            'texto': evento.texto,
            'tipo': evento.tipo,
            'codigo': evento.codigo,
        })

    ingresos_con_evento = set()
    for tipos in ingresos_con_evento_por_tipo.values():
        ingresos_con_evento.update(tipos)

    salidas = (
        SalidaEquipo.objects
        .select_related('ingreso', 'ingreso__cliente', 'tecnico_reparo', 'registrado_por')
        .filter(creado__date=dia)
        .filter(Q(tecnico_reparo=user) | Q(registrado_por=user))
        .exclude(pk__in=salidas_con_evento)
        .order_by('creado', 'pk')
    )
    ingresos_con_salida = set()
    for salida in salidas:
        ingresos_con_salida.add(salida.ingreso_id)
        eventos.append({
            'momento': salida.creado,
            'texto': _texto_salida_bitacora(salida),
            'tipo': 'salida',
            'codigo': salida.ingreso.codigo_equipo,
        })

    ingresos = (
        IngresoEquipo.objects
        .select_related('cliente', 'tecnico_encargado', 'registrado_por')
        .filter(creado__date=dia)
        .filter(Q(registrado_por=user) | Q(tecnico_encargado=user))
        .exclude(pk__in=ingresos_con_salida)
        .exclude(pk__in=ingresos_con_evento)
        .order_by('creado', 'pk')
    )
    for ingreso in ingresos:
        equipo = _equipo_bitacora(ingreso)
        if ingreso.sede == 'ventas':
            texto = f'Venta de producto registrada: {equipo} #{ingreso.codigo_equipo}.'
        elif ingreso.registrado_por_id == user.id:
            texto = f'Recepción y registro de {equipo} #{ingreso.codigo_equipo} para {ingreso.cliente.nombres}.'
        else:
            texto = f'Equipo asignado para revisión: {equipo} #{ingreso.codigo_equipo}.'
        eventos.append({
            'momento': ingreso.creado,
            'texto': texto,
            'tipo': 'ingreso',
            'codigo': ingreso.codigo_equipo,
        })

    reportes = (
        IngresoEquipo.objects
        .select_related('cliente')
        .filter(reporte_por=user, reporte_actualizado__date=dia)
        .exclude(pk__in=ingresos_con_salida)
        .exclude(pk__in=ingresos_con_evento_por_tipo.get('reporte', set()))
        .order_by('reporte_actualizado', 'pk')
    )
    for ingreso in reportes:
        reporte = _texto_limpio_bitacora(ingreso.reporte_tecnico)
        if not reporte:
            continue
        eventos.append({
            'momento': ingreso.reporte_actualizado,
            'texto': f'Actualización de reporte técnico en {_equipo_bitacora(ingreso)} #{ingreso.codigo_equipo}: {reporte}.',
            'tipo': 'reporte',
            'codigo': ingreso.codigo_equipo,
        })

    reportes_valor = (
        IngresoEquipo.objects
        .select_related('cliente')
        .filter(valor_pendiente_reporte_por=user, valor_pendiente_reporte_actualizado__date=dia)
        .exclude(pk__in=ingresos_con_evento_por_tipo.get('valor_pendiente', set()))
        .order_by('valor_pendiente_reporte_actualizado', 'pk')
    )
    for ingreso in reportes_valor:
        motivo = _texto_limpio_bitacora(ingreso.valor_pendiente_reporte)
        if not motivo:
            continue
        eventos.append({
            'momento': ingreso.valor_pendiente_reporte_actualizado,
            'texto': f'Reporte de valor acordado pendiente en #{ingreso.codigo_equipo}: {motivo}.',
            'tipo': 'valor_pendiente',
            'codigo': ingreso.codigo_equipo,
        })

    abonos = (
        Abono.objects
        .select_related('ingreso', 'ingreso__cliente')
        .filter(registrado_por=user, creado__date=dia)
        .exclude(pk__in=abonos_con_evento)
        .order_by('creado', 'pk')
    )
    for abono in abonos:
        eventos.append({
            'momento': abono.creado,
            'texto': f'Registro de abono {abono.numero_recibo} por ${abono.monto:.2f} en #{abono.ingreso.codigo_equipo}.',
            'tipo': 'abono',
            'codigo': abono.ingreso.codigo_equipo,
        })

    eventos.sort(key=lambda e: (e['momento'], e['texto']))
    return eventos


def _construir_bitacora_usuario(user, dia=None):
    dia = dia or timezone.localdate()
    eventos = _eventos_bitacora_usuario(user, dia=dia)
    fecha_txt = dia.strftime('%d/%m/%Y')
    nombre = nombre_corto_usuario(user)
    encabezado = '\n'.join(['Reporte del día', f'Técnico: {nombre}', f'Fecha: {fecha_txt}'])

    if not eventos:
        return {
            'fecha': fecha_txt,
            'total': 0,
            'tiene_datos': False,
            'encabezado': encabezado,
            'detalle': '',
            'texto': encabezado,
            'eventos': [],
        }

    lineas = []
    eventos_json = []
    for evento in eventos:
        hora_inicio = _hora_bitacora(evento['momento'])
        periodo_inicio = _periodo_bitacora(evento['momento'])
        lineas.append(_linea_bitacora_para_copiar(evento))
        eventos_json.append({
            'hora_inicio': hora_inicio,
            'periodo_inicio': periodo_inicio,
            'texto': evento['texto'],
            'tipo': evento['tipo'],
            'codigo': evento['codigo'],
        })

    detalle = '\n\n'.join(lineas)
    return {
        'fecha': fecha_txt,
        'total': len(eventos),
        'tiene_datos': True,
        'encabezado': encabezado,
        'detalle': detalle,
        'texto': f'{encabezado}\n\n{detalle}',
        'eventos': eventos_json,
    }


def puntaje_tecnico(user):
    """
    Puntos acumulados del técnico y su nivel (Mi perfil, Comunidad, panel de
    admin y la tarjeta del ranking).

    IMPORTANTE (regla del negocio): los puntos salen SOLO de las SALIDAS que
    el técnico reparó (campo `tecnico_reparo`) y de sus ventas de producto,
    NO de los ingresos. Excepción: la garantía (−4) se le resta al técnico que
    reparó el equipo original (SalidaEquipo.tecnico_puntos). Valores en gamificacion.PUNTOS_POR_ESTADO_SALIDA:
    reparado +3, cliente no quiso reparar +1, no se pudo reparar −1,
    garantía −4, venta de producto +1, equipo reacondicionado +3 (al técnico
    elegido en la ventana «Reacondicionar»); el resto 0 (en Revisión decide la
    subcategoría: gamificacion.estado_para_puntos). Además, los puntos que el
    administrador sumó o restó a mano en «Puntajes» (AjustePuntaje). Si el
    perfil se reinició, solo cuenta lo registrado desde esa fecha.
    """
    fecha_reinicio = None
    if hasattr(user, 'actividad') and user.actividad.fecha_reinicio_perfil:
        fecha_reinicio = user.actividad.fecha_reinicio_perfil

    # Las garantías se le restan al técnico del equipo original.
    salidas_qs = SalidaEquipo.objects.filter(SalidaEquipo.filtro_puntos_de(user))
    ventas_producto_qs = IngresoEquipo.objects.filter(
        sede='ventas',
        tecnico_encargado=user,
    )
    reacondicionados_qs = IngresoEquipo.objects.filter(
        tecnico_reacondicionado=user,
        fecha_reacondicionado__isnull=False,
    )
    ajustes_qs = AjustePuntaje.objects.filter(tecnico=user)
    if fecha_reinicio:
        salidas_qs = salidas_qs.filter(creado__gte=fecha_reinicio)
        ventas_producto_qs = ventas_producto_qs.filter(creado__gte=fecha_reinicio)
        reacondicionados_qs = reacondicionados_qs.filter(fecha_reacondicionado__gte=fecha_reinicio)
        ajustes_qs = ajustes_qs.filter(creado__gte=fecha_reinicio)

    conteo = {}
    for fila in salidas_qs.values('estado_reparacion', 'subestado_revision').annotate(cantidad=Count('id')):
        estado = estado_para_puntos(fila['estado_reparacion'], fila['subestado_revision'])
        conteo[estado] = conteo.get(estado, 0) + fila['cantidad']
    ventas_producto = ventas_producto_qs.count()
    reacondicionados = reacondicionados_qs.count()
    ajustes = list(ajustes_qs.only('tipo', 'puntos', 'cuenta_como_reparado'))
    ajuste_manual = sum(ajuste.puntos_con_signo for ajuste in ajustes)
    # Reacondicionados y ajustes marcados como equipo reparado cuentan como
    # equipos reparados (sus puntos ya están en reacondicionados / ajuste_manual).
    reparados_extra = _reparados_extra(reacondicionados, ajustes)
    total = calcular_puntaje_perfil(conteo, ventas_producto, reacondicionados, ajuste_manual)
    return {
        'fecha_reinicio': fecha_reinicio,
        'conteo': conteo,
        'ventas_producto': ventas_producto,
        'reacondicionados': reacondicionados,
        'ajuste_manual': ajuste_manual,
        'reparados_extra': reparados_extra,
        'salidas_buenas': sum(conteo.get(estado, 0) for estado in SALIDA_PUNTOS_POSITIVOS) + reparados_extra,
        'salidas_malas': sum(conteo.get(estado, 0) for estado in SALIDA_PUNTOS_NEGATIVOS),
        'total': total,
        **nivel_por_puntos(total),
    }


def datos_perfil(user, incluir_privado=False):
    """Estadísticas compartidas; correo y bitácora solo para el propietario."""

    if es_asesor(user) and not es_tecnico(user) and not user.is_superuser:
        actividad, _ = UsuarioActividad.objects.get_or_create(user=user)
        color = actividad.perfil_color_asesor
        if color not in COLORES_PERFIL_ASESOR:
            color = '#0d47a1'

        return {
            'username': user.username,
            'nombre': user.first_name or user.username,
            'email': (user.email or '') if incluir_privado else '',
            'tipo_perfil': 'asesor',
            'rol': 'Asesor registrado',
            'nivel': 'Asesor registrado',
            'color': color,
            'colores_disponibles': COLORES_PERFIL_ASESOR,
            'ingresos': 0,
            'salidas_buenas': 0,
            'salidas_producto': 0,
            'salidas_malas': 0,
            'total': 0,
            'proximo': None,
            'bitacora_total': construir_bitacora_usuario(user)['total'] if incluir_privado else 0,
        }
    
    puntaje = puntaje_tecnico(user)
    ingresos_qs = IngresoEquipo.objects.filter(registrado_por=user)
    if puntaje['fecha_reinicio']:
        ingresos_qs = ingresos_qs.filter(creado__gte=puntaje['fecha_reinicio'])
    # Ingresos registrados por el usuario (solo informativo, no suma nivel)
    ingresos_count = ingresos_qs.count()
    salidas_buenas = puntaje['salidas_buenas']
    salidas_producto = puntaje['ventas_producto']
    salidas_malas = puntaje['salidas_malas']
    total_operaciones = puntaje['total']
    nivel = puntaje['nivel']
    color = puntaje['color']
    proximo = puntaje['proximo']

    return {
        'username': user.username,
        'nombre': user.first_name or user.username,
        'email': (user.email or '') if incluir_privado else '',
        'tipo_perfil': 'tecnico',
        'ingresos': ingresos_count,
        'salidas_buenas': salidas_buenas,
        'salidas_producto': salidas_producto,
        'salidas_malas': salidas_malas,
        'total': total_operaciones,
        'nivel': nivel,
        'color': color,
        'proximo': proximo,
        'bitacora_total': construir_bitacora_usuario(user)['total'] if incluir_privado else 0,
    }


@login_required
@require_GET
def api_perfil(request):
    return JsonResponse(datos_perfil(request.user, incluir_privado=True))


@login_required
@require_GET
def api_bitacora_hoy(request):
    return JsonResponse(construir_bitacora_usuario(request.user))


@login_required
@require_POST
def api_perfil_color(request):
    user = request.user
    if not (es_asesor(user) and not es_tecnico(user) and not user.is_superuser):
        return JsonResponse({'ok': False, 'error': 'No autorizado.'}, status=403)

    try:
        payload = json.loads(request.body.decode('utf-8') or '{}')
    except json.JSONDecodeError:
        payload = {}

    if not isinstance(payload, dict) or not isinstance(payload.get('color'), str):
        return JsonResponse({'ok': False, 'error': 'Color no válido.'}, status=400)
    color = payload['color'].strip()
    if color not in COLORES_PERFIL_ASESOR:
        return JsonResponse({'ok': False, 'error': 'Color no permitido.'}, status=400)

    actividad, _ = UsuarioActividad.objects.get_or_create(user=user)
    actividad.perfil_color_asesor = color
    actividad.save(update_fields=['perfil_color_asesor'])
    return JsonResponse({'ok': True, 'color': color})
