"""
Egresos de producto con equipo: lo que se gastó en repuestos para dejar cada
equipo operativo, de las dos vías (ver repuestos_equipo.py):

- Caja: egresos «Repuestos» para el equipo registrados en Seguimiento de pago
  (ya restan en caja y Egresos; aquí solo se muestran).
- Técnico: el otro repuesto que declaró al finalizar el equipo (genera solo su
  egreso en caja, que no se cuenta aquí como repuesto de caja).

Solo lo ve el administrador. No sale en el PDF del cliente: es un control de
cuánto deja cada equipo una vez restado lo gastado en repuestos. Muestra caja
y técnico por separado y revisa que cuadre con los egresos «Repuestos» de caja;
lo que no cuadra sale como advertencia, con su motivo.
"""
from datetime import date, timedelta
from decimal import Decimal
from html import escape
from io import BytesIO

from django.contrib.auth import get_user_model
from django.db.models import Q
from django.http import HttpResponse
from django.shortcuts import render
from django.utils import timezone

from .models import SEDES, SEDES_EQUIPOS, Egreso, SalidaEquipo
from .permisos import admin_requerido
from .repuestos_equipo import caja_por_ingreso, repuestos_de_salida, total as total_egresos

CERO = Decimal('0.00')

MESES = [
    'Enero', 'Febrero', 'Marzo', 'Abril', 'Mayo', 'Junio', 'Julio',
    'Agosto', 'Septiembre', 'Octubre', 'Noviembre', 'Diciembre',
]

PERIODOS = [
    ('hoy', 'Hoy'),
    ('ayer', 'Ayer'),
    ('semana', 'Esta semana'),
    ('mes', 'Mes'),
    ('rango', 'Rango de fechas'),
]


def _fecha(valor):
    try:
        return date.fromisoformat((valor or '').strip())
    except ValueError:
        return None


def _entero(valor, defecto):
    try:
        return int(valor)
    except (TypeError, ValueError):
        return defecto


def _filtros(request):
    """Periodo, oficina y técnico elegidos (por defecto: el mes actual)."""
    hoy = timezone.localdate()
    periodo = request.GET.get('periodo') or 'mes'
    if periodo not in dict(PERIODOS):
        periodo = 'mes'
    year = _entero(request.GET.get('ano'), hoy.year)
    month = _entero(request.GET.get('mes'), hoy.month)
    if not 1 <= month <= 12 or not 2000 <= year <= 2100:
        year, month = hoy.year, hoy.month

    if periodo == 'hoy':
        desde = hasta = hoy
    elif periodo == 'ayer':
        desde = hasta = hoy - timedelta(days=1)
    elif periodo == 'semana':
        desde, hasta = hoy - timedelta(days=hoy.weekday()), hoy
    elif periodo == 'rango':
        desde = _fecha(request.GET.get('desde')) or hoy.replace(day=1)
        hasta = _fecha(request.GET.get('hasta')) or hoy
        if desde > hasta:
            desde, hasta = hasta, desde
    else:
        desde = date(year, month, 1)
        hasta = (desde + timedelta(days=32)).replace(day=1) - timedelta(days=1)

    sede = request.GET.get('sede') or ''
    if sede not in SEDES_EQUIPOS:
        sede = ''
    tecnico = _entero(request.GET.get('tecnico'), None)
    salida_id = _entero(request.GET.get('salida'), None)
    return {
        'periodo': periodo, 'year': year, 'month': month,
        'desde': desde, 'hasta': hasta, 'sede': sede, 'tecnico': tecnico,
        'salida': salida_id,
    }


def _con_repuestos():
    """Equipos finalizados con repuestos: los que declaró el técnico o los de caja.
    Con caja cuenta aunque el técnico haya marcado «No»."""
    ids = (
        SalidaEquipo.objects.filter(
            Q(uso_repuestos='si')
            | Q(ingreso__egresos_repuesto__categoria__nombre__iexact='repuestos')
        )
        .values('pk')
    )
    return SalidaEquipo.objects.filter(pk__in=ids)


def _base(filtros):
    qs = _con_repuestos()
    if filtros['sede']:
        qs = qs.filter(ingreso__sede=filtros['sede'])
    if filtros['tecnico']:
        qs = qs.filter(tecnico_reparo_id=filtros['tecnico'])
    return qs


