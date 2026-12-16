"""
Seguimiento de pago: hoja semanal con lo que se cobró de equipos y productos.

- La hoja va de lunes 00:00 a domingo 23:59, hora de Ecuador. El lunes a las
  00:00 empieza una hoja nueva y las semanas anteriores quedan como pestañas.
- Cada pago cuenta en la semana de su fecha, igual que en el Registro
  Administrativo: anticipo y diagnóstico inmediato (fecha de ingreso o de la
  venta), abonos (fecha del abono) y el pago al finalizar (fecha de finalización).
- Tres vistas: «equipo» (equipos del taller de Guayaquil y Quito), «producto»
  (ventas de producto) y «total», que junta las dos en una sola hoja; así el
  total siempre es la suma exacta de equipos + productos.
- La sede (Guayaquil o Quito) filtra las tres vistas. Una venta no tiene sede
  propia: es de la sede de la bodega de donde salieron sus productos. Las
  ventas sin productos de inventario o con productos de las dos sedes solo
  aparecen con «Todas».
- No incluye donados ni equipos a comprar, que no son cobros a clientes.
- Una fila por equipo o venta, con sus pagos de la semana y el saldo que el
  cliente todavía debe hoy (el mismo de Pagos).
- Los pagos mixtos se separan en sus dos métodos para los totales de arriba.
- Egresos: el saldo disponible de una semana es lo recaudado (Total de
  seguimiento, todas las sedes) menos los egresos con fecha en esa semana. Un
  egreso registrado desde aquí lleva una fecha de la hoja abierta y no puede
  pasar de ese saldo.
- En «Total de seguimiento», junto al total de la semana van sus egresos y el
  total neto (ingresos − egresos), con los mismos filtros de sede y forma de
  pago de la hoja (ver egresos_y_neto).
"""
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal

from django.db.models import Exists, OuterRef, Prefetch, Q
from django.urls import reverse
from django.utils import timezone

from .models import SEDES_EQUIPOS, Abono, Egreso, IngresoEquipo, SalidaEquipo, VentaInventarioItem

CERO = Decimal('0.00')

# Sede con la que se registran las ventas de producto.
SEDE_VENTAS = 'ventas'

# Vistas de la hoja, en el orden en que se muestran. La primera es la de entrada.
TOTAL = 'total'
EQUIPO = 'equipo'
PRODUCTO = 'producto'
TIPOS = (
    (TOTAL, 'Total de seguimiento'),
    (EQUIPO, 'Seguimiento de equipo'),
    (PRODUCTO, 'Seguimiento de producto'),
)

# Estados administrativos: no son cobros a clientes.
ESTADOS_SIN_COBRO = ('donado', 'equipo_a_comprar')

# Tarjetas del resumen, en el orden en que se muestran.
METODOS_RESUMEN = (
    ('transferencia', 'Transferencia bancaria'),
    ('efectivo', 'Efectivo'),
    ('tarjeta', 'Tarjeta de crédito / Payphone'),
)
OTROS = 'otros'

# Filtro «Forma de pago» de la hoja y del Excel.
FORMAS_PAGO = (
    ('', 'Todas'),
    ('efectivo', 'Efectivo'),
    ('transferencia', 'Transferencia'),
    ('tarjeta', 'Tarjeta / Payphone'),
)

BANCOS = dict(IngresoEquipo.BANCOS)
TARJETAS_APPS = dict(IngresoEquipo.TARJETAS_APPS)
METODOS = {**dict(SalidaEquipo.METODOS_PAGO_FINAL), **dict(Abono.METODOS_PAGO)}

DIAS = ('lun', 'mar', 'mié', 'jue', 'vie', 'sáb', 'dom')
DIAS_LARGOS = ('lunes', 'martes', 'miércoles', 'jueves', 'viernes', 'sábado', 'domingo')
MESES = (
    'enero', 'febrero', 'marzo', 'abril', 'mayo', 'junio', 'julio',
    'agosto', 'septiembre', 'octubre', 'noviembre', 'diciembre',
)


def inicio_semana(dia):
    """Lunes de la semana de `dia`: ahí empieza su hoja."""
    return dia - timedelta(days=dia.weekday())


def fin_semana(lunes):
    # La última semana del calendario termina antes del domingo.
    if (date.max - lunes).days < 6:
        return date.max
    return lunes + timedelta(days=6)


def etiqueta_semana(lunes):
    """«12 – 18 oct», «28 sep – 4 oct» o «29 dic 2025 – 4 ene 2026»."""
    domingo = fin_semana(lunes)
    if lunes.year != domingo.year:
        return (
            f'{lunes.day} {MESES[lunes.month - 1][:3]} {lunes.year} – '
            f'{domingo.day} {MESES[domingo.month - 1][:3]} {domingo.year}'
        )
    if lunes.month != domingo.month:
        return f'{lunes.day} {MESES[lunes.month - 1][:3]} – {domingo.day} {MESES[domingo.month - 1][:3]}'
    return f'{lunes.day} – {domingo.day} {MESES[domingo.month - 1][:3]}'


