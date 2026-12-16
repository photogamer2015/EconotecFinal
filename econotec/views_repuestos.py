"""
Egresos de producto con equipo: lo que se gastó en repuestos para dejar cada
equipo operativo, de las dos vías (ver repuestos_equipo.py):

- Caja: egresos «Repuestos» para el equipo registrados en Seguimiento de pago
  (ya restan en caja y Egresos; aquí solo se muestran).
- Técnico: el otro repuesto que declaró al finalizar el equipo (genera solo su
  egreso en caja, que no se cuenta aquí como repuesto de caja).

Solo lo ve el administrador. No sale en el PDF del cliente: es un control de
cuánto deja cada equipo una vez restado lo gastado en repuestos.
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

from .models import SEDES, SEDES_EQUIPOS, SalidaEquipo
from .permisos import admin_requerido
from .repuestos_equipo import caja_por_ingreso, costo_tecnico, total as total_egresos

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


def _detalle_texto(caja, salida):
    """«Caja: Cabezal ($55,00) · Técnico: Rodillo ($10,00)», para el PDF."""
    partes = [f'Caja: {e.concepto} ({_dinero(e.monto)})' for e in caja]
    if costo_tecnico(salida) > 0:
        forma = salida.get_forma_pago_repuestos_display()
        partes.append(
            f'Técnico: {salida.detalle_repuestos or "Repuesto"} ({_dinero(salida.costo_repuestos)}'
            f'{", " + forma.lower() if forma else ""})'
        )
    return ' · '.join(partes)


def _fila(salida, caja):
    ingreso = salida.ingreso
    valor = ingreso.valor_efectivo_a_cobrar
    repuestos_caja = total_egresos(caja)
    repuestos_tecnico = costo_tecnico(salida)
    repuestos = repuestos_caja + repuestos_tecnico
    return {
        'salida': salida,
        'ingreso': ingreso,
        'equipo': _equipo_texto(ingreso),
        'tecnico': _nombre(salida.tecnico_reparo),
        'detalle': salida.detalle_repuestos if repuestos_tecnico > 0 else '',
        'forma_pago_tecnico': salida.get_forma_pago_repuestos_display() if repuestos_tecnico > 0 else '',
        'detalle_texto': _detalle_texto(caja, salida),
        'caja': caja,
        'repuestos_caja': repuestos_caja,
        'repuestos_tecnico': repuestos_tecnico,
        # El técnico marcó «No» pero caja registró repuestos para el equipo.
        'tecnico_dijo_no': bool(caja) and salida.uso_repuestos == 'no',
        'valor': valor,
        'repuestos': repuestos,
        'resultado': valor - repuestos,
    }


def _filas_de(salidas):
    salidas = list(salidas)
    caja = caja_por_ingreso(s.ingreso_id for s in salidas)
    return [_fila(s, caja.get(s.ingreso_id, [])) for s in salidas]


def _totales(filas):
    valor = sum((f['valor'] for f in filas), CERO)
    repuestos = sum((f['repuestos'] for f in filas), CERO)
    return {
        'cantidad': len(filas), 'valor': valor, 'repuestos': repuestos, 'resultado': valor - repuestos,
        'caja': sum((f['repuestos_caja'] for f in filas), CERO),
        'tecnico': sum((f['repuestos_tecnico'] for f in filas), CERO),
    }


def _filas(filtros):
    qs = _base(filtros).select_related('ingreso', 'ingreso__cliente', 'tecnico_reparo')
    if filtros['salida']:
        qs = qs.filter(pk=filtros['salida'])
    else:
        qs = qs.filter(fecha_salida__range=(filtros['desde'], filtros['hasta']))
    return _filas_de(qs.order_by('-fecha_salida', '-creado'))


def _resumen_mensual(filtros, year):
    """Totales de cada mes del año (mismos filtros de oficina y técnico)."""
    meses = {
        m: {'month': m, 'nombre': MESES[m - 1], 'cantidad': 0, 'valor': CERO, 'repuestos': CERO}
        for m in range(1, 13)
    }
    qs = (
        _base(filtros)
        .filter(fecha_salida__year=year)
        .select_related('ingreso')
    )
    for fila in _filas_de(qs):
        mes = meses[fila['salida'].fecha_salida.month]
        mes['cantidad'] += 1
        mes['valor'] += fila['valor']
        mes['repuestos'] += fila['repuestos']
    filas = []
    for mes in meses.values():
        mes['resultado'] = mes['valor'] - mes['repuestos']
        filas.append(mes)
    total = {
        'cantidad': sum(m['cantidad'] for m in filas),
        'valor': sum((m['valor'] for m in filas), CERO),
        'repuestos': sum((m['repuestos'] for m in filas), CERO),
    }
    total['resultado'] = total['valor'] - total['repuestos']
    return filas, total


def repuestos_mes(year, month):
    """Gasto en repuestos (caja + técnico) y número de equipos del mes (para el Registro Administrativo)."""
    filas = _filas_de(
        _con_repuestos().filter(fecha_salida__year=year, fecha_salida__month=month).select_related('ingreso')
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
    return render(request, 'admin_panel/repuestos_equipos.html', {
        'filtros': filtros,
        'periodos': PERIODOS,
        'meses_nombres': list(enumerate(MESES, start=1)),
        'anos': _anos(),
        'sedes': [(s, dict(SEDES).get(s, s.title())) for s in SEDES_EQUIPOS],
        'tecnicos': _tecnicos(),
        'filas': filas,
        'totales': _totales(filas),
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

    cabecera = ['Fecha', 'Código', 'Cliente', 'Equipo', 'Técnico', 'Repuestos (caja / técnico)',
                'Valor equipo', 'Repuestos', 'Resultado']
    datos = [cabecera]
    for f in filas:
        datos.append([
            f['salida'].fecha_salida.strftime('%d/%m/%Y'),
            f['ingreso'].codigo_equipo,
            Paragraph(escape(f['ingreso'].cliente.nombres or '—'), celda),
            Paragraph(escape(f['equipo'] or '—'), celda),
            Paragraph(escape(f['tecnico']), celda),
            Paragraph(escape(f['detalle_texto']) or '—', celda),
            _dinero(f['valor']),
            _dinero(-f['repuestos']),
            _dinero(f['resultado']),
        ])
    if not filas:
        datos.append(['Sin equipos con repuestos en este periodo.'] + [''] * 8)
    datos.append([
        f"TOTAL ({totales['cantidad']} equipo{'s' if totales['cantidad'] != 1 else ''})", '', '', '', '', '',
        _dinero(totales['valor']), _dinero(-totales['repuestos']), _dinero(totales['resultado']),
    ])
    anchos = [20 * mm, 17 * mm, 36 * mm, 44 * mm, 28 * mm, 52 * mm, 24 * mm, 22 * mm, 24 * mm]
    tabla = Table(datos, colWidths=anchos, repeatRows=1)
    estilo = [
        ('BACKGROUND', (0, 0), (-1, 0), naranja),
        ('TEXTCOLOR', (0, 0), (-1, 0), colors.white),
        ('FONTNAME', (0, 0), (-1, 0), 'Helvetica-Bold'),
        ('FONTSIZE', (0, 0), (-1, -1), 8),
        ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
        ('ALIGN', (6, 0), (-1, -1), 'RIGHT'),
        ('GRID', (0, 0), (-1, -1), 0.4, colors.Color(0.8, 0.8, 0.8)),
        ('ROWBACKGROUNDS', (0, 1), (-1, -2), [colors.white, colors.Color(0.98, 0.96, 0.94)]),
        ('TEXTCOLOR', (7, 1), (7, -1), rojo),
        ('SPAN', (0, -1), (5, -1)),
        ('FONTNAME', (0, -1), (-1, -1), 'Helvetica-Bold'),
        ('BACKGROUND', (0, -1), (-1, -1), colors.Color(1, 0.95, 0.89)),
        ('LINEABOVE', (0, -1), (-1, -1), 1.2, naranja),
    ]
    if not filas:
        estilo.append(('SPAN', (0, 1), (-1, 1)))
    for i, f in enumerate(filas, start=1):
        estilo.append(('TEXTCOLOR', (8, i), (8, i), rojo if f['resultado'] < 0 else verde))
    tabla.setStyle(TableStyle(estilo))
    historia.append(tabla)

    if not unico:
        historia.append(Spacer(1, 8 * mm))
        historia.append(Paragraph(f'Resultado total por mes — {year_resumen}', h2))
        datos_mes = [['Mes', 'Equipos', 'Valor de los equipos', 'Repuestos', 'Resultado']]
        for m in meses:
            datos_mes.append([
                m['nombre'], str(m['cantidad']), _dinero(m['valor']), _dinero(-m['repuestos']), _dinero(m['resultado']),
            ])
        datos_mes.append([
            f'TOTAL {year_resumen}', str(total_ano['cantidad']), _dinero(total_ano['valor']),
            _dinero(-total_ano['repuestos']), _dinero(total_ano['resultado']),
        ])
        tabla_mes = Table(datos_mes, colWidths=[40 * mm, 22 * mm, 42 * mm, 36 * mm, 36 * mm], repeatRows=1)
        tabla_mes.hAlign = 'LEFT'
        tabla_mes.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, 0), colors.Color(0.15, 0.15, 0.18)),
            ('TEXTCOLOR', (0, 0), (-1, 0), colors.white),
            ('FONTNAME', (0, 0), (-1, 0), 'Helvetica-Bold'),
            ('FONTSIZE', (0, 0), (-1, -1), 8.5),
            ('ALIGN', (1, 0), (-1, -1), 'RIGHT'),
            ('GRID', (0, 0), (-1, -1), 0.4, colors.Color(0.8, 0.8, 0.8)),
            ('TEXTCOLOR', (3, 1), (3, -1), rojo),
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
