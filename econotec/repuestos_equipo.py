"""
Repuestos de cada equipo, de las dos vías que hay para registrarlos:

- Caja: la asesora (o el admin) registra en Seguimiento de pago un egreso de la
  categoría «Repuestos» para un equipo (sede + número). Sale de la caja.
- Técnico: al finalizar el equipo declara hasta 5 repuestos que no están en la
  lista de caja, cada uno con su nombre, valor y forma de pago. El primero se
  guarda en la finalización (SalidaEquipo) y los demás en
  RepuestoTecnicoAdicional. Cada uno genera solo su egreso «Repuestos»
  (Egreso.salida_repuesto) para que reste en caja; esos egresos no cuentan
  como repuesto de caja, para no sumarlos dos veces.

El técnico ve lo de caja al finalizar y la asesora ve lo del técnico al
registrar el egreso, para que el mismo repuesto no se registre dos veces. El
gasto en repuestos de un equipo es la suma de las dos vías.
"""
from decimal import Decimal

from .models import SEDES_EQUIPOS, CategoriaEgreso, Egreso, RepuestoTecnicoAdicional, SalidaEquipo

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


class RepuestoDeclarado:
    """Un repuesto que declaró el técnico: el de la finalización o uno adicional."""

    def __init__(self, salida, adicional=None):
        self.salida = salida
        self.adicional = adicional
        if adicional is None:
            self.orden = 1
            self.detalle = salida.detalle_repuestos or 'Repuesto'
            self.costo = salida.costo_repuestos or CERO
            self.forma_pago = salida.forma_pago_repuestos
            self.banco = salida.banco_repuestos
            self.banco_otro = salida.banco_otro_repuestos
            self.forma_pago_texto = salida.forma_pago_repuestos_texto
        else:
            self.orden = adicional.orden
            self.detalle = adicional.detalle or 'Repuesto'
            self.costo = adicional.costo or CERO
            self.forma_pago = adicional.forma_pago
            self.banco = adicional.banco
            self.banco_otro = adicional.banco_otro
            self.forma_pago_texto = adicional.forma_pago_texto


def repuestos_de_salida(salida):
    """Repuestos que declaró el técnico al finalizar (hasta 5), en orden.

    Vacío si marcó «No» o no declaró nada. Los registros viejos tienen solo el
    de la finalización."""
    if salida is None or salida.uso_repuestos != 'si':
        return []
    lista = []
    if (salida.costo_repuestos or CERO) > 0:
        lista.append(RepuestoDeclarado(salida))
    if salida.pk:
        lista.extend(
            RepuestoDeclarado(salida, adicional)
            for adicional in salida.repuestos_adicionales.all()
            if (adicional.costo or CERO) > 0
        )
    return lista


def costo_tecnico(salida):
    """Lo que el técnico declaró él mismo, sumando sus repuestos (0 si marcó «No»)."""
    return sum((r.costo for r in repuestos_de_salida(salida)), CERO)


def repuestos_tecnico(salida):
    """Repuestos que declaró el técnico al finalizar, para mostrarlos (lista vacía si no hay)."""
    return [
        {
            'detalle': r.detalle,
            'costo': r.costo,
            'tecnico': _nombre(salida.tecnico_reparo),
            'fecha': salida.fecha_salida,
            'forma_pago': r.forma_pago_texto,
        }
        for r in repuestos_de_salida(salida)
    ]


def guardar_repuestos_adicionales(salida, repuestos):
    """Deja los repuestos 2 a 5 de `salida` como en `repuestos` (dicts con detalle,
    costo, forma_pago, banco y banco_otro). Cada uno conserva su fila por su
    orden, así su egreso sigue siendo el mismo; los que sobran se quitan (y su
    egreso con ellos)."""
    ordenes = []
    for orden, datos in enumerate(repuestos[:RepuestoTecnicoAdicional.MAXIMO - 1], start=2):
        RepuestoTecnicoAdicional.objects.update_or_create(
            salida=salida, orden=orden,
            defaults={
                'detalle': (datos.get('detalle') or '')[:200],
                'costo': datos['costo'],
                'forma_pago': datos.get('forma_pago') or 'efectivo',
                'banco': datos.get('banco') or '',
                'banco_otro': datos.get('banco_otro') or '',
            },
        )
        ordenes.append(orden)
    salida.repuestos_adicionales.exclude(orden__in=ordenes).delete()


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
        ).select_related('ingreso__cliente', 'tecnico_reparo').prefetch_related('repuestos_adicionales')
    )
    for salida in salidas:
        # Una fila por cada repuesto que declaró el técnico.
        for repuesto in repuestos_de_salida(salida):
            filas.append({
                'origen': 'tecnico',
                'fecha': salida.fecha_salida,
                'ingreso': salida.ingreso,
                'repuesto': repuesto.detalle,
                'valor': repuesto.costo,
                'quien': _nombre(salida.tecnico_reparo),
                'forma_pago': repuesto.forma_pago_texto,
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
    """Crea, actualiza o quita los egresos de los repuestos que declaró el técnico.

    Un egreso por repuesto: resta en caja de la oficina del equipo, con la
    fecha de finalización y la forma de pago de ese repuesto. Si un repuesto
    deja de estar (o marca «No»), se quita su egreso. Devuelve los egresos.
    """
    if salida.uso_repuestos != 'si':
        Egreso.objects.filter(salida_repuesto=salida).delete()
        return []
    ingreso = salida.ingreso
    egresos = []
    for repuesto in repuestos_de_salida(salida):
        forma = repuesto.forma_pago or 'efectivo'
        egreso, _creado = Egreso.objects.update_or_create(
            salida_repuesto=salida, repuesto_adicional=repuesto.adicional,
            defaults={
                'fecha': salida.fecha_salida,
                'sede': ingreso.sede if ingreso.sede in SEDES_EQUIPOS else 'general',
                'categoria': categoria_repuestos(),
                'concepto': repuesto.detalle[:200],
                'monto': repuesto.costo,
                # Payphone se registra como tarjeta · Payphone, igual que en caja.
                'metodo': 'tarjeta' if forma == 'payphone' else forma,
                'tarjeta_app': 'payphone' if forma == 'payphone' else '',
                'banco': repuesto.banco if forma == 'transferencia' else '',
                'banco_otro': repuesto.banco_otro if forma == 'transferencia' else '',
                'ingreso_repuesto': ingreso,
                'registrado_por': salida.tecnico_reparo,
                'notas': 'Egreso generado automáticamente: repuesto que declaró el técnico al finalizar el equipo.',
            },
        )
        egresos.append(egreso)
    Egreso.objects.filter(salida_repuesto=salida).exclude(pk__in=[e.pk for e in egresos]).delete()
    return egresos