def titulo_semana(lunes):
    """«del lunes 12 al domingo 18 de octubre de 2026»."""
    domingo = fin_semana(lunes)
    final = f'domingo {domingo.day} de {MESES[domingo.month - 1]} de {domingo.year}'
    if lunes.year != domingo.year:
        return f'del lunes {lunes.day} de {MESES[lunes.month - 1]} de {lunes.year} al {final}'
    if lunes.month != domingo.month:
        return f'del lunes {lunes.day} de {MESES[lunes.month - 1]} al {final}'
    return f'del lunes {lunes.day} al {final}'


def fecha_larga(dia):
    """«lunes 19 de octubre»."""
    return f'{DIAS_LARGOS[dia.weekday()]} {dia.day} de {MESES[dia.month - 1]}'


def nombre_usuario(user):
    if not user:
        return ''
    return user.get_full_name() or user.username


def _plural(cantidad, palabra):
    return f'{cantidad} {palabra}{"" if cantidad == 1 else "s"}'


def texto_cantidades(tipo, equipos, ventas, pagos=None):
    """«7 equipos · 3 ventas · 10 pagos», solo con lo que muestra la vista."""
    partes = []
    if tipo != PRODUCTO:
        partes.append(_plural(equipos, 'equipo'))
    if tipo != EQUIPO:
        partes.append(_plural(ventas, 'venta'))
    if pagos is not None:
        partes.append(_plural(pagos, 'pago'))
    return ' · '.join(partes)


def _filtro_ventas(sede=''):
    """Ventas de producto; con `sede`, solo las que salieron de su bodega.

    Una venta es de una sede cuando todos sus productos de inventario son de
    esa sede. Sin productos, o con productos de las dos sedes, no es de ninguna.
    """
    filtro = Q(sede=SEDE_VENTAS)
    if not sede:
        return filtro
    productos = VentaInventarioItem.objects.filter(venta=OuterRef('pk'))
    return (
        filtro
        & Q(Exists(productos.filter(inventario_item__sede=sede)))
        & ~Q(Exists(productos.exclude(inventario_item__sede=sede)))
    )


def ingresos_de_seguimiento(sede='', tipo=EQUIPO):
    """Registros que cuentan en el seguimiento.

    `tipo` elige equipos del taller, ventas de producto o los dos (total).
    `sede` (Guayaquil o Quito) filtra equipos por su sede y ventas por la bodega
    de sus productos.
    """
    filtro = Q()
    if tipo != PRODUCTO:
        filtro |= Q(sede=sede) if sede else Q(sede__in=SEDES_EQUIPOS)
    if tipo != EQUIPO:
        filtro |= _filtro_ventas(sede)
    return IngresoEquipo.objects.filter(filtro).exclude(estado__in=ESTADOS_SIN_COBRO)


# ─────────────────────────────────────────────────────────
# Partes de un pago (método, detalle y monto)
# ─────────────────────────────────────────────────────────

def _parte(metodo, monto, banco='', banco_otro='', tarjeta_app=''):
    """Una parte de un pago.

    `etiqueta` es lo que se lee en la tabla y `detalle` agrupa dentro de su
    tarjeta de arriba (el banco de la transferencia o la app de la tarjeta).
    """
    if metodo == 'transferencia':
        if banco == 'otro':
            banco_txt = (banco_otro or '').strip() or BANCOS['otro']
        else:
            banco_txt = BANCOS.get(banco, '')
        etiqueta = f'Transferencia · {banco_txt}' if banco_txt else 'Transferencia'
        return {'metodo': 'transferencia', 'etiqueta': etiqueta, 'detalle': banco_txt or 'Sin banco', 'monto': monto}
    if metodo == 'efectivo':
        return {'metodo': 'efectivo', 'etiqueta': 'Efectivo', 'detalle': '', 'monto': monto}
    if metodo == 'tarjeta':
        app = TARJETAS_APPS.get(tarjeta_app, '')
        etiqueta = f'Tarjeta · {app}' if app else 'Tarjeta de crédito / débito'
        return {'metodo': 'tarjeta', 'etiqueta': etiqueta, 'detalle': app or 'Tarjeta', 'monto': monto}
    nombre = METODOS.get(metodo) or 'Sin método'
    return {'metodo': OTROS, 'etiqueta': nombre, 'detalle': nombre, 'monto': monto}