def _equipo_texto(ingreso):
    if ingreso.tipo_equipo == 'otro' and ingreso.tipo_equipo_otro:
        tipo = ingreso.tipo_equipo_otro
    else:
        tipo = ingreso.get_tipo_equipo_display()
    return ' · '.join(p for p in (tipo, ingreso.marca, ingreso.modelo_serie) if p)


def _nombre(user):
    if user is None:
        return '—'
    return user.get_full_name() or user.username


def _items_tecnico(salida):
    """Cada repuesto que declaró el técnico con el egreso que generó en caja (None si falta)."""
    egresos = {e.repuesto_adicional_id: e for e in salida.egresos_repuesto_tecnico.all()}
    return [
        {'repuesto': r, 'egreso': egresos.get(r.adicional.pk if r.adicional else None)}
        for r in repuestos_de_salida(salida)
    ]


def _avisos(salida, caja, repuestos_tecnico, items_tecnico):
    """Lo que no cuadra en un equipo, con su motivo."""
    avisos = []
    if caja and salida.uso_repuestos == 'no':
        avisos.append('Caja registró repuestos, pero el técnico marcó «No» al finalizar.')
    if caja and repuestos_tecnico > 0:
        avisos.append('Tiene repuestos de caja y del técnico: revisa que no sea el mismo repuesto registrado dos veces.')
    for item in items_tecnico:
        egreso, costo = item['egreso'], item['repuesto'].costo
        if egreso is None:
            aviso = 'El repuesto del técnico no tiene su egreso en caja.'
        elif egreso.monto != costo:
            aviso = f'El egreso en caja es {_dinero(egreso.monto)} y el técnico declaró {_dinero(costo)}.'
        else:
            continue
        if aviso not in avisos:
            avisos.append(aviso)
    return avisos


def _fila(salida, caja):
    ingreso = salida.ingreso
    valor = ingreso.valor_efectivo_a_cobrar
    repuestos_caja = total_egresos(caja)
    items_tecnico = _items_tecnico(salida)
    repuestos_tecnico = sum((i['repuesto'].costo for i in items_tecnico), CERO)
    repuestos = repuestos_caja + repuestos_tecnico
    return {
        'salida': salida,
        'ingreso': ingreso,
        'equipo': _equipo_texto(ingreso),
        'tecnico': _nombre(salida.tecnico_reparo),
        # Repuestos del técnico (hasta 5), cada uno con su egreso en caja.
        'tecnico_items': items_tecnico,
        'caja': caja,
        'repuestos_caja': repuestos_caja,
        'repuestos_tecnico': repuestos_tecnico,
        # El técnico marcó «No» pero caja registró repuestos para el equipo.
        'tecnico_dijo_no': bool(caja) and salida.uso_repuestos == 'no',
        'valor': valor,
        'repuestos': repuestos,
        'resultado': valor - repuestos,
        'avisos': _avisos(salida, caja, repuestos_tecnico, items_tecnico),
    }


def _filas_de(salidas):
    salidas = list(salidas)
    caja = caja_por_ingreso(s.ingreso_id for s in salidas)
    return [_fila(s, caja.get(s.ingreso_id, [])) for s in salidas]


def _totales(filas):
    valor = sum((f['valor'] for f in filas), CERO)
    repuestos = sum((f['repuestos'] for f in filas), CERO)
    tecnico = [i for f in filas for i in f['tecnico_items']]

    def por_forma(forma):
        return sum((i['repuesto'].costo for i in tecnico if i['repuesto'].forma_pago == forma), CERO)

    return {
        'cantidad': len(filas), 'valor': valor, 'repuestos': repuestos, 'resultado': valor - repuestos,
        'caja': sum((f['repuestos_caja'] for f in filas), CERO),
        'tecnico': sum((f['repuestos_tecnico'] for f in filas), CERO),
        'caja_cantidad': sum(len(f['caja']) for f in filas),
        'caja_equipos': sum(1 for f in filas if f['caja']),
        'tecnico_cantidad': len(tecnico),
        'tecnico_efectivo': por_forma('efectivo'),
        'tecnico_transferencia': por_forma('transferencia'),
        'tecnico_payphone': por_forma('payphone'),
        'equipos_con_aviso': sum(1 for f in filas if f['avisos']),
    }


