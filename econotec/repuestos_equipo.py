"""
Repuestos de cada equipo, de las dos vías que hay para registrarlos:

- Caja: la asesora (o el admin) registra en Seguimiento de pago un egreso de la
  categoría «Repuestos» para un equipo (sede + número). Sale de la caja.
- Técnico: al finalizar el equipo declara un repuesto que no está en la lista
  de caja (nombre, valor y forma de pago). Genera solo su egreso «Repuestos»
  (Egreso.salida_repuesto) para que reste en caja; ese egreso no cuenta como
  repuesto de caja, para no sumarlo dos veces.

El técnico ve lo de caja al finalizar y la asesora ve lo del técnico al
registrar el egreso, para que el mismo repuesto no se registre dos veces. El
gasto en repuestos de un equipo es la suma de las dos vías.
"""
from decimal import Decimal

from .models import SEDES_EQUIPOS, CategoriaEgreso, Egreso, SalidaEquipo

CERO = Decimal('0.00')


def _nombre(user):
    if user is None:
        return '—'
    return user.get_full_name() or user.username


def egresos_repuestos():
    """Egresos de caja de la categoría «Repuestos» que van a un equipo.

    Sin los que se generan solos desde lo que declaró el técnico: esos ya
    cuentan como repuesto del técnico."""
    return (
        Egreso.objects.filter(
            categoria__nombre__iexact='repuestos', ingreso_repuesto__isnull=False,
            salida_repuesto__isnull=True,
        )
        .select_related('categoria', 'asesora', 'registrado_por')
        .order_by('fecha', 'creado', 'pk')
    )


def repuestos_caja(ingreso, excluir=None):
    """Repuestos que caja registró para `ingreso` (sin el egreso `excluir`)."""
    if ingreso is None or ingreso.pk is None:
        return []
    qs = egresos_repuestos().filter(ingreso_repuesto=ingreso)
    if excluir:
        qs = qs.exclude(pk=excluir)
    return list(qs)


def caja_por_ingreso(ingreso_ids):
    """{ingreso_id: [egresos de repuestos de caja]} de varios equipos a la vez."""
    ids = {i for i in ingreso_ids if i}
    resultado = {}
    if not ids:
        return resultado
    for egreso in egresos_repuestos().filter(ingreso_repuesto_id__in=ids):
        resultado.setdefault(egreso.ingreso_repuesto_id, []).append(egreso)
    return resultado


def total(egresos):
    return sum((e.monto or CERO for e in egresos), CERO)


def costo_tecnico(salida):
    """Lo que el técnico declaró él mismo (0 si marcó «No» o no declaró nada)."""
    if salida is None or salida.uso_repuestos != 'si':
        return CERO
    return salida.costo_repuestos or CERO


def repuesto_tecnico(salida):
    """Repuesto que declaró el técnico al finalizar, o None."""
    costo = costo_tecnico(salida)
    if costo <= 0:
        return None
    return {
        'detalle': salida.detalle_repuestos or 'Repuesto',
        'costo': costo,
        'tecnico': _nombre(salida.tecnico_reparo),
        'fecha': salida.fecha_salida,
        'forma_pago': salida.forma_pago_repuestos_texto,
    }