def _partes(total, metodo, banco='', banco_otro='', tarjeta_app='', mixto=()):
    """Partes de un pago; el mixto se separa en sus dos métodos.

    `mixto` son las tuplas (monto, método, banco) de cada parte. Si las partes
    no suman el total, el pago se cuenta entero en «Otros» para que las
    tarjetas de arriba sigan sumando el total de la semana.
    """
    if metodo != 'mixto':
        return [_parte(metodo, total, banco, banco_otro, tarjeta_app)]
    partes = [_parte(m, monto, b) for monto, m, b in mixto if monto]
    if partes and sum((p['monto'] for p in partes), CERO) == total:
        return partes
    return [{'metodo': OTROS, 'etiqueta': 'Pago mixto', 'detalle': 'Pago mixto', 'monto': total}]


def _partes_diagnostico(ingreso):
    return _partes(
        ingreso.valor_diagnostico, ingreso.diagnostico_metodo,
        ingreso.diagnostico_banco, ingreso.diagnostico_banco_otro, ingreso.diagnostico_tarjeta_app,
        mixto=(
            (ingreso.diagnostico_monto_1, ingreso.diagnostico_metodo_1, ingreso.diagnostico_banco_1),
            (ingreso.diagnostico_monto_2, ingreso.diagnostico_metodo_2, ingreso.diagnostico_banco_2),
        ),
    )


def _partes_anticipo(ingreso):
    return _partes(
        ingreso.abono_anticipo, ingreso.anticipo_metodo,
        ingreso.anticipo_banco, ingreso.anticipo_banco_otro, ingreso.anticipo_tarjeta_app,
        mixto=(
            (ingreso.anticipo_monto_1, ingreso.anticipo_metodo_1, ingreso.anticipo_banco_1),
            (ingreso.anticipo_monto_2, ingreso.anticipo_metodo_2, ingreso.anticipo_banco_2),
        ),
    )


def _partes_domicilio(ingreso):
    """Pago del domicilio de una venta, cobrado al registrarla con su propio método."""
    return _partes(
        ingreso.domicilio_cobrado, ingreso.domicilio_metodo,
        ingreso.domicilio_banco, ingreso.domicilio_banco_otro, ingreso.domicilio_tarjeta_app,
        mixto=(
            (ingreso.domicilio_monto_1, ingreso.domicilio_metodo_1, ingreso.domicilio_banco_1),
            (ingreso.domicilio_monto_2, ingreso.domicilio_metodo_2, ingreso.domicilio_banco_2),
        ),
    )


def _partes_salida(salida):
    return _partes(
        salida.valor_final_cobrado, salida.metodo_pago_final,
        salida.banco, salida.banco_otro, salida.tarjeta_app,
        mixto=(
            (salida.monto_1, salida.metodo_1, salida.banco_1),
            (salida.monto_2, salida.metodo_2, salida.banco_2),
        ),
    )


# ─────────────────────────────────────────────────────────
# Pagos de un equipo dentro de la semana
# ─────────────────────────────────────────────────────────

def _cobro(concepto, fecha, creado, monto, partes, recibo=''):
    momento = timezone.localtime(creado) if creado else None
    return {
        'concepto': concepto,
        'fecha': fecha,
        'dia': f'{DIAS[fecha.weekday()]} {fecha:%d/%m}',
        # La hora solo cuando el registro se hizo el mismo día del pago.
        'hora': momento if momento and momento.date() == fecha else None,
        'orden': (fecha, momento.timestamp() if momento else 0.0),
        'monto': monto,
        'partes': partes,
        'recibo': recibo or '',
    }


def _concepto_anticipo(ingreso):
    """Pago inicial: «Anticipo» en equipos; en ventas, como lo llama Pagos."""
    if ingreso.sede != SEDE_VENTAS:
        return 'Anticipo'
    valor = ingreso.valor_acordado or CERO
    # Venta por abonos: nació con un pago menor al total o ya tiene abonos.
    if ingreso.abonos.all() or (valor > 0 and ingreso.abono_anticipo < valor):
        return 'Abono inicial'
    return 'Pago de venta'


def _cobros_del_equipo(ingreso, lunes, domingo):
    """Pagos del equipo con fecha dentro de la semana, del más antiguo al más nuevo."""
    cobros = []
    if lunes <= ingreso.fecha_ingreso <= domingo:
        if ingreso.diagnostico_inmediato == 'si' and (ingreso.valor_diagnostico or CERO) > 0:
            cobros.append(_cobro(
                'Diagnóstico', ingreso.fecha_ingreso, ingreso.creado, ingreso.valor_diagnostico,
                _partes_diagnostico(ingreso),
            ))
        if (ingreso.abono_anticipo or CERO) > 0:
            cobros.append(_cobro(
                _concepto_anticipo(ingreso), ingreso.fecha_ingreso, ingreso.creado, ingreso.abono_anticipo,
                _partes_anticipo(ingreso),
            ))
        if (ingreso.domicilio_cobrado or CERO) > 0:
            cobros.append(_cobro(
                'Domicilio', ingreso.fecha_ingreso, ingreso.creado, ingreso.domicilio_cobrado,
                _partes_domicilio(ingreso),
            ))
    for abono in ingreso.abonos.all():
        if lunes <= abono.fecha <= domingo and abono.monto > 0:
            cobros.append(_cobro(
                'Abono', abono.fecha, abono.creado, abono.monto,
                _partes(abono.monto, abono.metodo, abono.banco, abono.banco_otro, abono.tarjeta_app),
                abono.numero_recibo,
            ))
    salida = getattr(ingreso, 'salida', None)
    if (
        salida is not None
        and (salida.valor_final_cobrado or CERO) > 0
        and lunes <= salida.fecha_salida <= domingo
    ):
        cobros.append(_cobro(
            'Pago al finalizar', salida.fecha_salida, salida.creado, salida.valor_final_cobrado,
            _partes_salida(salida), salida.numero_recibo,
        ))
    cobros.sort(key=lambda cobro: cobro['orden'])
    return cobros