def _por_asesora(filas):
    """Repuestos que registró caja, agrupados por la asesora que los aplicó."""
    grupos = {}
    for fila in filas:
        for egreso in fila['caja']:
            quien = egreso.asesora or egreso.registrado_por
            grupo = grupos.setdefault(quien.pk if quien else None, {
                'nombre': _nombre(quien), 'items': [], 'total': CERO,
            })
            grupo['items'].append({'egreso': egreso, 'fila': fila})
            grupo['total'] += egreso.monto or CERO
    for grupo in grupos.values():
        grupo['items'].sort(key=lambda i: (i['egreso'].fecha, i['egreso'].pk))
    return sorted(grupos.values(), key=lambda g: (-g['total'], g['nombre']))


def _por_tecnico(filas):
    """Repuestos que declararon los técnicos al finalizar, agrupados por técnico (uno por fila)."""
    grupos = {}
    for fila in filas:
        if not fila['tecnico_items']:
            continue
        tecnico = fila['salida'].tecnico_reparo
        grupo = grupos.setdefault(tecnico.pk if tecnico else None, {
            'nombre': fila['tecnico'], 'items': [], 'total': CERO,
        })
        for item in fila['tecnico_items']:
            grupo['items'].append({**item, 'fila': fila})
            grupo['total'] += item['repuesto'].costo
    for grupo in grupos.values():
        grupo['items'].sort(key=lambda i: (i['fila']['salida'].fecha_salida, i['fila']['salida'].pk, i['repuesto'].orden))
    return sorted(grupos.values(), key=lambda g: (-g['total'], g['nombre']))


def _egresos_repuestos_periodo(filtros):
    """Egresos «Repuestos» de equipos en caja con fecha en el periodo (de caja y del técnico)."""
    qs = (
        Egreso.objects.filter(
            categoria__nombre__iexact='repuestos', ingreso_repuesto__isnull=False,
            fecha__range=(filtros['desde'], filtros['hasta']),
        )
        .select_related('ingreso_repuesto__cliente', 'ingreso_repuesto__salida', 'asesora', 'registrado_por')
        .order_by('fecha', 'pk')
    )
    if filtros['sede']:
        qs = qs.filter(ingreso_repuesto__sede=filtros['sede'])
    if filtros['tecnico']:
        qs = qs.filter(ingreso_repuesto__salida__tecnico_reparo_id=filtros['tecnico'])
    return list(qs)