def repuestos_semana(lunes, domingo):
    """Repuestos para equipos de la semana, de caja y del técnico (Seguimiento de pago).

    Caja: por la fecha del egreso. Técnico: por la fecha de finalización.
    Marca los equipos que tienen repuestos de las dos vías, para revisar que no
    sea el mismo repuesto registrado dos veces.
    """
    filas = []
    for egreso in (
        egresos_repuestos().filter(fecha__range=(lunes, domingo))
        .select_related('ingreso_repuesto__cliente')
    ):
        filas.append({
            'origen': 'caja',
            'fecha': egreso.fecha,
            'ingreso': egreso.ingreso_repuesto,
            'repuesto': egreso.concepto,
            'valor': egreso.monto or CERO,
            'quien': _nombre(egreso.asesora or egreso.registrado_por),
            'forma_pago': egreso.forma_pago_texto,
        })
    salidas = (
        SalidaEquipo.objects.filter(
            uso_repuestos='si', costo_repuestos__gt=0, fecha_salida__range=(lunes, domingo),
        ).select_related('ingreso__cliente', 'tecnico_reparo')
    )
    for salida in salidas:
        filas.append({
            'origen': 'tecnico',
            'fecha': salida.fecha_salida,
            'ingreso': salida.ingreso,
            'repuesto': salida.detalle_repuestos or 'Repuesto',
            'valor': salida.costo_repuestos,
            'quien': _nombre(salida.tecnico_reparo),
            'forma_pago': salida.forma_pago_repuestos_texto,
        })

    # Equipos con repuestos de caja y del técnico (en cualquier fecha).
    ids = {f['ingreso'].pk for f in filas}
    con_caja = set(
        egresos_repuestos().filter(ingreso_repuesto_id__in=ids).values_list('ingreso_repuesto_id', flat=True)
    )
    con_tecnico = set(
        SalidaEquipo.objects.filter(ingreso_id__in=ids, uso_repuestos='si', costo_repuestos__gt=0)
        .values_list('ingreso_id', flat=True)
    )
    for fila in filas:
        fila['revisar'] = fila['ingreso'].pk in con_caja and fila['ingreso'].pk in con_tecnico
    filas.sort(key=lambda f: (f['fecha'], f['ingreso'].codigo_equipo, f['origen']))

    total_caja = sum((f['valor'] for f in filas if f['origen'] == 'caja'), CERO)
    total_tecnico = sum((f['valor'] for f in filas if f['origen'] == 'tecnico'), CERO)
    return {
        'filas': filas,
        'total_caja': total_caja,
        'total_tecnico': total_tecnico,
        'total': total_caja + total_tecnico,
        'revisar': any(f['revisar'] for f in filas),
    }


def categoria_repuestos():
    categoria = CategoriaEgreso.objects.filter(nombre__iexact='repuestos').first()
    if categoria is None:
        categoria = CategoriaEgreso.objects.create(nombre='Repuestos', icono='🔧', color='#f0ad4e', orden=1)
    return categoria


def sincronizar_egreso_tecnico(salida):
    """Crea, actualiza o quita el egreso del repuesto que declaró el técnico.

    Con repuesto (Sí y valor > 0) resta en caja de la oficina del equipo, con
    la fecha de finalización y la forma de pago que indicó el técnico. Si deja
    de haber repuesto, se quita el egreso.
    """
    if costo_tecnico(salida) <= 0:
        Egreso.objects.filter(salida_repuesto=salida).delete()
        return None
    ingreso = salida.ingreso
    forma = salida.forma_pago_repuestos or 'efectivo'
    egreso, _creado = Egreso.objects.update_or_create(
        salida_repuesto=salida,
        defaults={
            'fecha': salida.fecha_salida,
            'sede': ingreso.sede if ingreso.sede in SEDES_EQUIPOS else 'general',
            'categoria': categoria_repuestos(),
            'concepto': (salida.detalle_repuestos or 'Repuesto')[:200],
            'monto': salida.costo_repuestos,
            # Payphone se registra como tarjeta · Payphone, igual que en caja.
            'metodo': 'tarjeta' if forma == 'payphone' else forma,
            'tarjeta_app': 'payphone' if forma == 'payphone' else '',
            'banco': salida.banco_repuestos if forma == 'transferencia' else '',
            'banco_otro': salida.banco_otro_repuestos if forma == 'transferencia' else '',
            'ingreso_repuesto': ingreso,
            'registrado_por': salida.tecnico_reparo,
            'notas': 'Egreso generado automáticamente: repuesto que declaró el técnico al finalizar el equipo.',
        },
    )
    return egreso