def _saldo(ingreso):
    """(estado, monto) de lo que el cliente todavía debe hoy, como en Pagos."""
    if ingreso.estado == 'cortesia' and not ingreso.valor_domicilio_aplicable:
        return 'cortesia', CERO
    if ingreso.valor_acordado is None and not ingreso.reparacion_cancelada:
        # Sin valor acordado todavía no se sabe cuánto debe.
        return 'sin_valor', CERO
    saldo = ingreso.diferencia
    return ('debe' if saldo > 0 else 'pagado'), saldo


def _tecnicos(ingreso, salida):
    """El técnico que reparó (si ya se finalizó) y el asignado al ingreso.

    En una venta, el técnico que la hizo.
    """
    if ingreso.sede == SEDE_VENTAS:
        vendio = ingreso.tecnico_encargado
        return [{'nombre': nombre_usuario(vendio), 'rol': 'Vendió'}] if vendio else []
    tecnicos = []
    reparo = salida.tecnico_reparo if salida is not None else None
    if reparo:
        tecnicos.append({'nombre': nombre_usuario(reparo), 'rol': 'Reparó'})
    asignado = ingreso.tecnico_encargado
    if asignado and (reparo is None or asignado.pk != reparo.pk):
        tecnicos.append({'nombre': nombre_usuario(asignado), 'rol': 'Asignado'})
    return tecnicos


def _productos_vendidos(venta):
    """«2 x Tinta Epson, 1 x Cable USB», como en Ventas e Inventario."""
    productos = ', '.join(
        f'{producto.cantidad} x {producto.inventario_item.producto}'
        for producto in venta.productos_inventario.all()
    )
    return productos or (venta.problema_reportado or '').strip()


def _fila(ingreso, cobros):
    salida = getattr(ingreso, 'salida', None)
    saldo_estado, saldo = _saldo(ingreso)
    es_venta = ingreso.sede == SEDE_VENTAS
    if es_venta:
        tipo_equipo = 'Venta de producto'
        equipo = _productos_vendidos(ingreso)
    else:
        tipo_equipo = ingreso.tipo_equipo_display
        equipo = ' '.join(filter(None, [ingreso.marca, ingreso.modelo_serie]))
    return {
        'pk': ingreso.pk,
        'es_venta': es_venta,
        'codigo': ingreso.codigo_equipo,
        'tipo_equipo': tipo_equipo,
        'equipo': equipo,
        'cliente': ingreso.cliente.nombres,
        'cedula': ingreso.cliente.cedula,
        'cobros': cobros,
        'monto': sum((cobro['monto'] for cobro in cobros), CERO),
        'saldo_estado': saldo_estado,
        'saldo': saldo,
        # Si pagó de más, el saldo queda a su favor.
        'a_favor': -saldo if saldo < 0 else CERO,
        'bodegaje': ingreso.bodegaje_pendiente if saldo_estado != 'cortesia' else CERO,
        'fecha_ingreso': ingreso.fecha_ingreso,
        'registra': nombre_usuario(ingreso.registrado_por),
        'registrado_en': timezone.localtime(ingreso.creado) if ingreso.creado else None,
        'tecnicos': _tecnicos(ingreso, salida),
        'url_pagos': reverse('econotec:ingreso_abonos', args=[ingreso.pk]),
    }


# ─────────────────────────────────────────────────────────
# Hoja de una semana
# ─────────────────────────────────────────────────────────

def _pago_de_tarjeta(fila, cobro, parte):
    return {
        'orden': cobro['orden'],
        'fecha': cobro['fecha'],
        'dia': cobro['dia'],
        'codigo': fila['codigo'],
        'cliente': fila['cliente'],
        'es_venta': fila['es_venta'],
        'concepto': cobro['concepto'],
        'forma': parte['etiqueta'],
        'mixto': len(cobro['partes']) > 1,
        'monto': parte['monto'],
        'url': fila['url_pagos'],
    }