def _cuadre(filtros, filas, totales):
    """Compara este reporte (por fecha de finalización) con los egresos «Repuestos»
    de caja (por fecha del egreso) del mismo periodo.

    Cada diferencia sale con su motivo y su efecto: la suma de los efectos es
    la diferencia entre los dos totales, así se ve por qué no cuadra.
    """
    egresos = _egresos_repuestos_periodo(filtros)
    en_caja = {e.pk: e for e in egresos}
    diferencias = []

    def agregar(fecha, ingreso, repuesto, origen, motivo, efecto):
        diferencias.append({
            'fecha': fecha, 'ingreso': ingreso, 'repuesto': repuesto, 'origen': origen,
            'motivo': motivo, 'efecto': efecto,
        })

    en_reporte = set()
    for fila in filas:
        for egreso in fila['caja']:
            en_reporte.add(egreso.pk)
            if egreso.pk not in en_caja:
                agregar(egreso.fecha, fila['ingreso'], egreso.concepto, 'caja',
                        f'El egreso tiene fecha {egreso.fecha:%d/%m/%Y}, fuera del periodo; '
                        f'el equipo se finalizó el {fila["salida"].fecha_salida:%d/%m/%Y}.',
                        -(egreso.monto or CERO))
        for item in fila['tecnico_items']:
            auto, repuesto = item['egreso'], item['repuesto']
            if auto is None:
                agregar(fila['salida'].fecha_salida, fila['ingreso'], repuesto.detalle, 'tecnico',
                        'No tiene su egreso en caja.', -repuesto.costo)
                continue
            en_reporte.add(auto.pk)
            if auto.pk not in en_caja:
                agregar(auto.fecha, fila['ingreso'], auto.concepto, 'tecnico',
                        f'Su egreso en caja tiene fecha {auto.fecha:%d/%m/%Y}, fuera del periodo.',
                        -repuesto.costo)
            elif auto.monto != repuesto.costo:
                agregar(auto.fecha, fila['ingreso'], auto.concepto, 'tecnico',
                        f'El egreso en caja es {_dinero(auto.monto)} y el técnico declaró '
                        f'{_dinero(repuesto.costo)}.',
                        auto.monto - repuesto.costo)

    for egreso in egresos:
        if egreso.pk in en_reporte:
            continue
        ingreso = egreso.ingreso_repuesto
        salida = getattr(ingreso, 'salida', None)
        if salida is None:
            motivo = 'El equipo todavía no se finaliza: entra en este reporte cuando lo finalicen.'
        elif filtros['desde'] <= salida.fecha_salida <= filtros['hasta']:
            motivo = 'No aparece en el equipo finalizado: revisa el egreso.'
        else:
            motivo = f'El equipo se finalizó el {salida.fecha_salida:%d/%m/%Y}, en otro periodo.'
        agregar(egreso.fecha, ingreso, egreso.concepto,
                'tecnico' if egreso.salida_repuesto_id else 'caja', motivo, egreso.monto or CERO)

    diferencias.sort(key=lambda d: (d['fecha'], d['ingreso'].codigo_equipo))
    total_caja = sum((e.monto or CERO for e in egresos), CERO)
    return {
        'egresos_total': total_caja,
        'egresos_asesora': sum((e.monto or CERO for e in egresos if not e.salida_repuesto_id), CERO),
        'egresos_tecnico': sum((e.monto or CERO for e in egresos if e.salida_repuesto_id), CERO),
        'egresos_cantidad': len(egresos),
        'reporte_total': totales['repuestos'],
        'diferencia': total_caja - totales['repuestos'],
        'diferencias': diferencias,
        'advertencias': len(diferencias) + totales['equipos_con_aviso'],
    }


def _filas(filtros):
    qs = _base(filtros).select_related('ingreso', 'ingreso__cliente', 'tecnico_reparo').prefetch_related('egresos_repuesto_tecnico', 'repuestos_adicionales')
    if filtros['salida']:
        qs = qs.filter(pk=filtros['salida'])
    else:
        qs = qs.filter(fecha_salida__range=(filtros['desde'], filtros['hasta']))
    return _filas_de(qs.order_by('-fecha_salida', '-creado'))


def _resumen_mensual(filtros, year):
    """Totales de cada mes del año (mismos filtros de oficina y técnico)."""
    meses = {
        m: {'month': m, 'nombre': MESES[m - 1], 'cantidad': 0, 'valor': CERO, 'repuestos': CERO,
            'caja': CERO, 'tecnico': CERO}
        for m in range(1, 13)
    }
    qs = (
        _base(filtros)
        .filter(fecha_salida__year=year)
        .select_related('ingreso').prefetch_related('egresos_repuesto_tecnico', 'repuestos_adicionales')
    )
    for fila in _filas_de(qs):
        mes = meses[fila['salida'].fecha_salida.month]
        mes['cantidad'] += 1
        mes['valor'] += fila['valor']
        mes['repuestos'] += fila['repuestos']
        mes['caja'] += fila['repuestos_caja']
        mes['tecnico'] += fila['repuestos_tecnico']
    filas = []
    for mes in meses.values():
        mes['resultado'] = mes['valor'] - mes['repuestos']
        filas.append(mes)
    total = {
        'cantidad': sum(m['cantidad'] for m in filas),
        'valor': sum((m['valor'] for m in filas), CERO),
        'repuestos': sum((m['repuestos'] for m in filas), CERO),
        'caja': sum((m['caja'] for m in filas), CERO),
        'tecnico': sum((m['tecnico'] for m in filas), CERO),
    }
    total['resultado'] = total['valor'] - total['repuestos']
    return filas, total