def _resumen_metodos(filas):
    """Tarjetas de arriba: Transferencia, Efectivo, Tarjeta/Payphone y, si hay, Otros."""
    tarjetas = {
        clave: {'clave': clave, 'nombre': nombre, 'monto': CERO, 'pagos': 0, 'detalle': defaultdict(Decimal)}
        for clave, nombre in (*METODOS_RESUMEN, (OTROS, 'Otros métodos'))
    }
    for tarjeta in tarjetas.values():
        # Cada pago (o parte de un mixto) de la tarjeta, para verlo al hacer clic.
        tarjeta['lista'] = []
    for fila in filas:
        for cobro in fila['cobros']:
            for parte in cobro['partes']:
                tarjeta = tarjetas.get(parte['metodo'], tarjetas[OTROS])
                tarjeta['monto'] += parte['monto']
                tarjeta['pagos'] += 1
                if parte['detalle']:
                    tarjeta['detalle'][parte['detalle']] += parte['monto']
                tarjeta['lista'].append(_pago_de_tarjeta(fila, cobro, parte))
    resumen = [tarjetas[clave] for clave, _ in METODOS_RESUMEN]
    if tarjetas[OTROS]['pagos']:
        resumen.append(tarjetas[OTROS])
    for tarjeta in resumen:
        tarjeta['detalle'] = sorted(tarjeta['detalle'].items(), key=lambda item: (-item[1], item[0]))
        tarjeta['lista'].sort(key=lambda pago: pago['orden'])
    return resumen


def _solo_forma_de_pago(cobros, forma_pago):
    """Deja solo lo pagado con `forma_pago`; de un pago mixto, solo su parte."""
    filtrados = []
    for cobro in cobros:
        partes = [parte for parte in cobro['partes'] if parte['metodo'] == forma_pago]
        if partes:
            filtrados.append({
                **cobro,
                'partes': partes,
                'monto': sum((parte['monto'] for parte in partes), CERO),
            })
    return filtrados


def hoja_semana(lunes, sede='', tipo=EQUIPO, forma_pago=''):
    """Filas y totales por método de la semana que empieza en `lunes`.

    Con `forma_pago` (efectivo, transferencia o tarjeta) solo quedan los pagos
    hechos con ese método, y los totales son solo de esos pagos.
    """
    if forma_pago not in dict(FORMAS_PAGO):
        forma_pago = ''
    domingo = fin_semana(lunes)
    base = ingresos_de_seguimiento(sede, tipo)

    ids = set(
        base.filter(fecha_ingreso__range=(lunes, domingo))
        .filter(
            Q(abono_anticipo__gt=0)
            | Q(domicilio_cobrado__gt=0)
            | Q(diagnostico_inmediato='si', valor_diagnostico__gt=0)
        )
        .values_list('pk', flat=True)
    )
    ids.update(
        Abono.objects.filter(ingreso__in=base, fecha__range=(lunes, domingo), monto__gt=0)
        .values_list('ingreso_id', flat=True)
    )
    ids.update(
        SalidaEquipo.objects.filter(
            ingreso__in=base, fecha_salida__range=(lunes, domingo), valor_final_cobrado__gt=0,
        ).values_list('ingreso_id', flat=True)
    )

    ingresos = (
        IngresoEquipo.objects.filter(pk__in=ids)
        .select_related('cliente', 'registrado_por', 'tecnico_encargado', 'salida', 'salida__tecnico_reparo')
        .prefetch_related(
            Prefetch('abonos', queryset=Abono.objects.order_by('fecha', 'creado', 'pk')),
            Prefetch(
                'productos_inventario',
                queryset=VentaInventarioItem.objects.select_related('inventario_item'),
            ),
        )
    )
    filas = []
    for ingreso in ingresos:
        cobros = _cobros_del_equipo(ingreso, lunes, domingo)
        if forma_pago:
            cobros = _solo_forma_de_pago(cobros, forma_pago)
        if cobros:
            filas.append(_fila(ingreso, cobros))
    filas.sort(key=lambda fila: (*fila['cobros'][0]['orden'], fila['pk']))
    for numero, fila in enumerate(filas, 1):
        fila['numero'] = numero
    filas_equipos = [fila for fila in filas if not fila['es_venta']]
    filas_ventas = [fila for fila in filas if fila['es_venta']]

    return {
        'lunes': lunes,
        'domingo': domingo,
        'filas': filas,
        'total': sum((fila['monto'] for fila in filas), CERO),
        'cantidad': len(filas),
        'pagos': sum(len(fila['cobros']) for fila in filas),
        'saldo_total': sum((fila['saldo'] for fila in filas if fila['saldo_estado'] == 'debe'), CERO),
        'metodos': _resumen_metodos(filas),
        # Desglose para la vista total: equipos + productos = total.
        'cantidad_equipos': len(filas_equipos),
        'cantidad_ventas': len(filas_ventas),
        'total_equipos': sum((fila['monto'] for fila in filas_equipos), CERO),
        'total_ventas': sum((fila['monto'] for fila in filas_ventas), CERO),
    }


# ─────────────────────────────────────────────────────────
# Pestañas: una hoja por semana
# ─────────────────────────────────────────────────────────

def totales_por_semana(sede='', tipo=EQUIPO):
    """{lunes: {'cantidad', 'equipos', 'ventas', 'total'}} de todas las semanas.

    `cantidad` son los registros con pagos (equipos + ventas). Usa las mismas
    reglas que `hoja_semana`, así el total de cada pestaña es el mismo que se
    ve al abrirla.
    """
    semanas = defaultdict(lambda: {'equipos': set(), 'ventas': set(), 'total': CERO})
    # Se llena en el primer recorrido, antes de sumar abonos y salidas.
    ventas = set()

    def sumar(ingreso_id, fecha, monto):
        if fecha and monto and monto > 0:
            semana = semanas[inicio_semana(fecha)]
            semana['ventas' if ingreso_id in ventas else 'equipos'].add(ingreso_id)
            semana['total'] += monto

    base = ingresos_de_seguimiento(sede, tipo)
    for pk, sede_registro, fecha, anticipo, domicilio, inmediato, diagnostico in base.values_list(
        'pk', 'sede', 'fecha_ingreso', 'abono_anticipo', 'domicilio_cobrado',
        'diagnostico_inmediato', 'valor_diagnostico',
    ):
        if sede_registro == SEDE_VENTAS:
            ventas.add(pk)
        sumar(pk, fecha, anticipo)
        sumar(pk, fecha, domicilio)
        if inmediato == 'si':
            sumar(pk, fecha, diagnostico)
    for ingreso_id, fecha, monto in Abono.objects.filter(ingreso__in=base).values_list(
        'ingreso_id', 'fecha', 'monto',
    ):
        sumar(ingreso_id, fecha, monto)
    for ingreso_id, fecha, monto in SalidaEquipo.objects.filter(
        ingreso__in=base, valor_final_cobrado__gt=0,
    ).values_list('ingreso_id', 'fecha_salida', 'valor_final_cobrado'):
        sumar(ingreso_id, fecha, monto)

    return {
        lunes: {
            'cantidad': len(datos['equipos']) + len(datos['ventas']),
            'equipos': len(datos['equipos']),
            'ventas': len(datos['ventas']),
            'total': datos['total'],
        }
        for lunes, datos in semanas.items()
    }


def cobros_del_periodo(desde, hasta, sede='', tipo=EQUIPO):
    """{'total', 'pagos'} de lo cobrado entre `desde` y `hasta` (incluidos).

    Mismas reglas que `hoja_semana`: cada anticipo, diagnóstico inmediato,
    abono y pago al finalizar cuenta como un pago en la fecha en que se hizo,
    así las cifras cuadran con Seguimiento de pago.
    """
    total = CERO
    pagos = 0
    base = ingresos_de_seguimiento(sede, tipo)
    montos = []
    for anticipo, domicilio, inmediato, diagnostico in base.filter(
        fecha_ingreso__range=(desde, hasta),
    ).values_list('abono_anticipo', 'domicilio_cobrado', 'diagnostico_inmediato', 'valor_diagnostico'):
        montos.append(anticipo)
        montos.append(domicilio)
        if inmediato == 'si':
            montos.append(diagnostico)
    montos.extend(
        Abono.objects.filter(ingreso__in=base, fecha__range=(desde, hasta))
        .values_list('monto', flat=True)
    )
    montos.extend(
        SalidaEquipo.objects.filter(ingreso__in=base, fecha_salida__range=(desde, hasta))
        .values_list('valor_final_cobrado', flat=True)
    )
    for monto in montos:
        if monto and monto > 0:
            total += monto
            pagos += 1
    return {'total': total, 'pagos': pagos}


def cobros_detallados(desde, hasta, sede='', tipo=EQUIPO):
    """Cada pago entre `desde` y `hasta` (incluidos), del más antiguo al más nuevo.

    Mismas reglas que `cobros_del_periodo`, así la lista suma lo mismo que la
    tarjeta: sirve para ver de dónde sale cada valor. Cada fila trae el equipo
    o venta, su oficina, el concepto, la forma de pago y sus partes (un mixto
    se separa en sus dos métodos).
    """
    rango = (desde, hasta)
    ingresos = (
        ingresos_de_seguimiento(sede, tipo)
        .filter(Q(fecha_ingreso__range=rango) | Q(abonos__fecha__range=rango) | Q(salida__fecha_salida__range=rango))
        .distinct()
        .select_related('cliente', 'salida')
        .prefetch_related('abonos')
    )
    filas = []
    for ingreso in ingresos:
        es_venta = ingreso.sede == SEDE_VENTAS
        for cobro in _cobros_del_equipo(ingreso, desde, hasta):
            filas.append({
                'ingreso_pk': ingreso.pk,
                'codigo': ingreso.codigo_equipo,
                'cliente': ingreso.cliente.nombres,
                'es_venta': es_venta,
                'sede': ingreso.sede,
                'oficina': 'Venta de producto' if es_venta else ingreso.get_sede_display(),
                'concepto': cobro['concepto'],
                'fecha': cobro['fecha'],
                'dia': cobro['dia'],
                'hora': cobro['hora'],
                'monto': cobro['monto'],
                'partes': cobro['partes'],
                'metodo': ' + '.join(p['etiqueta'] for p in cobro['partes']),
                'orden': cobro['orden'],
            })
    filas.sort(key=lambda fila: fila['orden'])
    return filas