def repuestos_mes(year, month):
    """Gasto en repuestos (caja + técnico) y número de equipos del mes (para el Registro Administrativo)."""
    filas = _filas_de(
        _con_repuestos().filter(fecha_salida__year=year, fecha_salida__month=month)
        .select_related('ingreso').prefetch_related('egresos_repuesto_tecnico', 'repuestos_adicionales')
    )
    return {'total': sum((f['repuestos'] for f in filas), CERO), 'cantidad': len(filas)}


def _texto_periodo(filtros):
    if filtros['periodo'] == 'mes':
        return f"{MESES[filtros['month'] - 1]} {filtros['year']}"
    if filtros['desde'] == filtros['hasta']:
        return filtros['desde'].strftime('%d/%m/%Y')
    return f"{filtros['desde']:%d/%m/%Y} al {filtros['hasta']:%d/%m/%Y}"


def _tecnicos():
    ids = (
        _con_repuestos()
        .exclude(tecnico_reparo__isnull=True)
        .values_list('tecnico_reparo_id', flat=True)
        .distinct()
    )
    return get_user_model().objects.filter(pk__in=ids).order_by('first_name', 'last_name', 'username')


def _anos():
    anos = {timezone.localdate().year}
    anos.update(
        d.year for d in _con_repuestos().dates('fecha_salida', 'year')
    )
    return sorted(anos, reverse=True)


@admin_requerido
def admin_repuestos_equipos(request):
    filtros = _filtros(request)
    filtros['salida'] = None  # la página siempre lista el periodo
    filas = _filas(filtros)
    year_resumen = filtros['year'] if filtros['periodo'] == 'mes' else filtros['hasta'].year
    meses, total_ano = _resumen_mensual(filtros, year_resumen)
    consulta = request.GET.copy()
    consulta.pop('salida', None)
    totales = _totales(filas)
    return render(request, 'admin_panel/repuestos_equipos.html', {
        'filtros': filtros,
        'periodos': PERIODOS,
        'meses_nombres': list(enumerate(MESES, start=1)),
        'anos': _anos(),
        'sedes': [(s, dict(SEDES).get(s, s.title())) for s in SEDES_EQUIPOS],
        'tecnicos': _tecnicos(),
        'filas': filas,
        'totales': totales,
        'por_asesora': _por_asesora(filas),
        'por_tecnico': _por_tecnico(filas),
        'cuadre': _cuadre(filtros, filas, totales),
        'texto_periodo': _texto_periodo(filtros),
        'year_resumen': year_resumen,
        'meses': meses,
        'total_ano': total_ano,
        'consulta': consulta.urlencode(),
    })


def _dinero(valor):
    valor = (valor or CERO).quantize(Decimal('0.01'))
    texto = f'{abs(valor):,.2f}'.replace(',', ' ').replace('.', ',').replace(' ', '.')
    return f'-${texto}' if valor < 0 else f'${texto}'


def _pdf_caja(caja):
    """Celda «Caja (asesora)» del PDF: cada repuesto con su monto, quién y cómo se pagó."""
    if not caja:
        return '—'
    return '<br/>'.join(
        f'{escape(e.concepto)} <b>{_dinero(e.monto)}</b><br/>'
        f'<font size="7" color="#6b7280">{e.fecha:%d/%m} · {escape(_nombre(e.asesora or e.registrado_por))}'
        f' · {escape(e.forma_pago_texto)}</font>'
        for e in caja
    )


def _pdf_tecnico(fila):
    """Celda «Técnico (al finalizar)» del PDF."""
    if fila['repuestos_tecnico'] <= 0:
        return 'Marcó «No»' if fila['salida'].uso_repuestos == 'no' else '—'
    return '<br/>'.join(
        f"{escape(i['repuesto'].detalle)} <b>{_dinero(i['repuesto'].costo)}</b>"
        + (f'<br/><font size="7" color="#6b7280">{escape(i["repuesto"].forma_pago_texto)}</font>'
           if i['repuesto'].forma_pago_texto else '')
        for i in fila['tecnico_items']
    )


@admin_requerido
def admin_repuestos_equipos_pdf(request):
    """PDF interno del administrador: valor del equipo − repuestos = resultado."""
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    filtros = _filtros(request)
    filas = _filas(filtros)
    totales = _totales(filas)
    year_resumen = filtros['year'] if filtros['periodo'] == 'mes' else filtros['hasta'].year
    meses, total_ano = _resumen_mensual(filtros, year_resumen)

    naranja = colors.Color(0xF9 / 255, 0x76 / 255, 0x18 / 255)
    rojo = colors.Color(0.78, 0.16, 0.16)
    verde = colors.Color(0.13, 0.49, 0.20)
    gris = colors.Color(0.42, 0.45, 0.52)

    titulo = ParagraphStyle('titulo', fontName='Helvetica-Bold', fontSize=16, leading=20)
    sub = ParagraphStyle('sub', fontName='Helvetica', fontSize=9, leading=12, textColor=gris)
    aviso = ParagraphStyle('aviso', fontName='Helvetica-Bold', fontSize=9, leading=12, textColor=rojo)
    h2 = ParagraphStyle('h2', fontName='Helvetica-Bold', fontSize=12, leading=16, spaceBefore=8)
    celda = ParagraphStyle('celda', fontName='Helvetica', fontSize=8, leading=10)

    buf = BytesIO()
    doc = SimpleDocTemplate(
        buf, pagesize=landscape(A4),
        leftMargin=14 * mm, rightMargin=14 * mm, topMargin=12 * mm, bottomMargin=12 * mm,
        title='Egresos de producto con equipo', author='Econotec',
    )
    unico = filas[0] if filtros['salida'] and filas else None
    if unico:
        periodo = f"Equipo {unico['ingreso'].codigo_equipo}"
    else:
        periodo = _texto_periodo(filtros)
    extras = []
    if filtros['sede']:
        extras.append(f"Oficina: {dict(SEDES).get(filtros['sede'], filtros['sede'])}")
    if filtros['tecnico']:
        tecnico = get_user_model().objects.filter(pk=filtros['tecnico']).first()
        extras.append(f'Técnico: {_nombre(tecnico)}')
    generado = timezone.localtime().strftime('%d/%m/%Y %H:%M')

    historia = [
        Paragraph('Econotec — Egresos de producto con equipo', titulo),
        Paragraph(escape(
            f"{periodo}{' · ' + ' · '.join(extras) if extras else ''} · "
            f'Generado el {generado} por {_nombre(request.user)}'
        ), sub),
        Paragraph('DOCUMENTO INTERNO — SOLO ADMINISTRADOR. No entregar al cliente.', aviso),
        Spacer(1, 6 * mm),
    ]

    # Caja (asesora) y técnico por separado, como en la página.
    historia.append(Paragraph(escape(
        f"Repuestos: caja (asesora) {_dinero(totales['caja'])} · técnicos {_dinero(totales['tecnico'])} · "
        f"total {_dinero(totales['repuestos'])}"
    ), sub))
    historia.append(Spacer(1, 3 * mm))
    cabecera = ['Fecha', 'Código', 'Cliente', 'Equipo', 'Técnico', 'Caja (asesora)', 'Técnico (al finalizar)',
                'Valor equipo', 'Repuestos', 'Resultado']
    datos = [cabecera]
    for f in filas:
        datos.append([
            f['salida'].fecha_salida.strftime('%d/%m/%Y'),
            f['ingreso'].codigo_equipo,
            Paragraph(escape(f['ingreso'].cliente.nombres or '—'), celda),
            Paragraph(escape(f['equipo'] or '—'), celda),
            Paragraph(escape(f['tecnico']), celda),
            Paragraph(_pdf_caja(f['caja']), celda),
            Paragraph(_pdf_tecnico(f), celda),
            _dinero(f['valor']),
            _dinero(-f['repuestos']),
            _dinero(f['resultado']),
        ])
    if not filas:
        datos.append(['Sin equipos con repuestos en este periodo.'] + [''] * 9)
    datos.append([
        f"TOTAL ({totales['cantidad']} equipo{'s' if totales['cantidad'] != 1 else ''})", '', '', '', '',
        _dinero(totales['caja']), _dinero(totales['tecnico']),
        _dinero(totales['valor']), _dinero(-totales['repuestos']), _dinero(totales['resultado']),
    ])
    anchos = [18 * mm, 15 * mm, 30 * mm, 34 * mm, 24 * mm, 46 * mm, 42 * mm, 20 * mm, 20 * mm, 20 * mm]
    tabla = Table(datos, colWidths=anchos, repeatRows=1)
    estilo = [
        ('BACKGROUND', (0, 0), (-1, 0), naranja),
        ('TEXTCOLOR', (0, 0), (-1, 0), colors.white),
        ('FONTNAME', (0, 0), (-1, 0), 'Helvetica-Bold'),
        ('FONTSIZE', (0, 0), (-1, -1), 8),
        ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
        ('ALIGN', (7, 0), (-1, -1), 'RIGHT'),
        ('GRID', (0, 0), (-1, -1), 0.4, colors.Color(0.8, 0.8, 0.8)),
        ('ROWBACKGROUNDS', (0, 1), (-1, -2), [colors.white, colors.Color(0.98, 0.96, 0.94)]),
        ('TEXTCOLOR', (8, 1), (8, -1), rojo),
        ('SPAN', (0, -1), (4, -1)),
        ('FONTNAME', (0, -1), (-1, -1), 'Helvetica-Bold'),
        ('BACKGROUND', (0, -1), (-1, -1), colors.Color(1, 0.95, 0.89)),
        ('LINEABOVE', (0, -1), (-1, -1), 1.2, naranja),
    ]
    if not filas:
        estilo.append(('SPAN', (0, 1), (-1, 1)))
    for i, f in enumerate(filas, start=1):
        estilo.append(('TEXTCOLOR', (9, i), (9, i), rojo if f['resultado'] < 0 else verde))
    tabla.setStyle(TableStyle(estilo))
    historia.append(tabla)

    if not unico:
        historia.append(Spacer(1, 8 * mm))
        historia.append(Paragraph(f'Resultado total por mes — {year_resumen}', h2))
        datos_mes = [['Mes', 'Equipos', 'Valor de los equipos', 'Caja', 'Técnicos', 'Repuestos', 'Resultado']]
        for m in meses:
            datos_mes.append([
                m['nombre'], str(m['cantidad']), _dinero(m['valor']), _dinero(m['caja']), _dinero(m['tecnico']),
                _dinero(-m['repuestos']), _dinero(m['resultado']),
            ])
        datos_mes.append([
            f'TOTAL {year_resumen}', str(total_ano['cantidad']), _dinero(total_ano['valor']),
            _dinero(total_ano['caja']), _dinero(total_ano['tecnico']),
            _dinero(-total_ano['repuestos']), _dinero(total_ano['resultado']),
        ])
        tabla_mes = Table(
            datos_mes, colWidths=[36 * mm, 20 * mm, 38 * mm, 30 * mm, 30 * mm, 32 * mm, 32 * mm], repeatRows=1,
        )
        tabla_mes.hAlign = 'LEFT'
        tabla_mes.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, 0), colors.Color(0.15, 0.15, 0.18)),
            ('TEXTCOLOR', (0, 0), (-1, 0), colors.white),
            ('FONTNAME', (0, 0), (-1, 0), 'Helvetica-Bold'),
            ('FONTSIZE', (0, 0), (-1, -1), 8.5),
            ('ALIGN', (1, 0), (-1, -1), 'RIGHT'),
            ('GRID', (0, 0), (-1, -1), 0.4, colors.Color(0.8, 0.8, 0.8)),
            ('TEXTCOLOR', (5, 1), (5, -1), rojo),
            ('FONTNAME', (0, -1), (-1, -1), 'Helvetica-Bold'),
            ('BACKGROUND', (0, -1), (-1, -1), colors.Color(1, 0.95, 0.89)),
            ('LINEABOVE', (0, -1), (-1, -1), 1.2, naranja),
        ]))
        historia.append(tabla_mes)

    doc.build(historia)
    respuesta = HttpResponse(buf.getvalue(), content_type='application/pdf')
    if unico:
        nombre = f"egreso_repuestos_{unico['ingreso'].codigo_equipo}.pdf"
    else:
        nombre = f"egresos_repuestos_{filtros['desde']:%Y%m%d}_{filtros['hasta']:%Y%m%d}.pdf"
    respuesta['Content-Disposition'] = f'inline; filename="{nombre}"'
    return respuesta