def totales_por_metodo(filas):
    """{'total', 'pagos', 'efectivo', 'transferencia', 'tarjeta', 'otros'} de unas filas
    de `cobros_detallados`; los mixtos suman cada parte en su método."""
    totales = {'total': CERO, 'pagos': len(filas), 'efectivo': CERO, 'transferencia': CERO, 'tarjeta': CERO, OTROS: CERO}
    for fila in filas:
        totales['total'] += fila['monto']
        for parte in fila['partes']:
            clave = parte['metodo'] if parte['metodo'] in totales else OTROS
            totales[clave] += parte['monto']
    return totales


def pestanas_semanas(totales, actual, seleccionada, tipo=EQUIPO):
    """Una pestaña por semana con pagos (más la actual y la abierta), de la más
    nueva a la más antigua, y las mismas agrupadas por mes para el menú."""
    semanas = dict(totales)
    for lunes in (actual, seleccionada):
        semanas.setdefault(lunes, {'cantidad': 0, 'equipos': 0, 'ventas': 0, 'total': CERO})
    pestanas = [
        {
            'lunes': lunes,
            'iso': lunes.isoformat(),
            'etiqueta': etiqueta_semana(lunes),
            'titulo': titulo_semana(lunes),
            'cantidad': datos['cantidad'],
            'resumen': texto_cantidades(tipo, datos.get('equipos', 0), datos.get('ventas', 0)),
            'total': datos['total'],
            'activa': lunes == seleccionada,
            'actual': lunes == actual,
            'futura': lunes > actual,
        }
        for lunes, datos in sorted(semanas.items(), reverse=True)
    ]
    meses = []
    for pestana in pestanas:
        mes = pestana['lunes'].replace(day=1)
        if not meses or meses[-1]['mes'] != mes:
            meses.append({
                'mes': mes,
                'nombre': f'{MESES[mes.month - 1].capitalize()} {mes.year}',
                'pestanas': [],
            })
        meses[-1]['pestanas'].append(pestana)
    return pestanas, meses


# ─────────────────────────────────────────────────────────
# Egresos: saldo disponible de una semana
# ─────────────────────────────────────────────────────────

def saldo_semana(dia, recaudado=None):
    """Recaudado, egresos y saldo disponible de la semana de `dia`.

    Recaudado es el Total de seguimiento de la semana (equipos y productos de
    todas las sedes). Restan todos los egresos con fecha en esa semana, los
    registrados aquí y los del Registro Administrativo. `recaudado` evita
    recalcular la hoja cuando ya se tiene.
    """
    lunes = inicio_semana(dia)
    domingo = fin_semana(lunes)
    if recaudado is None:
        recaudado = hoja_semana(lunes, tipo=TOTAL)['total']
    egresos = list(
        Egreso.objects.filter(fecha__range=(lunes, domingo))
        .select_related('categoria', 'asesora', 'registrado_por', 'ingreso_repuesto__cliente')
        .order_by('fecha', 'creado', 'pk')
    )
    total_egresos = sum((egreso.monto for egreso in egresos), CERO)
    return {
        'lunes': lunes,
        'domingo': domingo,
        'etiqueta': etiqueta_semana(lunes),
        'titulo': titulo_semana(lunes),
        'recaudado': recaudado,
        'egresos': egresos,
        'total_egresos': total_egresos,
        'disponible': recaudado - total_egresos,
    }


# ─────────────────────────────────────────────────────────
# Egresos y total neto de la hoja (Total de seguimiento)
# ─────────────────────────────────────────────────────────

def monto_egreso_en(egreso, forma_pago=''):
    """Lo que salió del egreso con `forma_pago`; de un mixto, solo esa parte.
    Sin forma de pago, el egreso completo."""
    if not forma_pago:
        return egreso.monto or CERO
    if egreso.metodo == 'mixto':
        partes = ((egreso.monto_1, egreso.metodo_1), (egreso.monto_2, egreso.metodo_2))
        return sum((monto or CERO for monto, metodo in partes if metodo == forma_pago), CERO)
    return (egreso.monto or CERO) if egreso.metodo == forma_pago else CERO


def egresos_y_neto(lunes, ingresos, sede='', forma_pago=''):
    """Egresos de la semana y total neto (ingresos − egresos), con los filtros de la hoja.

    Con sede solo cuentan los egresos de esa oficina (los «General» y los viejos
    sin oficina solo con «Todas»), como en el Arqueo de caja. Con forma de pago
    solo lo que salió con ese método; de un egreso mixto, solo esa parte.
    """
    egresos = Egreso.objects.filter(fecha__range=(lunes, fin_semana(lunes)))
    if sede:
        egresos = egresos.filter(sede=sede)
    if forma_pago:
        egresos = egresos.filter(Q(metodo=forma_pago) | Q(metodo='mixto'))
    egresos = egresos.select_related('categoria', 'asesora', 'registrado_por', 'ingreso_repuesto__cliente')
    lista = [
        {'egreso': egreso, 'monto': monto}
        for egreso, monto in (
            (egreso, monto_egreso_en(egreso, forma_pago))
            for egreso in egresos.order_by('fecha', 'creado', 'pk')
        )
        if monto > 0
    ]
    total = sum((item['monto'] for item in lista), CERO)
    categorias = {}
    for item in lista:
        categoria = item['egreso'].categoria
        grupo = categorias.setdefault(categoria.pk, {
            'nombre': categoria.nombre, 'icono': categoria.icono, 'monto': CERO, 'cantidad': 0,
        })
        grupo['monto'] += item['monto']
        grupo['cantidad'] += 1
    return {
        'ingresos': ingresos,
        'egresos': total,
        'cantidad': len(lista),
        'neto': ingresos - total,
        # Para ver de dónde sale cada cifra al hacer clic en las tarjetas.
        'lista': lista,
        'por_categoria': sorted(categorias.values(), key=lambda g: (-g['monto'], g['nombre'])),
        'egresos_por_metodo': (
            {forma_pago: total} if forma_pago else _egresos_por_metodo(item['egreso'] for item in lista)
        ),
    }


def _egresos_por_metodo(egresos):
    """{método: monto} de unos egresos; de un mixto, cada parte en su método."""
    claves = {clave for clave, _ in METODOS_RESUMEN}
    totales = defaultdict(Decimal)
    for egreso in egresos:
        if egreso.metodo == 'mixto':
            partes = [(egreso.monto_1, egreso.metodo_1), (egreso.monto_2, egreso.metodo_2)]
            partes = [(monto, metodo) for monto, metodo in partes if monto]
            if sum((monto for monto, _ in partes), CERO) != (egreso.monto or CERO):
                partes = [(egreso.monto, OTROS)]
        else:
            partes = [(egreso.monto, egreso.metodo)]
        for monto, metodo in partes:
            totales[metodo if metodo in claves else OTROS] += monto or CERO
    return dict(totales)


def neto_por_metodo(metodos, neto):
    """Filas «ingresos − egresos = neto» por forma de pago (tarjeta Total neto)."""
    egresos = dict(neto['egresos_por_metodo'])
    filas = []
    for tarjeta in metodos:
        salida = egresos.pop(tarjeta['clave'], CERO)
        filas.append({'nombre': tarjeta['nombre'], 'ingresos': tarjeta['monto'], 'egresos': salida,
                      'neto': tarjeta['monto'] - salida})
    nombres = dict((*METODOS_RESUMEN, (OTROS, 'Otros métodos')))
    for clave, salida in egresos.items():
        if salida:
            filas.append({'nombre': nombres.get(clave, clave), 'ingresos': CERO, 'egresos': salida, 'neto': -salida})
    return filas


def total_por_dia(filas):
    """Lo cobrado cada día de la hoja (tarjeta Total de la semana)."""
    dias = {}
    for fila in filas:
        for cobro in fila['cobros']:
            dia = dias.setdefault(cobro['fecha'], {'fecha': cobro['fecha'], 'monto': CERO, 'pagos': 0})
            dia['monto'] += cobro['monto']
            dia['pagos'] += 1
    for dia in dias.values():
        dia['nombre'] = DIAS_LARGOS[dia['fecha'].weekday()]
    return [dias[fecha] for fecha in sorted(dias)]


def pagos_por_metodo(cobros):
    """{'total': [...], 'efectivo': [...], …} de filas de `cobros_detallados` (franja «Hoy»).

    En cada método va solo la parte del pago hecha con él.
    """
    claves = {clave for clave, _ in METODOS_RESUMEN}
    listas = {'total': list(cobros), 'efectivo': [], 'transferencia': [], 'tarjeta': [], OTROS: []}
    for cobro in cobros:
        for parte in cobro['partes']:
            clave = parte['metodo'] if parte['metodo'] in claves else OTROS
            listas[clave].append({**cobro, 'monto': parte['monto'], 'metodo': parte['etiqueta']})
    return listas
