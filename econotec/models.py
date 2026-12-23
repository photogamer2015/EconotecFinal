"""
Modelos del sistema Econotec — Gestión de reparación de tecnología.

Mapea fielmente la hoja "SOLICITUD DE INGRESO" de Econotec:
- Datos del cliente (nombres, cédula, WhatsApp, correo, sector)
- Datos del equipo (tipo, marca, modelo, accesorios)
- Problema reportado / Reporte del técnico
- Diagnóstico / Valores / Abono / Diferencia
- Y suma una "Salida de equipo" con estado del trabajo realizado
"""
from datetime import date, time, timedelta
import re
from decimal import Decimal, ROUND_HALF_UP
import uuid

from django.core.validators import MinValueValidator
from django.db import models
from django.utils import timezone


# Helper común para normalizar Decimal a 2 decimales y evitar que se vea
# como "$234,970000000000" en plantillas / Excel / WhatsApp.
def _q2(valor):
    """Cuantiza cualquier Decimal/None a 2 decimales fijos."""
    if valor is None:
        return Decimal('0.00')
    try:
        return Decimal(valor).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
    except Exception:
        return Decimal('0.00')


# ─────────────────────────────────────────────────────────
# Constantes
# ─────────────────────────────────────────────────────────

TIPOS_EQUIPO = [
    ('impresora', 'Impresora'),
    ('laptop', 'Laptop'),
    ('pc', 'PC'),
    ('monitor', 'Monitor'),
    ('cpu', 'CPU'),
    ('celular', 'Celular'),
    ('tablet', 'Tablet'),
    ('consola', 'Consola'),
    ('mando', 'Mando'),
    ('maquina_coser', 'Máquina de Coser'),
    ('otro', 'Otros equipos'),
]

SECTORES = [
    ('norte', 'Norte'),
    ('sur', 'Sur'),
    ('centro', 'Centro'),
    ('este', 'Este'),
    ('oeste', 'Oeste'),
    ('otro', 'Otro'),
]

DIAGNOSTICO_INMEDIATO = [
    ('si', 'Sí'),
    ('no', 'No'),
]

# Sedes de Econotec.
# El "prefijo" se usa al imprimir el código del equipo: G1, G2, U1, U2...
SEDES = [
    ('guayaquil', 'Guayaquil'),
    ('quito', 'Quito'),
    ('ventas', 'Venta de Productos'),
]
SEDES_EQUIPOS = ('guayaquil', 'quito')
SEDE_PREFIJOS = {
    'guayaquil': 'G',
    'quito': 'U',
    'ventas': 'P',
}

SUBESTADO_EN_REPARACION = [
    ('', '— Ninguno —'),
    ('en_reparacion', 'En reparación'),
    ('espera_cliente', 'En reparación - Cliente'),
    ('espera_repuesto', 'En reparación - Repuestos'),
]
SUBESTADOS_ALERTA_REPARACION = ('en_reparacion', 'espera_cliente', 'espera_repuesto')

SUBESTADO_ENTREGADO = [
    ('', '— Ninguno —'),
    ('con_solucion', 'Con solución'),
    ('sin_solucion', 'Sin solución'),
    ('no_quiso_reparar', 'No quiso repararlo'),
    ('pendiente_retiro', 'Pendiente de retiro'),
    ('revision', 'Revisión'),
]


# ─────────────────────────────────────────────────────────
# Cliente
# ─────────────────────────────────────────────────────────

class Cliente(models.Model):
    """
    Cliente que entrega un equipo para reparar.
    Datos tomados directamente de la hoja Solicitud de Ingreso.
    """
    cedula = models.CharField(
        max_length=20, unique=True,
        verbose_name='Cédula o RUC',
        help_text='Cédula o RUC para emisión de la factura.'
    )
    nombres = models.CharField(
        max_length=150,
        verbose_name='Nombres del cliente',
    )
    whatsapp = models.CharField(
        max_length=20, blank=True,
        verbose_name='WhatsApp',
    )
    correo = models.EmailField(
        blank=True,
        verbose_name='Correo',
    )
    sector = models.CharField(
        max_length=20, choices=SECTORES, blank=True,
        verbose_name='Sector',
    )
    sector_otro = models.CharField(
        max_length=100, blank=True,
        verbose_name='Sector (especificar)',
        help_text='Si seleccionaste "Otro", indica cuál.'
    )
    creado = models.DateTimeField(auto_now_add=True)
    actualizado = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = 'Cliente'
        verbose_name_plural = 'Clientes'
        ordering = ['nombres']

    @property
    def sector_display(self):
        if self.sector == 'otro' and self.sector_otro:
            return self.sector_otro
        return self.get_sector_display() or '—'

    def __str__(self):
        return f'{self.cedula} — {self.nombres}'


# ─────────────────────────────────────────────────────────
# Inventario
# ─────────────────────────────────────────────────────────

class InventarioItem(models.Model):
    """Producto o pieza registrada dentro del inventario por sede y tipo."""

    ESTADOS = [
        ('disponible', 'Disponible'),
        ('no_disponible', 'No disponible'),
    ]

    CAUSAS_NO_DISPONIBLE = [
        ('', '—'),
        ('bajo_pedido', 'Bajo pedido'),
        ('defectuoso', 'Defectuoso'),
        ('agotado', 'Agotado'),
        ('obsoleto', 'Obsoleto'),
    ]

    UBICACIONES = [
        ('guayaquil_norte', 'Guayaquil Norte'),
        ('guayaquil_centro', 'Guayaquil Centro'),
        ('quito', 'Quito'),
    ]

    # Dos inventarios separados con la misma estructura de sedes y categorías:
    # el de producto (el original) y el de equipos reacondicionados.
    LINEAS = [
        ('producto', 'Inventario de producto'),
        ('reacondicionado', 'Inventario reacondicionado'),
    ]

    linea = models.CharField(
        max_length=20,
        choices=LINEAS,
        default='producto',
        db_index=True,
        verbose_name='Inventario',
    )
    ingreso_origen = models.OneToOneField(
        'IngresoEquipo',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='item_reacondicionado',
        verbose_name='Equipo de origen',
        help_text='Equipo chatarrizado, donado o comprado del que salió este reacondicionado.',
    )
    sede = models.CharField(max_length=20, choices=SEDES, verbose_name='Sede')
    categoria = models.CharField(max_length=40, verbose_name='Categoría')
    tipo = models.CharField(max_length=60, verbose_name='Tipo')
    codigo = models.CharField(max_length=40, unique=True, editable=False, verbose_name='Código QR')
    producto = models.CharField(max_length=160, verbose_name='Producto')
    marca = models.CharField(max_length=100, verbose_name='Marca')
    modelo = models.CharField(max_length=100, verbose_name='Modelo')
    serie = models.CharField(max_length=120, blank=True, verbose_name='Serie')
    estado = models.CharField(max_length=20, choices=ESTADOS, default='disponible', verbose_name='Estado')
    causa_no_disponible = models.CharField(
        max_length=30,
        choices=CAUSAS_NO_DISPONIBLE,
        blank=True,
        default='',
        verbose_name='Causa de no disponibilidad',
    )
    cantidad = models.PositiveIntegerField(default=1, verbose_name='Cantidad')
    costo = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        default=Decimal('0.00'),
        blank=True,
        verbose_name='Costo (USD)',
    )
    ubicacion = models.CharField(max_length=30, choices=UBICACIONES, verbose_name='Ubicación')
    observacion = models.TextField(
        blank=True,
        verbose_name='Observación',
        help_text='Nota interna opcional sobre el producto o pieza en inventario.',
    )
    registrado_por = models.ForeignKey(
        'auth.User',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='inventario_registrado',
        verbose_name='Registrado por',
    )
    creado = models.DateTimeField(auto_now_add=True)
    actualizado = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = 'Item de inventario'
        verbose_name_plural = 'Items de inventario'
        ordering = ['-creado']
        indexes = [
            models.Index(fields=['sede', 'categoria', 'tipo']),
            models.Index(fields=['codigo']),
        ]

    def _generar_codigo_unico(self):
        sede_prefijo = {
            'guayaquil': 'GYE',
            'quito': 'UIO',
        }.get(self.sede, 'INV')
        tipo_prefijo = ''.join(ch for ch in (self.tipo or self.categoria or 'item').upper() if ch.isalnum())[:4]
        linea_prefijo = 'REA' if self.linea == 'reacondicionado' else 'INV'
        for _ in range(20):
            codigo = f'{linea_prefijo}-{sede_prefijo}-{tipo_prefijo}-{uuid.uuid4().hex[:6].upper()}'
            if not type(self).objects.filter(codigo=codigo).exists():
                return codigo
        return f'INV-{uuid.uuid4().hex[:12].upper()}'

    def sincronizar_estado_con_stock(self):
        """Sin unidades no se puede vender: el producto queda «No disponible»
        (causa Agotado). Al reponer stock, si estaba agotado vuelve a
        «Disponible». Otras causas (defectuoso, obsoleto, bajo pedido) las
        decide la persona y no se tocan. Devuelve True si cambió algo."""
        antes = (self.estado, self.causa_no_disponible)
        if (self.cantidad or 0) <= 0:
            if self.estado != 'no_disponible':
                self.estado = 'no_disponible'
                self.causa_no_disponible = 'agotado'
            elif not self.causa_no_disponible:
                self.causa_no_disponible = 'agotado'
        elif self.estado == 'no_disponible' and self.causa_no_disponible in ('agotado', ''):
            self.estado = 'disponible'
            self.causa_no_disponible = ''
        return antes != (self.estado, self.causa_no_disponible)

    def save(self, *args, **kwargs):
        if not self.codigo:
            self.codigo = self._generar_codigo_unico()
        if self.sincronizar_estado_con_stock():
            update_fields = kwargs.get('update_fields')
            if update_fields is not None:
                kwargs['update_fields'] = set(update_fields) | {'estado', 'causa_no_disponible'}
        super().save(*args, **kwargs)

    def __str__(self):
        return f'{self.codigo} — {self.producto}'


class NotificacionInventarioAdmin(models.Model):
    """Aviso interno para que el administrador revise productos con stock crítico."""

    inventario_item = models.ForeignKey(
        InventarioItem,
        on_delete=models.CASCADE,
        related_name='notificaciones_admin',
        verbose_name='Producto de inventario',
    )
    creado_por = models.ForeignKey(
        'auth.User',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='notificaciones_inventario_creadas',
        verbose_name='Notificado por',
    )
    mensaje = models.TextField(
        blank=True,
        verbose_name='Mensaje para administración',
    )
    leida = models.BooleanField(
        default=False,
        verbose_name='Vista por administración',
    )
    leida_en = models.DateTimeField(
        null=True,
        blank=True,
        verbose_name='Vista el',
    )
    creado = models.DateTimeField(auto_now_add=True)
    actualizado = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = 'Notificación de inventario para admin'
        verbose_name_plural = 'Notificaciones de inventario para admin'
        ordering = ['-creado']
        constraints = [
            models.UniqueConstraint(
                fields=['inventario_item'],
                condition=models.Q(leida=False),
                name='uniq_notificacion_inventario_pendiente',
            ),
        ]

    def marcar_vista(self):
        if not self.leida:
            self.leida = True
            self.leida_en = timezone.now()
            self.save(update_fields=['leida', 'leida_en', 'actualizado'])

    def __str__(self):
        return f'Stock crítico — {self.inventario_item.codigo}'


# ─────────────────────────────────────────────────────────
# Retención en facturas (abonos, finalizaciones y ventas)
# ─────────────────────────────────────────────────────────

class RetencionFactura(models.Model):
    """
    Retención opcional de una factura con datos.

    `valor_con_retencion` es el total de la factura (editable). El desglose se
    guarda al momento de emitirla para que no cambie si luego cambia el IVA.
    """
    CAMPOS_RETENCION = (
        'aplica_retencion',
        'valor_con_retencion',
        'retencion_subtotal',
        'retencion_iva',
        'retencion_iva_retenido',
        'retencion_renta_retenida',
    )

    aplica_retencion = models.CharField(
        max_length=2, choices=[('no', 'No'), ('si', 'Sí')], default='no',
        verbose_name='¿Aplicar retención?',
    )
    valor_con_retencion = models.DecimalField(
        max_digits=10, decimal_places=2, null=True, blank=True,
        verbose_name='Valor con retención (total factura)',
    )
    retencion_subtotal = models.DecimalField(
        max_digits=10, decimal_places=2, null=True, blank=True,
        verbose_name='Subtotal a facturar',
    )
    retencion_iva = models.DecimalField(
        max_digits=10, decimal_places=2, null=True, blank=True,
        verbose_name='IVA de la factura con retención',
    )
    retencion_iva_retenido = models.DecimalField(
        max_digits=10, decimal_places=2, null=True, blank=True,
        verbose_name='Retención del IVA',
    )
    retencion_renta_retenida = models.DecimalField(
        max_digits=10, decimal_places=2, null=True, blank=True,
        verbose_name='Retención de renta',
    )

    class Meta:
        abstract = True

    @property
    def tiene_retencion(self):
        return (
            self.factura_realizada == 'si'
            and self.aplica_retencion == 'si'
            and self.valor_con_retencion is not None
        )

    @property
    def retencion_valor_recibido(self):
        if not self.tiene_retencion:
            return None
        return (
            self.valor_con_retencion
            - (self.retencion_iva_retenido or Decimal('0.00'))
            - (self.retencion_renta_retenida or Decimal('0.00'))
        )

    @property
    def retencion_total_retenido(self):
        if not self.tiene_retencion:
            return Decimal('0.00')
        return (
            (self.retencion_iva_retenido or Decimal('0.00'))
            + (self.retencion_renta_retenida or Decimal('0.00'))
        )

    def _sincronizar_retencion(self):
        """Deja el desglose coherente con el total, o limpia todo si no aplica."""
        from .retencion import desglose_retencion

        if (
            self.factura_realizada == 'si'
            and self.aplica_retencion == 'si'
            and self.valor_con_retencion is not None
        ):
            desglose = desglose_retencion(self.valor_con_retencion)
            self.valor_con_retencion = desglose['total']
            self.retencion_subtotal = desglose['subtotal']
            self.retencion_iva = desglose['iva']
            self.retencion_iva_retenido = desglose['iva_retenido']
            self.retencion_renta_retenida = desglose['renta_retenida']
            return
        self.aplica_retencion = 'no'
        self.valor_con_retencion = None
        self.retencion_subtotal = None
        self.retencion_iva = None
        self.retencion_iva_retenido = None
        self.retencion_renta_retenida = None

    def save(self, *args, **kwargs):
        update_fields = kwargs.get('update_fields')
        if update_fields is None:
            self._sincronizar_retencion()
        else:
            campos = set(update_fields)
            if campos & {'factura_realizada', *self.CAMPOS_RETENCION}:
                self._sincronizar_retencion()
                kwargs['update_fields'] = campos | set(self.CAMPOS_RETENCION)
        super().save(*args, **kwargs)


# ─────────────────────────────────────────────────────────
# Ingreso de equipo (la "Solicitud de Ingreso")
# ─────────────────────────────────────────────────────────

class IngresoEquipo(RetencionFactura):
    """
    Cada equipo entrante con su Solicitud de Ingreso.
    Es el documento principal del flujo de Econotec: equivale a la hoja
    física que se firma al recibir el equipo.
    """

    # ── Identificación ───────────────────────────────────
    sede = models.CharField(
        max_length=20, choices=SEDES, default='guayaquil',
        verbose_name='Sede',
        help_text='Sede en la que se registró el equipo. Cada sede lleva su propia numeración.'
    )
    numero_equipo = models.PositiveIntegerField(
        verbose_name='Equipo N°',
        help_text='Número correlativo del equipo dentro de su sede. Se asigna automáticamente.'
    )
    numero_factura = models.CharField(
        max_length=20, blank=True,
        verbose_name='Factura N°',
    )

    # ── Personal Econotec ────────────────────────────────
    asesor_comercial = models.CharField(
        max_length=100, blank=True,
        verbose_name='Asesora Comercial',
    )
    tecnico_encargado = models.ForeignKey(
        'auth.User', on_delete=models.PROTECT,
        null=True, blank=True,
        related_name='ingresos_como_tecnico',
        limit_choices_to={'is_active': True},
        verbose_name='Técnico asignado al ingreso',
        help_text='Técnico responsable asignado cuando el equipo ingresa. '
                  'Este dato no define quién realizó la reparación.',
    )
    fecha_ingreso = models.DateField(
        verbose_name='Fecha de Ingreso',
    )

    # ── Cliente ──────────────────────────────────────────
    cliente = models.ForeignKey(
        Cliente, on_delete=models.PROTECT,
        related_name='ingresos',
        verbose_name='Cliente',
    )

    a_domicilio = models.CharField(
        max_length=2, choices=[('si', 'Sí'), ('no', 'No')], default='no',
        verbose_name='A domicilio',
    )

    valor_domicilio = models.DecimalField(
        max_digits=10, decimal_places=2, default=Decimal('10.00'),
        validators=[MinValueValidator(Decimal('0.00'))],
        verbose_name='Valor a domicilio',
    )

    # ── Detalles del equipo ──────────────────────────────
    tipo_equipo = models.CharField(
        max_length=20, choices=TIPOS_EQUIPO,
        verbose_name='Tipo de equipo',
    )
    tipo_equipo_otro = models.CharField(
        max_length=100, blank=True,
        verbose_name='Tipo de equipo (especificar)',
        help_text='Si seleccionaste "Otros equipos", indica cuál.'
    )
    marca = models.CharField(
        max_length=100,
        verbose_name='Marca',
    )
    modelo_serie = models.CharField(
        max_length=200,
        verbose_name='Modelo',
    )
    serie = models.CharField(
        max_length=200, blank=True,
        verbose_name='Serie',
    )
    accesorios_entregados = models.TextField(
        blank=True,
        verbose_name='Accesorios entregados',
        help_text='Cargador, cable, funda, etc.'
    )

    # ── Problema y reporte ───────────────────────────────
    problema_reportado = models.TextField(
        verbose_name='Problema reportado',
        help_text='Lo que indica el cliente al recibir el equipo.'
    )
    firma_cliente = models.BooleanField(
        default=False,
        verbose_name='Firma del cliente',
        help_text='Indica si el cliente firmó digitalmente la solicitud de ingreso.',
    )
    firma_cliente_imagen = models.TextField(
        blank=True,
        verbose_name='Imagen de firma del cliente',
        help_text='Firma digital capturada en formato PNG/base64.',
    )
    reporte_tecnico = models.TextField(
        blank=True,
        verbose_name='Reporte del técnico — detallar lo que se le realizó al equipo',
    )
    reporte_por = models.ForeignKey(
        'auth.User', on_delete=models.SET_NULL,
        null=True, blank=True,
        related_name='reportes_redactados',
        verbose_name='Reporte hecho por',
        help_text='Técnico que escribió o actualizó el reporte por última vez '
                  '(p. ej. desde el celular al escanear el QR).',
    )
    reporte_actualizado = models.DateTimeField(
        null=True, blank=True,
        verbose_name='Reporte actualizado el',
        help_text='Fecha y hora de la última edición del reporte del técnico.',
    )
    valor_pendiente_reporte = models.TextField(
        blank=True,
        verbose_name='Reporte de valor acordado pendiente',
        help_text='Motivo indicado por el técnico cuando el valor acordado aún está pendiente.',
    )
    valor_pendiente_reporte_por = models.ForeignKey(
        'auth.User', on_delete=models.SET_NULL,
        null=True, blank=True,
        related_name='reportes_valor_pendiente',
        verbose_name='Reporte de valor pendiente hecho por',
    )
    valor_pendiente_reporte_actualizado = models.DateTimeField(
        null=True, blank=True,
        verbose_name='Reporte de valor pendiente actualizado el',
    )

    # ── Diagnóstico ──────────────────────────────────────
    diagnostico_inmediato = models.CharField(
        max_length=2, choices=DIAGNOSTICO_INMEDIATO, default='no',
        verbose_name='Diagnóstico inmediato',
    )
    valor_diagnostico = models.DecimalField(
        max_digits=10, decimal_places=2,
        default=Decimal('0.00'),
        verbose_name='Valor del diagnóstico (USD)',
    )

    # ── Valores ──────────────────────────────────────────
    valor_acordado = models.DecimalField(
        max_digits=10, decimal_places=2,
        null=True, blank=True,
        verbose_name='Valor acordado (USD)',
        help_text='Costo total acordado de la reparación. Déjelo vacío si aún no se cotiza.'
    )

    # ── Datos de compra interna (solo cuando el estado es Equipo a comprar) ──
    COMPRA_METODOS_PAGO = [
        ('efectivo', 'Efectivo'),
        ('transferencia', 'Transferencia bancaria'),
        ('tarjeta', 'Tarjeta de crédito / Débito'),
        ('mixto', 'Pago mixto (2 métodos)'),
    ]
    COMPRA_BANCOS = [
        ('pichincha', 'Banco Pichincha'),
        ('guayaquil', 'Banco Guayaquil'),
        ('produbanco', 'Produbanco'),
        ('pacifico', 'Banco Pacífico'),
        ('interbancaria', 'Interbancaria'),
        ('otro', 'Otro banco'),
    ]
    COMPRA_TARJETAS_APPS = [
        ('payphone', 'Payphone'),
        ('deuna', 'Deuna'),
    ]
    compra_metodo_pago = models.CharField(
        max_length=20, choices=COMPRA_METODOS_PAGO, default='efectivo',
        verbose_name='Método de pago de compra',
    )
    compra_banco = models.CharField(
        max_length=20, choices=COMPRA_BANCOS, blank=True,
        verbose_name='Banco de compra',
    )
    compra_banco_otro = models.CharField(
        max_length=100, blank=True, verbose_name='Banco de compra (otro)',
    )
    compra_tarjeta_app = models.CharField(
        max_length=20, choices=COMPRA_TARJETAS_APPS, blank=True,
        verbose_name='Tarjeta / App de compra',
    )
    compra_comprobante_url = models.URLField(
        blank=True, verbose_name='Comprobante de compra',
    )
    compra_monto_1 = models.DecimalField(
        max_digits=10, decimal_places=2, null=True, blank=True,
        verbose_name='Monto de compra 1',
    )
    compra_metodo_1 = models.CharField(
        max_length=20, choices=COMPRA_METODOS_PAGO, blank=True,
        verbose_name='Método de compra 1',
    )
    compra_banco_1 = models.CharField(
        max_length=20, choices=COMPRA_BANCOS, blank=True,
        verbose_name='Banco de compra 1',
    )
    compra_banco_otro_1 = models.CharField(
        max_length=100, blank=True, verbose_name='Banco de compra 1 (otro)',
    )
    compra_tarjeta_app_1 = models.CharField(
        max_length=20, choices=COMPRA_TARJETAS_APPS, blank=True,
        verbose_name='Tarjeta / App de compra 1',
    )
    compra_monto_2 = models.DecimalField(
        max_digits=10, decimal_places=2, null=True, blank=True,
        verbose_name='Monto de compra 2',
    )
    compra_metodo_2 = models.CharField(
        max_length=20, choices=COMPRA_METODOS_PAGO, blank=True,
        verbose_name='Método de compra 2',
    )
    compra_banco_2 = models.CharField(
        max_length=20, choices=COMPRA_BANCOS, blank=True,
        verbose_name='Banco de compra 2',
    )
    compra_banco_otro_2 = models.CharField(
        max_length=100, blank=True, verbose_name='Banco de compra 2 (otro)',
    )
    compra_tarjeta_app_2 = models.CharField(
        max_length=20, choices=COMPRA_TARJETAS_APPS, blank=True,
        verbose_name='Tarjeta / App de compra 2',
    )
    abono_anticipo = models.DecimalField(
        max_digits=10, decimal_places=2,
        default=Decimal('0.00'),
        verbose_name='Abono / Anticipo (USD)',
        help_text='Pago inicial. Se complementa con abonos posteriores en el módulo Pagos.'
    )

    METODOS_PAGO = [
        ('efectivo', 'Efectivo'),
        ('transferencia', 'Transferencia bancaria'),
        ('tarjeta', 'Tarjeta de crédito / Débito'),
        ('mixto', 'Pago Mixto'),
    ]
    BANCOS = [
        ('pichincha', 'Banco Pichincha'),
        ('guayaquil', 'Banco Guayaquil'),
        ('produbanco', 'Produbanco'),
        ('pacifico', 'Banco Pacífico'),
        ('interbancaria', 'Interbancaria'),
        ('otro', 'Otro banco'),
    ]
    TARJETAS_APPS = [
        ('payphone', 'Payphone'),
        ('deuna', 'Deuna'),
    ]
    FACTURA_OPCIONES = [
        ('no', 'No'),
        ('si', 'Sí'),
    ]

    # ── Métodos de Pago Inicial (Anticipo / Diagnóstico) ──
    anticipo_metodo = models.CharField(
        max_length=20, choices=METODOS_PAGO, default='efectivo',
        verbose_name='Método de pago (inicial)',
    )
    anticipo_banco = models.CharField(
        max_length=20, choices=BANCOS, blank=True,
        verbose_name='Banco',
    )
    anticipo_banco_otro = models.CharField(
        max_length=100, blank=True,
        verbose_name='Banco (otro)',
        help_text='Completar solo si elegiste "Otro banco".',
    )
    anticipo_tarjeta_app = models.CharField(
        max_length=20, choices=TARJETAS_APPS, blank=True,
        verbose_name='Tarjeta / App',
        help_text='Solo cuando el método es Tarjeta o Payphone.',
    )
    anticipo_comprobante_url = models.URLField(
        blank=True,
        verbose_name='Link del comprobante',
        help_text='URL de la imagen/pdf del comprobante de pago inicial.',
    )

    # ── Método de Pago del Diagnóstico ───────────────────
    diagnostico_metodo = models.CharField(
        max_length=20, choices=METODOS_PAGO, default='efectivo',
        verbose_name='Método de pago del diagnóstico',
    )
    diagnostico_banco = models.CharField(
        max_length=20, choices=BANCOS, blank=True,
        verbose_name='Banco del diagnóstico',
    )
    diagnostico_banco_otro = models.CharField(
        max_length=100, blank=True,
        verbose_name='Banco del diagnóstico (otro)',
        help_text='Completar solo si elegiste "Otro banco".',
    )
    diagnostico_tarjeta_app = models.CharField(
        max_length=20, choices=TARJETAS_APPS, blank=True,
        verbose_name='Tarjeta / App del diagnóstico',
        help_text='Solo cuando el método es Tarjeta o Payphone.',
    )
    diagnostico_comprobante_url = models.URLField(
        blank=True,
        verbose_name='Link del comprobante del diagnóstico',
        help_text='URL de la imagen/pdf del comprobante de pago del diagnóstico.',
    )
    diagnostico_monto_1 = models.DecimalField(
        max_digits=10, decimal_places=2, null=True, blank=True,
        verbose_name='Monto diagnóstico 1'
    )
    diagnostico_metodo_1 = models.CharField(
        max_length=20, choices=METODOS_PAGO, blank=True,
        verbose_name='Método diagnóstico 1'
    )
    diagnostico_banco_1 = models.CharField(
        max_length=20, choices=BANCOS, blank=True,
        verbose_name='Banco diagnóstico 1'
    )
    diagnostico_monto_2 = models.DecimalField(
        max_digits=10, decimal_places=2, null=True, blank=True,
        verbose_name='Monto diagnóstico 2'
    )
    diagnostico_metodo_2 = models.CharField(
        max_length=20, choices=METODOS_PAGO, blank=True,
        verbose_name='Método diagnóstico 2'
    )
    diagnostico_banco_2 = models.CharField(
        max_length=20, choices=BANCOS, blank=True,
        verbose_name='Banco diagnóstico 2'
    )

    # Campos para Pago Mixto (cuando anticipo_metodo == 'mixto')
    anticipo_monto_1 = models.DecimalField(
        max_digits=10, decimal_places=2, null=True, blank=True,
        verbose_name='Monto 1'
    )
    anticipo_metodo_1 = models.CharField(
        max_length=20, choices=METODOS_PAGO, blank=True,
        verbose_name='Método de pago 1'
    )
    anticipo_banco_1 = models.CharField(
        max_length=20, choices=BANCOS, blank=True,
        verbose_name='Banco 1'
    )

    anticipo_monto_2 = models.DecimalField(
        max_digits=10, decimal_places=2, null=True, blank=True,
        verbose_name='Monto 2'
    )
    anticipo_metodo_2 = models.CharField(
        max_length=20, choices=METODOS_PAGO, blank=True,
        verbose_name='Método de pago 2'
    )
    anticipo_banco_2 = models.CharField(
        max_length=20, choices=BANCOS, blank=True,
        verbose_name='Banco 2'
    )

    # ── Factura asociada al pago inicial / ventas de producto ──
    factura_realizada = models.CharField(
        max_length=2, choices=FACTURA_OPCIONES, default='no',
        verbose_name='¿Factura realizada?',
    )
    factura_nombres = models.CharField(
        max_length=100, blank=True, verbose_name='Nombres (factura)',
    )
    factura_cedula = models.CharField(
        max_length=20, blank=True, verbose_name='Cédula / RUC (factura)',
    )
    factura_correo = models.EmailField(
        blank=True, verbose_name='Correo electrónico (factura)',
    )

    # ── Domicilio de una venta de producto ───────────────
    # Solo ventas: el valor a domicilio (a_domicilio / valor_domicilio) se
    # cobra completo al registrar la venta, con el mismo método de pago de la venta.
    # En reparaciones el domicilio se cobra al finalizar y esto queda en 0.
    domicilio_cobrado = models.DecimalField(
        max_digits=10, decimal_places=2, default=Decimal('0.00'),
        validators=[MinValueValidator(Decimal('0.00'))],
        verbose_name='Domicilio cobrado en la venta (USD)',
    )
    domicilio_metodo = models.CharField(
        max_length=20, choices=METODOS_PAGO, default='efectivo',
        verbose_name='Método de pago del domicilio',
    )
    domicilio_banco = models.CharField(
        max_length=20, choices=BANCOS, blank=True,
        verbose_name='Banco del domicilio',
    )
    domicilio_banco_otro = models.CharField(
        max_length=100, blank=True,
        verbose_name='Banco del domicilio (otro)',
    )
    domicilio_tarjeta_app = models.CharField(
        max_length=20, choices=TARJETAS_APPS, blank=True,
        verbose_name='Tarjeta / App del domicilio',
    )
    domicilio_comprobante_url = models.URLField(
        blank=True,
        verbose_name='Link del comprobante del domicilio',
    )
    domicilio_monto_1 = models.DecimalField(
        max_digits=10, decimal_places=2, null=True, blank=True,
        verbose_name='Monto domicilio 1',
    )
    domicilio_metodo_1 = models.CharField(
        max_length=20, choices=METODOS_PAGO, blank=True,
        verbose_name='Método domicilio 1',
    )
    domicilio_banco_1 = models.CharField(
        max_length=20, choices=BANCOS, blank=True,
        verbose_name='Banco domicilio 1',
    )
    domicilio_monto_2 = models.DecimalField(
        max_digits=10, decimal_places=2, null=True, blank=True,
        verbose_name='Monto domicilio 2',
    )
    domicilio_metodo_2 = models.CharField(
        max_length=20, choices=METODOS_PAGO, blank=True,
        verbose_name='Método domicilio 2',
    )
    domicilio_banco_2 = models.CharField(
        max_length=20, choices=BANCOS, blank=True,
        verbose_name='Banco domicilio 2',
    )

    # ── Estado del flujo ─────────────────────────────────
    ESTADO_FLUJO = [
        ('ingresado', 'Ingresado / En diagnóstico'),
        ('en_reparacion', 'En reparación'),
        ('entregado', 'Entregado al cliente'),
        ('garantia', 'Garantía'),
        ('cortesia', 'Cortesía'),
        ('donado', 'Donado'),
        ('equipo_a_comprar', 'Equipo a comprar'),
    ]
    estado = models.CharField(
        max_length=30, choices=ESTADO_FLUJO, default='ingresado',
        verbose_name='Estado del equipo',
    )
    equipo_garantia = models.ForeignKey(
        'self', on_delete=models.SET_NULL,
        null=True, blank=True,
        related_name='garantias_aplicadas',
        verbose_name='Aplica garantía a equipo',
    )
    equipo_garantia_manual = models.CharField(
        max_length=200, blank=True, null=True,
        verbose_name='Equipo de Garantía (Manual)'
    )
    motivo_garantia = models.TextField(
        blank=True,
        verbose_name='Motivo de la garantía',
    )
    subestado_reparacion = models.CharField(
        max_length=20, choices=SUBESTADO_EN_REPARACION, blank=True, default='',
        verbose_name='Detalle (En reparación)',
        help_text='Solo aplica cuando el estado es "En reparación".'
    )
    subestado_entregado = models.CharField(
        max_length=20, choices=SUBESTADO_ENTREGADO, blank=True, default='',
        verbose_name='Detalle (Entregado)',
        help_text='Solo aplica cuando el estado es "Entregado al cliente".'
    )
    fecha_chatarrizacion = models.DateField(
        null=True, blank=True,
        verbose_name='Chatarrizado el',
        help_text='Solo Donados y Equipos a comprar: día en que el administrador '
                  'lo envió a chatarrización. No cambia el estado ni el egreso.',
    )
    # Se llenan solo con el botón «Reacondicionar»: el técnico elegido en esa
    # ventana recibe gamificacion.PUNTOS_EQUIPO_REACONDICIONADO.
    tecnico_reacondicionado = models.ForeignKey(
        'auth.User', on_delete=models.PROTECT,
        null=True, blank=True,
        related_name='equipos_reacondicionados',
        verbose_name='Técnico que lo reacondicionó',
        help_text='Técnico responsable de reparar el equipo al reacondicionarlo. '
                  'Recibe los puntos del reacondicionado.',
    )
    fecha_reacondicionado = models.DateTimeField(
        null=True, blank=True,
        verbose_name='Reacondicionado el',
    )

    # ── Auditoría ────────────────────────────────────────
    registrado_por = models.ForeignKey(
        'auth.User', on_delete=models.SET_NULL,
        null=True, blank=True,
        related_name='ingresos_registrados',
        verbose_name='Registrado por',
    )
    diagnostico_silenciado = models.BooleanField(
        default=False,
        verbose_name='🔕 Alerta de diagnóstico silenciada',
        help_text='Si está activo, este equipo no aparecerá en la alerta de '
                  '"equipos pendientes de diagnóstico" del dashboard. Se '
                  'reactiva automáticamente cuando el estado cambia.',
    )
    fecha_alerta_reparacion = models.DateField(
        null=True,
        blank=True,
        verbose_name='Fecha de inicio del estado de reparación',
        help_text='Se actualiza automáticamente cuando el equipo entra a '
                  'En reparación, Espera de cliente o Espera de repuesto.',
    )
    fecha_inicio_reparacion = models.DateField(
        null=True,
        blank=True,
        verbose_name='En reparación desde',
        help_text='Día en que el equipo entró a En reparación. No se reinicia al '
                  'pasar entre Reparación, Cliente y Repuestos.',
    )
    creado = models.DateTimeField(auto_now_add=True)
    actualizado = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = 'Ingreso de equipo'
        verbose_name_plural = 'Ingresos de equipos'
        ordering = ['-numero_equipo']
        constraints = [
            models.UniqueConstraint(
                fields=['sede', 'numero_equipo'],
                name='unique_numero_por_sede',
            ),
        ]

    # ── Helpers ──────────────────────────────────────────

    @classmethod
    def siguiente_numero_equipo(cls, sede):
        """
        Retorna el siguiente número disponible para la sede dada.
        Para Guayaquil y Quito empieza en 1000.
        Para Ventas empieza en 1.
        """
        ultimo = cls.objects.filter(sede=sede).order_by('-numero_equipo').first()
        if ultimo:
            return ultimo.numero_equipo + 1
        return 1 if sede == 'ventas' else 1000

    @property
    def codigo_equipo(self):
        """Retorna el código completo, p.ej. G1024 o U1025 o P001"""
        if self.sede == 'ventas':
            return f"P{self.numero_equipo:03d}"
        prefijo = SEDE_PREFIJOS.get(self.sede, '?')
        return f"{prefijo}{self.numero_equipo}"

    @property
    def sede_display_corto(self):
        """Etiqueta visual corta de la sede para badges/cabeceras."""
        if self.sede == 'guayaquil':
            return 'Guayaquil'
        if self.sede == 'quito':
            return 'Quito'
        return self.get_sede_display()

    def _salida_relacionada(self):
        try:
            return self.salida
        except AttributeError:
            return None

    @property
    def pendiente_retiro_visual(self):
        salida = self._salida_relacionada()
        if salida is not None:
            return (
                not salida.cliente_ya_retiro
                and salida.estado_reparacion == 'pendiente_retiro'
            )
        return self.estado == 'entregado' and self.subestado_entregado == 'pendiente_retiro'

    @property
    def estado_visual_key(self):
        salida = self._salida_relacionada()
        if salida is not None and salida.cliente_ya_retiro:
            return 'retirado'
        if self.pendiente_retiro_visual:
            return 'pendiente_retiro'
        if salida is not None:
            if salida.estado_reparacion == 'no_reparable':
                return 'no_reparable'
            if salida.estado_reparacion == 'cliente_no_acepta':
                return 'cliente_no_acepta'
            if salida.estado_reparacion == 'revision':
                return 'revision'
        if self.estado == 'entregado':
            if self.subestado_entregado == 'sin_solucion':
                return 'no_reparable'
            if self.subestado_entregado == 'no_quiso_reparar':
                return 'cliente_no_acepta'
        return self.estado

    @property
    def estado_visual_display(self):
        salida = self._salida_relacionada()
        if salida is not None and salida.cliente_ya_retiro:
            # A domicilio el equipo nunca estuvo en la oficina: se dice cómo
            # terminó en casa del cliente.
            clave_domicilio = salida.estado_domicilio_key
            if clave_domicilio == 'reparado':
                return 'Finalizado a domicilio'
            if clave_domicilio == 'no_reparable':
                return 'No se pudo reparar'
            if clave_domicilio == 'cliente_no_acepta':
                return 'No quiso repararlo'
            return 'Salió de la oficina'
        if self.pendiente_retiro_visual:
            return 'Pendiente de retiro'
        # Una salida negativa describe el resultado real del diagnóstico.
        # No debe mostrarse como "Entregado al cliente": ese estado solo
        # corresponde a un equipo que ya salió físicamente de la oficina.
        if salida is not None:
            if salida.estado_reparacion == 'no_reparable':
                return 'No se pudo reparar'
            if salida.estado_reparacion == 'cliente_no_acepta':
                return 'No quiso repararlo'
        if salida is not None and salida.estado_reparacion == 'revision':
            return 'Revisión'
        if self.estado == 'entregado':
            if self.subestado_entregado == 'sin_solucion':
                return 'No se pudo reparar'
            if self.subestado_entregado == 'no_quiso_reparar':
                return 'No quiso repararlo'
        return self.get_estado_display()

    @property
    def compra_pago_mixto_partes(self):
        """Desglose de los dos métodos usados en una compra mixta."""
        if self.compra_metodo_pago != 'mixto':
            return []
        metodos = dict(self.COMPRA_METODOS_PAGO)
        bancos = dict(self.COMPRA_BANCOS)
        tarjetas = dict(self.COMPRA_TARJETAS_APPS)
        partes = []
        for numero, monto, metodo, banco, banco_otro, tarjeta_app in (
            (
                1, self.compra_monto_1, self.compra_metodo_1,
                self.compra_banco_1, self.compra_banco_otro_1,
                self.compra_tarjeta_app_1,
            ),
            (
                2, self.compra_monto_2, self.compra_metodo_2,
                self.compra_banco_2, self.compra_banco_otro_2,
                self.compra_tarjeta_app_2,
            ),
        ):
            if not monto and not metodo:
                continue
            detalle = metodos.get(metodo, metodo or '—')
            if metodo == 'transferencia' and banco:
                detalle = f'{detalle} ({banco_otro if banco == "otro" and banco_otro else bancos.get(banco, banco)})'
            elif metodo == 'tarjeta' and tarjeta_app:
                detalle = f'{detalle} ({tarjetas.get(tarjeta_app, tarjeta_app)})'
            partes.append({'monto': _q2(monto), 'detalle': detalle, 'numero': numero})
        return partes

    @property
    def subestado_visual_display(self):
        salida = self._salida_relacionada()
        if salida is not None and salida.cliente_ya_retiro:
            if salida.estado_domicilio_key == 'reparado':
                return 'Equipo finalizado en el domicilio del cliente'
            if salida.estado_domicilio_key:
                return 'Atendido en el domicilio del cliente'
            return 'Salida de la oficina confirmada'
        if self.pendiente_retiro_visual:
            return 'Reparado - pendiente de retiro'
        if salida is not None and salida.estado_reparacion == 'revision':
            # Las revisiones con subcategoría muestran cuál es; las anteriores
            # siempre tenían un valor de revisión pendiente.
            return salida.subestado_revision_texto or 'Revisión pendiente de pago'
        if self.estado == 'en_reparacion' and self.subestado_reparacion:
            return self.get_subestado_reparacion_display()
        if self.estado == 'entregado' and self.subestado_entregado:
            return self.get_subestado_entregado_display()
        return ''

    @property
    def tipo_equipo_display(self):
        if self.tipo_equipo == 'otro' and self.tipo_equipo_otro:
            return self.tipo_equipo_otro
        return self.get_tipo_equipo_display()

    @property
    def modelo_serie_detalle(self):
        if self.serie:
            return f'{self.modelo_serie} — Serie: {self.serie}'
        return self.modelo_serie

    @property
    def inventario_reacondicionado(self):
        """Ficha del Inventario reacondicionado creada desde este equipo, o None."""
        from django.core.exceptions import ObjectDoesNotExist
        try:
            return self.item_reacondicionado
        except ObjectDoesNotExist:
            return None

    @property
    def destino_administrativo(self):
        """Donados/Compras: 'reacondicionado', 'chatarrizado' o '' si sigue igual."""
        if self.inventario_reacondicionado:
            return 'reacondicionado'
        if self.fecha_chatarrizacion:
            return 'chatarrizado'
        return ''

    @property
    def tecnico_encargado_nombre(self):
        """Nombre del técnico encargado para mostrar en plantillas e impresiones."""
        u = self.tecnico_encargado
        if not u:
            return ''
        return (f'{u.first_name} {u.last_name}'.strip()) or u.username

    @property
    def reporte_por_nombre(self):
        """Nombre de quién escribió el reporte del técnico (para mostrar)."""
        u = self.reporte_por
        if not u:
            return ''
        return (f'{u.first_name} {u.last_name}'.strip()) or u.username

    @property
    def valor_pendiente_reporte_por_nombre(self):
        """Nombre de quién reportó por qué el valor acordado está pendiente."""
        u = self.valor_pendiente_reporte_por
        if not u:
            return ''
        return (f'{u.first_name} {u.last_name}'.strip()) or u.username

    @property
    def total_abonado(self):
        """Suma del anticipo + domicilio de la venta + abonos parciales + pago final de salida."""
        from django.db.models import Sum
        suma_abonos = self.abonos.aggregate(s=Sum('monto'))['s'] or Decimal('0.00')
        total = (
            (self.abono_anticipo or Decimal('0.00'))
            + (self.domicilio_cobrado or Decimal('0.00'))
            + suma_abonos
        )
        if hasattr(self, 'salida') and self.salida and self.salida.valor_final_cobrado:
            total += self.salida.valor_final_cobrado
        return _q2(total)

    @property
    def anticipo_mixto_partes(self):
        """Desglose legible de las dos partes del pago inicial mixto."""
        if self.anticipo_metodo != 'mixto':
            return []

        bancos = dict(self.BANCOS)
        metodos = dict(self.METODOS_PAGO)

        def armar_parte(numero, monto, metodo, banco):
            if not monto and not metodo:
                return None

            metodo_texto = metodos.get(metodo, metodo or '—')
            banco_texto = ''
            detalle = metodo_texto

            if metodo == 'transferencia':
                banco_texto = bancos.get(banco, banco or '')
                detalle = f'{metodo_texto} - {banco_texto}' if banco_texto else metodo_texto

            return {
                'numero': numero,
                'monto': _q2(monto or Decimal('0.00')),
                'metodo': metodo_texto,
                'banco': banco_texto,
                'detalle': detalle,
            }

        partes = [
            armar_parte(1, self.anticipo_monto_1, self.anticipo_metodo_1, self.anticipo_banco_1),
            armar_parte(2, self.anticipo_monto_2, self.anticipo_metodo_2, self.anticipo_banco_2),
        ]
        return [p for p in partes if p]

    @property
    def domicilio_mixto_partes(self):
        """Desglose legible de las dos partes del pago mixto del domicilio de una venta."""
        if self.domicilio_metodo != 'mixto':
            return []

        bancos = dict(self.BANCOS)
        metodos = dict(self.METODOS_PAGO)

        def armar_parte(numero, monto, metodo, banco):
            if not monto and not metodo:
                return None
            metodo_texto = metodos.get(metodo, metodo or '—')
            banco_texto = ''
            detalle = metodo_texto
            if metodo == 'transferencia':
                banco_texto = bancos.get(banco, banco or '')
                detalle = f'{metodo_texto} - {banco_texto}' if banco_texto else metodo_texto
            return {
                'numero': numero,
                'monto': _q2(monto or Decimal('0.00')),
                'metodo': metodo_texto,
                'banco': banco_texto,
                'detalle': detalle,
            }

        partes = [
            armar_parte(1, self.domicilio_monto_1, self.domicilio_metodo_1, self.domicilio_banco_1),
            armar_parte(2, self.domicilio_monto_2, self.domicilio_metodo_2, self.domicilio_banco_2),
        ]
        return [p for p in partes if p]

    @property
    def domicilio_mismo_metodo_que_venta(self):
        """True si el domicilio se pagó igual que la venta (sin mixto): no hace falta repetirlo."""
        if not (self.abono_anticipo and self.abono_anticipo > 0) or self.domicilio_metodo == 'mixto':
            return False
        return (
            self.domicilio_metodo, self.domicilio_banco or '', self.domicilio_banco_otro or '',
            self.domicilio_tarjeta_app or '',
        ) == (
            self.anticipo_metodo, self.anticipo_banco or '', self.anticipo_banco_otro or '',
            self.anticipo_tarjeta_app or '',
        )

    @property
    def domicilio_metodo_texto(self):
        """Método del pago del domicilio de una venta, con banco, app o partes del mixto."""
        if not self.domicilio_cobrado:
            return ''
        metodo = self.get_domicilio_metodo_display()
        if self.domicilio_metodo == 'mixto':
            partes = ', '.join(
                f"${parte['monto']} {parte['detalle']}"
                for parte in self.domicilio_mixto_partes
            )
            return f'{metodo} ({partes})' if partes else metodo
        if self.domicilio_metodo == 'transferencia':
            banco = self.domicilio_banco_otro if self.domicilio_banco == 'otro' else self.get_domicilio_banco_display()
            return f'{metodo} ({banco})' if banco else metodo
        if self.domicilio_metodo == 'tarjeta' and self.domicilio_tarjeta_app:
            return f'{metodo} ({self.get_domicilio_tarjeta_app_display()})'
        return metodo

    @property
    def diagnostico_mixto_partes(self):
        """Desglose legible de las dos partes del pago del diagnóstico."""
        if self.diagnostico_metodo != 'mixto':
            return []

        bancos = dict(self.BANCOS)
        metodos = dict(self.METODOS_PAGO)

        def armar_parte(numero, monto, metodo, banco):
            if not monto and not metodo:
                return None

            metodo_texto = metodos.get(metodo, metodo or '—')
            banco_texto = ''
            detalle = metodo_texto

            if metodo == 'transferencia':
                banco_texto = bancos.get(banco, banco or '')
                detalle = f'{metodo_texto} - {banco_texto}' if banco_texto else metodo_texto

            return {
                'numero': numero,
                'monto': _q2(monto or Decimal('0.00')),
                'metodo': metodo_texto,
                'banco': banco_texto,
                'detalle': detalle,
            }

        partes = [
            armar_parte(1, self.diagnostico_monto_1, self.diagnostico_metodo_1, self.diagnostico_banco_1),
            armar_parte(2, self.diagnostico_monto_2, self.diagnostico_metodo_2, self.diagnostico_banco_2),
        ]
        return [p for p in partes if p]

    @property
    def resumen_metodos_pago(self):
        """Devuelve un string con los métodos de pago usados en los abonos y cierre detallados."""
        if self.estado == 'cortesia':
            return 'Cortesía / sin cobro'

        metodos = []

        if self.diagnostico_inmediato == 'si' and self.valor_diagnostico and self.valor_diagnostico > 0:
            m = self.get_diagnostico_metodo_display()
            if m:
                if self.diagnostico_metodo == 'mixto':
                    partes = ', '.join(
                        f"${parte['monto']} {parte['detalle']}"
                        for parte in self.diagnostico_mixto_partes
                    )
                    metodos.append(f"Diagnóstico: Pago Mixto ({partes})" if partes else "Diagnóstico: Pago Mixto")
                else:
                    if self.diagnostico_metodo == 'transferencia':
                        banco = self.diagnostico_banco_otro if self.diagnostico_banco == 'otro' else self.get_diagnostico_banco_display()
                        if banco:
                            m = f"{m} ({banco})"
                    elif self.diagnostico_metodo == 'tarjeta':
                        if self.diagnostico_tarjeta_app:
                            m = f"{m} ({self.get_diagnostico_tarjeta_app_display()})"
                    metodos.append(f"Diagnóstico: {m}")
        
        # 1. Pago inicial (anticipo)
        if self.abono_anticipo and self.abono_anticipo > 0:
            m = self.get_anticipo_metodo_display()
            if m:
                if self.anticipo_metodo == 'mixto':
                    partes = ', '.join(
                        f"${parte['monto']} {parte['detalle']}"
                        for parte in self.anticipo_mixto_partes
                    )
                    metodos.append(f"Pago Mixto ({partes})" if partes else "Pago Mixto")
                else:
                    if self.anticipo_metodo == 'transferencia':
                        banco = self.anticipo_banco_otro if self.anticipo_banco == 'otro' else self.get_anticipo_banco_display()
                        if banco: m = f"{m} ({banco})"
                    elif self.anticipo_metodo == 'tarjeta':
                        if self.anticipo_tarjeta_app: m = f"{m} ({self.get_anticipo_tarjeta_app_display()})"
                    metodos.append(m)

        # 2. Domicilio de una venta (se paga al registrar, con el mismo método
        # de la venta). Solo se nombra aparte si es mixto (sus montos difieren).
        if self.domicilio_cobrado and self.domicilio_cobrado > 0 and not self.domicilio_mismo_metodo_que_venta:
            metodos.append(f'Domicilio: {self.domicilio_metodo_texto}')

        for a in self.abonos.all():
            m = a.get_metodo_display()
            if not m: continue
            if a.metodo == 'transferencia':
                banco = a.banco_otro if a.banco == 'otro' else a.get_banco_display()
                if banco: m = f"{m} ({banco})"
            elif a.metodo == 'tarjeta':
                if a.tarjeta_app: m = f"{m} ({a.tarjeta_app})"
            metodos.append(m)
            
        if hasattr(self, 'salida') and self.salida and getattr(self.salida, 'metodo_pago_final', None):
            if self.salida.valor_final_cobrado and self.salida.valor_final_cobrado > 0:
                s = self.salida
                m = s.get_metodo_pago_final_display()
                if s.metodo_pago_final == 'transferencia':
                    banco = s.banco_otro if s.banco == 'otro' else s.get_banco_display()
                    if banco: m = f"{m} ({banco})"
                elif s.metodo_pago_final == 'tarjeta':
                    if s.tarjeta_app: m = f"{m} ({s.tarjeta_app})"
                elif s.metodo_pago_final == 'mixto':
                    partes = ', '.join(
                        f"${parte['monto']} {parte['detalle']}"
                        for parte in s.pago_mixto_partes
                    )
                    m = f"{m} ({partes})" if partes else m
                metodos.append(m)
                
        # Evitar duplicados manteniendo orden visual
        vistos = set()
        unicos = []
        for m in metodos:
            if m not in vistos:
                vistos.add(m)
                unicos.append(m)
        return " / ".join(unicos) if unicos else ""

    @property
    def reparacion_cancelada(self):
        """
        ¿La reparación fue cancelada o cerrada con un valor de revisión propio?
        En estos estados el valor acordado original ya no aplica como deuda.
        Las revisiones nuevas (sin valor de revisión propio) cobran el valor
        acordado más el adicional, igual que un equipo pendiente de retiro.
        """
        if hasattr(self, 'salida') and self.salida:
            return (
                self.salida.estado_reparacion in ('cliente_no_acepta', 'no_reparable')
                or self.salida.revision_con_valor_propio
                or self.salida.revision_sin_valor_acordado
            )
        return False

    @property
    def valor_domicilio_aplicable(self):
        return _q2(self.valor_domicilio) if self.a_domicilio == 'si' else Decimal('0.00')

    @property
    def valor_efectivo_a_cobrar(self):
        """Servicio y domicilio, sin duplicar el cargo al registrar pagos."""
        return _q2(self.valor_servicio_a_cobrar + self.valor_domicilio_aplicable)

    @property
    def valor_servicio_a_cobrar(self):
        """
        Valor que realmente se le cobra al cliente por la REPARACIÓN / SALIDA:
        - Si salió por Revisión con valor de revisión propio (revisiones
          anteriores): ese valor, más el adicional si lo hay.
        - Si salió por Revisión — No se pudo reparar / Cliente no quiso
          reparar: el valor acordado (o el de revisión anterior) queda en $0;
          solo el adicional (el domicilio se suma en valor_efectivo_a_cobrar).
        - Si salió por Revisión — Equipo en prueba: valor acordado + adicional.
        - Si la reparación fue cancelada: solo el valor del diagnóstico (si no lo pagó al inicio).
        - Si no: el valor acordado completo.
        """
        if self.estado == 'cortesia':
            return Decimal('0.00')

        salida = self.salida if hasattr(self, 'salida') else None
        # No se pudo / No quiso reparar a domicilio: el valor acordado no aplica;
        # solo se cobra el valor a domicilio (se suma en valor_efectivo_a_cobrar).
        if salida and salida.domicilio_sin_reparar:
            return Decimal('0.00')
        if salida and salida.revision_con_valor_propio:
            valor_revision = salida.valor_acordado_revision
            if salida.tiene_valor_acordado_adicional:
                valor_revision += salida.valor_acordado_adicional
            return _q2(valor_revision)
        if salida and salida.revision_sin_valor_acordado:
            if salida.tiene_valor_acordado_adicional:
                return _q2(salida.valor_acordado_adicional)
            return Decimal('0.00')

        if self.reparacion_cancelada:
            if salida and salida.tiene_valor_acordado_adicional:
                return _q2(salida.valor_acordado_adicional)
            # Sin pk (finalización aún no guardada, p. ej. al volver a mostrar
            # el formulario con errores) todavía no hay avisos que consultar.
            if salida and salida.pk:
                revision_pendiente = (
                    salida.notificaciones_asesora
                    .filter(tipo='revision_pendiente')
                    .order_by('-creado')
                    .first()
                )
                if revision_pendiente:
                    return _q2(revision_pendiente.valor_acordado)
            if self.diagnostico_inmediato == 'si':
                # Si el diagnóstico fue inmediato, ya se cobró como valor adicional, no debe nada en la salida.
                return Decimal('0.00')
            # Si se le cobró un valor final al salir, ese es el costo real de revisión
            if salida and salida.valor_final_cobrado is not None:
                return _q2(salida.valor_final_cobrado)
            
            # NUEVO: Si no se pudo reparar, no se cobra diagnóstico (es gratuito).
            if salida and salida.estado_reparacion == 'no_reparable':
                return Decimal('0.00')

            return _q2(self.valor_diagnostico or Decimal('0.00'))
        valor_reparacion = self.valor_acordado or Decimal('0.00')
        if salida and salida.tiene_valor_acordado_adicional:
            valor_reparacion += salida.valor_acordado_adicional
        return _q2(valor_reparacion)

    @property
    def adicional_suma_al_valor_acordado(self):
        """
        True cuando el valor acordado se muestra como «base + adicional».
        Si la reparación se canceló o salió por revisión, el cobro ya no es
        esa suma (ver valor_servicio_a_cobrar), así que no se desglosa.
        """
        salida = self._salida_relacionada()
        return (
            salida is not None
            and salida.tiene_valor_acordado_adicional
            and self.estado != 'cortesia'
            and not self.reparacion_cancelada
        )

    @property
    def pago_con_retencion(self):
        """True si algún pago del equipo (abono o pago final) se facturó con retención."""
        salida = self._salida_relacionada()
        if salida is not None and salida.tiene_retencion:
            return True
        if self.pk is None:
            return False
        return self.abonos.filter(
            factura_realizada='si',
            aplica_retencion='si',
            valor_con_retencion__isnull=False,
        ).exists()

    @property
    def bodegaje_cobrado_en_abonos(self):
        """
        Bodegaje que se decidió cobrar en los abonos (opción «Sí» o valor propio).
        Ese dinero entra en total_abonado, así que también forma parte de lo que
        el cliente debe pagar; sin esto el saldo quedaba en negativo.
        """
        if self.pk is None:
            return Decimal('0.00')
        return _q2(sum(
            (
                abono.bodegaje_monto_aplicado or Decimal('0.00')
                for abono in self.abonos.all()
                if abono.bodegaje_decision == 'si'
            ),
            Decimal('0.00'),
        ))

    @property
    def valor_total_con_bodegaje(self):
        """Valor del servicio más el bodegaje que se decidió cobrar."""
        return _q2(self.valor_efectivo_a_cobrar + self.bodegaje_cobrado_en_abonos)

    @property
    def diferencia(self):
        """
        Saldo pendiente.
        Si el cliente no quiso reparar o no se pudo reparar, el saldo se calcula
        sobre el valor del diagnóstico, no sobre el valor acordado original.
        El bodegaje cobrado en abonos se suma a lo que debe el cliente.
        """
        return _q2(self.valor_total_con_bodegaje - self.total_abonado)

    @property
    def saldo_a_favor(self):
        """Lo que el cliente pagó de más sobre lo que se le cobra."""
        return max(-self.diferencia, Decimal('0.00'))

    @property
    def bodegaje_pendiente(self):
        """
        Bodegaje acumulado del equipo que aún NO tiene una decisión tomada.
        Devuelve Decimal('0.00') si no aplica o si ya se decidió (cobrar/perdonar).

        Se calcula al vuelo: día a día crece mientras el cliente no venga.
        Una vez que se congela (bodegaje_dias_congelado is not None), ya se
        tomó la decisión y deja de mostrarse como pendiente — aunque el
        cliente todavía no haya retirado físicamente, o ya lo haya hecho.
        """
        if not self.tiene_salida:
            return Decimal('0.00')
        salida = self.salida
        # Si ya se decidió (cobrar o perdonar), el bodegaje está cerrado.
        if salida.bodegaje_dias_congelado is not None:
            return Decimal('0.00')
        # Si el cliente ya retiró pero NO se congeló el bodegaje, todavía
        # queda pendiente decidir qué hacer con él (cobrarlo o perdonarlo),
        # así que lo seguimos mostrando como pendiente.
        bod = salida.calcular_bodegaje()
        if not bod['aplica']:
            return Decimal('0.00')
        return _q2(bod['monto'])

    @property
    def bodegaje_dias_pendiente(self):
        """
        Días de bodegaje cobrable acumulados (al vuelo). Igual lógica que
        `bodegaje_pendiente` pero devuelve los días en lugar del monto.
        Útil para mostrar '$X (N días)' en los diálogos de retiro.
        """
        if not self.tiene_salida:
            return 0
        salida = self.salida
        if salida.bodegaje_dias_congelado is not None:
            return 0
        bod = salida.calcular_bodegaje()
        if not bod['aplica']:
            return 0
        return bod['dias']

    @property
    def diferencia_con_bodegaje(self):
        """
        Saldo del cliente incluyendo el bodegaje acumulado.
        Esto es lo que se le cobraría hoy si decide retirar el equipo
        y se aplica el bodegaje. Útil en el listado de Pagos.
        """
        return _q2(self.diferencia + self.bodegaje_pendiente)

    @property
    def estado_pago(self):
        if self.estado == 'cortesia' and not self.valor_domicilio_aplicable:
            return 'Cortesía'

        # Si aún no hay valor acordado (es nulo) y la reparación no fue cancelada
        if self.valor_acordado is None and not self.reparacion_cancelada:
            return 'Pendiente'

        base = self.valor_total_con_bodegaje
        if base <= 0:
            return 'Pagado'
        if self.diferencia <= 0:
            return 'Pagado'
        if self.total_abonado > 0:
            return 'Parcial'
        return 'Pendiente'

    @property
    def tiene_salida(self):
        return hasattr(self, 'salida')

    @property
    def retirado_por_cliente(self):
        salida = self._salida_relacionada()
        if salida is None:
            return False
        return salida.cliente_ya_retiro or salida.estado_reparacion == 'retirado'

    @property
    def chatarrizado(self):
        """¿Su finalización es Chatarrización? La hoja lo dice así, en vez de
        «retirado por el cliente». Donados y comprados conservan su estado."""
        salida = self._salida_relacionada()
        return salida is not None and salida.estado_reparacion == 'chatarrerizacion'

    @property
    def es_ingreso_garantia(self):
        """¿Este ingreso es la garantía de otro equipo? Su salida reparada
        debe quedar como «Garantía finalizada», no como reparado."""
        return bool(
            self.estado == 'garantia'
            or self.equipo_garantia_id
            or (self.equipo_garantia_manual or '').strip()
        )

    # Código de equipo escrito a mano en «Equipo de garantía»: G1277, U-1075…
    _CODIGO_GARANTIA_MANUAL_RE = re.compile(r'(?<![A-Za-z0-9])([GgUu])\s*-?\s*(\d{1,7})(?!\d)')

    def ingreso_garantia_original(self):
        """Equipo original al que se le aplica esta garantía: el elegido en la
        lista o, si se escribió el código a mano, el equipo de ese código del
        mismo cliente. None si no está en el sistema."""
        if self.equipo_garantia_id:
            return self.equipo_garantia
        coincidencia = self._CODIGO_GARANTIA_MANUAL_RE.search(self.equipo_garantia_manual or '')
        if not coincidencia:
            return None
        sede = {'G': 'guayaquil', 'U': 'quito'}[coincidencia.group(1).upper()]
        return (
            IngresoEquipo.objects
            .filter(sede=sede, numero_equipo=int(coincidencia.group(2)), cliente_id=self.cliente_id)
            .exclude(pk=self.pk)
            .first()
        )

    def tecnico_original_garantia_id(self):
        """Técnico que reparó el equipo original (el de su salida o, si no
        tiene, su técnico encargado). A él se le restan los puntos de la
        garantía. None si no se encuentra el equipo original."""
        original = self.ingreso_garantia_original()
        if original is None:
            return None
        salida_original = SalidaEquipo.objects.filter(ingreso=original).only('tecnico_reparo_id').first()
        if salida_original and salida_original.tecnico_reparo_id:
            return salida_original.tecnico_reparo_id
        return original.tecnico_encargado_id

    @property
    def equipo_garantia_referencia(self):
        if self.equipo_garantia_id and self.equipo_garantia:
            return self.equipo_garantia.codigo_equipo
        return (self.equipo_garantia_manual or '').strip()

    def save(self, *args, **kwargs):
        estado_anterior = None
        subestado_anterior = None
        if self.pk:
            try:
                anterior = type(self).objects.only(
                    'estado',
                    'subestado_reparacion',
                    'fecha_alerta_reparacion',
                ).get(pk=self.pk)
                estado_anterior = anterior.estado
                subestado_anterior = anterior.subestado_reparacion
            except type(self).DoesNotExist:
                pass

        if not self.numero_equipo:
            self.numero_equipo = IngresoEquipo.siguiente_numero_equipo(self.sede)
        if self.estado == 'cortesia':
            self.valor_acordado = Decimal('0.00')
            self.diagnostico_inmediato = 'no'
            self.valor_diagnostico = Decimal('0.00')
            self.abono_anticipo = Decimal('0.00')

            update_fields = kwargs.get('update_fields')
            if update_fields is not None:
                kwargs['update_fields'] = set(update_fields) | {
                    'valor_acordado',
                    'diagnostico_inmediato',
                    'valor_diagnostico',
                    'abono_anticipo',
                }
        # Si el equipo ya no está en estado "ingresado", reactivamos la alerta
        # (el silenciado solo tiene sentido mientras el equipo está pendiente).
        if self.estado != 'ingresado' and self.diagnostico_silenciado:
            self.diagnostico_silenciado = False

        en_alerta_reparacion = (
            self.estado == 'en_reparacion'
            and self.subestado_reparacion in SUBESTADOS_ALERTA_REPARACION
        )
        cambio_estado_reparacion = (
            estado_anterior != self.estado
            or subestado_anterior != self.subestado_reparacion
        )
        actualizar_fecha_alerta = False
        if en_alerta_reparacion:
            if not self.fecha_alerta_reparacion or (self.pk and cambio_estado_reparacion):
                self.fecha_alerta_reparacion = date.today()
                actualizar_fecha_alerta = True
        elif self.fecha_alerta_reparacion:
            self.fecha_alerta_reparacion = None
            actualizar_fecha_alerta = True

        if actualizar_fecha_alerta:
            update_fields = kwargs.get('update_fields')
            if update_fields is not None:
                kwargs['update_fields'] = set(update_fields) | {'fecha_alerta_reparacion'}

        # Desde cuándo está En reparación, sin reiniciar al cambiar de subestado.
        actualizar_inicio_reparacion = False
        if self.estado == 'en_reparacion':
            if not self.fecha_inicio_reparacion or (self.pk and estado_anterior != 'en_reparacion'):
                self.fecha_inicio_reparacion = date.today()
                actualizar_inicio_reparacion = True
        elif self.fecha_inicio_reparacion:
            self.fecha_inicio_reparacion = None
            actualizar_inicio_reparacion = True
        if actualizar_inicio_reparacion:
            update_fields = kwargs.get('update_fields')
            if update_fields is not None:
                kwargs['update_fields'] = set(update_fields) | {'fecha_inicio_reparacion'}
        super().save(*args, **kwargs)
        # Si cambió a qué equipo se le aplica la garantía, su salida de
        # garantía resta al técnico del nuevo equipo original.
        SalidaEquipo.recalcular_tecnico_garantia(
            SalidaEquipo.objects.filter(ingreso=self, estado_reparacion__in=SalidaEquipo.ESTADOS_GARANTIA)
        )

    def __str__(self):
        return f'Equipo {self.codigo_equipo} — {self.cliente.nombres} ({self.tipo_equipo_display})'


# ─────────────────────────────────────────────────────────
# Observaciones del equipo (historial con fecha y autor)
# ─────────────────────────────────────────────────────────

class VentanaObservacionVista(models.Model):
    """
    La ventana «¿Deseas actualizar la observación?» sale una sola vez por
    persona cuando el equipo cumple 5 días En reparación. `desde` es la
    fecha_inicio_reparacion de ese periodo: si el equipo sale y vuelve a
    entrar a reparación, cuenta de nuevo.
    """
    usuario = models.ForeignKey(
        'auth.User', on_delete=models.CASCADE,
        related_name='ventanas_observacion_vistas',
    )
    ingreso = models.ForeignKey(
        'IngresoEquipo', on_delete=models.CASCADE,
        related_name='ventanas_observacion_vistas',
    )
    desde = models.DateField(verbose_name='En reparación desde')
    creado = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = 'Ventana de observación vista'
        verbose_name_plural = 'Ventanas de observación vistas'
        constraints = [
            models.UniqueConstraint(
                fields=['usuario', 'ingreso', 'desde'],
                name='uniq_ventana_observacion_vista',
            ),
        ]


class ObservacionEquipo(models.Model):
    """
    Observación escrita sobre un equipo: al registrarlo (¿Desea agregar una
    observación? → Sí) o mientras sigue en reparación. Cada actualización
    queda como un registro nuevo, así se conserva el historial con fecha.
    """
    ingreso = models.ForeignKey(
        IngresoEquipo, on_delete=models.CASCADE,
        related_name='observaciones',
        verbose_name='Equipo',
    )
    texto = models.TextField(verbose_name='Observación')
    autor = models.ForeignKey(
        'auth.User', on_delete=models.SET_NULL,
        null=True, blank=True,
        related_name='observaciones_equipo',
        verbose_name='Escrita por',
    )
    estado_texto = models.CharField(
        max_length=120, blank=True,
        verbose_name='Estado del equipo en ese momento',
    )
    creado = models.DateTimeField(default=timezone.now, verbose_name='Fecha')

    class Meta:
        verbose_name = 'Observación de equipo'
        verbose_name_plural = 'Observaciones de equipos'
        ordering = ['-creado', '-pk']

    @property
    def autor_nombre(self):
        u = self.autor
        if not u:
            return ''
        return (f'{u.first_name} {u.last_name}'.strip()) or u.username

    def __str__(self):
        return f'Observación {self.ingreso.codigo_equipo} — {self.creado:%d/%m/%Y %H:%M}'


# ─────────────────────────────────────────────────────────
# Productos de inventario incluidos en una venta
# ─────────────────────────────────────────────────────────

class VentaInventarioItem(models.Model):
    """Relación entre una venta y las unidades descontadas del inventario."""

    venta = models.ForeignKey(
        IngresoEquipo,
        on_delete=models.CASCADE,
        related_name='productos_inventario',
        verbose_name='Venta',
    )
    inventario_item = models.ForeignKey(
        InventarioItem,
        on_delete=models.PROTECT,
        related_name='ventas_asociadas',
        verbose_name='Producto de inventario',
    )
    cantidad = models.PositiveIntegerField(verbose_name='Cantidad vendida')
    observacion = models.TextField(
        blank=True,
        verbose_name='Observación',
        help_text='Nota opcional de este producto dentro de la venta.',
    )
    creado = models.DateTimeField(auto_now_add=True)
    actualizado = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = 'Producto de inventario vendido'
        verbose_name_plural = 'Productos de inventario vendidos'
        ordering = ['creado', 'pk']
        constraints = [
            models.UniqueConstraint(
                fields=['venta', 'inventario_item'],
                name='uniq_producto_inventario_por_venta',
            ),
        ]

    def __str__(self):
        return f'{self.venta.codigo_equipo} — {self.inventario_item.producto} x {self.cantidad}'


# ─────────────────────────────────────────────────────────
# Abonos parciales (pagos por reparación)
# ─────────────────────────────────────────────────────────

class Abono(RetencionFactura):
    """
    Cada pago parcial que hace el cliente para su reparación.
    El primer pago suele estar en `IngresoEquipo.abono_anticipo`;
    luego se registran aquí los pagos posteriores.
    """

    METODOS_PAGO = [
        ('efectivo', 'Efectivo'),
        ('transferencia', 'Transferencia bancaria'),
        ('tarjeta', 'Tarjeta de crédito / Débito'),
        ('mixto', 'Pago Mixto'),
    ]

    BANCOS = [
        ('pichincha', 'Banco Pichincha'),
        ('guayaquil', 'Banco Guayaquil'),
        ('produbanco', 'Produbanco'),
        ('pacifico', 'Banco Pacífico'),
        ('interbancaria', 'Interbancaria'),
        ('otro', 'Otro banco'),
    ]

    TARJETAS_APPS = [
        ('payphone', 'Payphone'),
        ('deuna', 'Deuna'),
    ]

    FACTURA_OPCIONES = [
        ('no', 'No'),
        ('si', 'Sí'),
    ]

    BODEGAJE_DECISION = [
        ('na', 'No aplica (sin bodegaje pendiente)'),
        ('si', 'Sí — aplicar bodegaje (sumar al monto)'),
        ('no', 'No — perdonar bodegaje'),
    ]

    ingreso = models.ForeignKey(
        IngresoEquipo, on_delete=models.CASCADE,
        related_name='abonos',
        verbose_name='Equipo / Ingreso',
    )
    fecha = models.DateField(
        verbose_name='Fecha del abono',
    )
    monto = models.DecimalField(
        max_digits=10, decimal_places=2,
        verbose_name='Monto (USD)',
    )
    metodo = models.CharField(
        max_length=20, choices=METODOS_PAGO, default='efectivo',
        verbose_name='Método de pago',
    )
    banco = models.CharField(
        max_length=20, choices=BANCOS, blank=True,
        verbose_name='Banco',
    )
    banco_otro = models.CharField(
        max_length=100, blank=True,
        verbose_name='Banco (otro)',
        help_text='Completar solo si elegiste "Otro banco".',
    )
    tarjeta_app = models.CharField(
        max_length=20, choices=TARJETAS_APPS, blank=True,
        verbose_name='Tarjeta / App',
        help_text='Solo cuando el método es Tarjeta o Payphone.',
    )
    comprobante_url = models.URLField(
        blank=True,
        verbose_name='Link del comprobante',
        help_text='URL del comprobante de transferencia (Google Drive, WhatsApp, etc.).',
    )
    numero_recibo = models.CharField(
        max_length=30, unique=True, blank=True,
        verbose_name='Número de recibo',
        help_text='Si se deja vacío, se genera automáticamente (REC-0001, REC-0002…).'
    )
    observaciones = models.TextField(blank=True)
    # ── Factura ──────────────────────────────────────────
    factura_realizada = models.CharField(
        max_length=2, choices=FACTURA_OPCIONES, default='no',
        verbose_name='¿Factura realizada?',
    )
    factura_nombres = models.CharField(
        max_length=100, blank=True, verbose_name='Nombres (factura)',
    )
    factura_apellidos = models.CharField(
        max_length=100, blank=True, verbose_name='Apellidos (factura)',
    )
    factura_cedula = models.CharField(
        max_length=20, blank=True, verbose_name='Cédula / RUC (factura)',
    )
    factura_correo = models.EmailField(
        blank=True, verbose_name='Correo electrónico (factura)',
    )

    # ── Decisión sobre el bodegaje al momento del abono ──
    # Si el equipo tiene bodegaje pendiente, en cada abono se puede:
    #   - Aplicar (cobrar): el cliente paga también el bodegaje.
    #   - Perdonar: la empresa decide no cobrarlo y se cierra a 0.
    bodegaje_decision = models.CharField(
        max_length=2, choices=BODEGAJE_DECISION, default='na',
        verbose_name='Decisión de bodegaje',
        help_text='Si el equipo tenía bodegaje pendiente al momento del abono.',
    )
    bodegaje_monto_aplicado = models.DecimalField(
        max_digits=10, decimal_places=2,
        default=Decimal('0.00'),
        verbose_name='Monto de bodegaje aplicado (USD)',
        help_text='Monto del bodegaje incluido en este abono (si decisión = "si").',
    )

    registrado_por = models.ForeignKey(
        'auth.User', on_delete=models.SET_NULL,
        null=True, blank=True, related_name='abonos_registrados',
    )
    creado = models.DateTimeField(auto_now_add=True)
    actualizado = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = 'Abono'
        verbose_name_plural = 'Abonos'
        ordering = ['-fecha', '-creado']

    @staticmethod
    def generar_numero_recibo():
        """Genera el siguiente número de recibo correlativo: REC-0001, REC-0002…"""
        ultimo = Abono.objects.filter(
            numero_recibo__startswith='REC-'
        ).order_by('-numero_recibo').first()
        if ultimo and ultimo.numero_recibo[4:].isdigit():
            siguiente = int(ultimo.numero_recibo[4:]) + 1
        else:
            siguiente = 1
        return f'REC-{siguiente:04d}'

    def save(self, *args, **kwargs):
        if not self.numero_recibo:
            self.numero_recibo = Abono.generar_numero_recibo()
        super().save(*args, **kwargs)
        # Si en este abono se decidió aplicar o perdonar el bodegaje,
        # cerramos el bodegaje en la salida del equipo para que ya no
        # siga acumulando ni se vuelva a mostrar como pendiente.
        self._cerrar_bodegaje_si_corresponde()

    def _cerrar_bodegaje_si_corresponde(self):
        """
        Si la decisión sobre bodegaje fue tomada en este abono ('si' o 'no'),
        congela el bodegaje en la salida del equipo:
          - bodegaje_decision='si' → bodegaje marcado como cobrado (aplicado).
          - bodegaje_decision='no' → bodegaje perdonado (no cobrado, monto=0).
        En ambos casos el bodegaje deja de acumularse día a día.
        NO marca al equipo como "retirado": eso es una acción separada.
        """
        if self.bodegaje_decision not in ('si', 'no'):
            return
        ingreso = self.ingreso
        if not ingreso or not getattr(ingreso, 'salida', None):
            return
        salida = ingreso.salida

        if self.bodegaje_decision == 'si':
            # Cobrado: marcar como aplicado y registrar el monto cobrado.
            # Si el cliente AÚN no retiró, calculamos los días al vuelo.
            # Si YA retiró, conservamos los días que ya quedaron congelados
            # (no se recalculan) y solo sincronizamos el monto y el flag,
            # para que la lista de salidas muestre "cobrado" correctamente.
            if not salida.cliente_ya_retiro:
                salida.bodegaje_dias_congelado = salida.calcular_bodegaje().get('dias', 0)
            elif salida.bodegaje_dias_congelado is None:
                salida.bodegaje_dias_congelado = 0
            salida.bodegaje_monto_congelado = self.bodegaje_monto_aplicado or Decimal('0.00')
            salida.bodegaje_aplicado_al_pago = True
        else:
            # Perdonado: congelar a 0 días / 0 monto, no aplicado.
            salida.bodegaje_dias_congelado = 0
            salida.bodegaje_monto_congelado = Decimal('0.00')
            salida.bodegaje_aplicado_al_pago = False

        salida.save(update_fields=[
            'bodegaje_dias_congelado',
            'bodegaje_monto_congelado',
            'bodegaje_aplicado_al_pago',
            'actualizado',
        ])

    def __str__(self):
        return f'{self.numero_recibo} — ${self.monto} ({self.fecha})'


# ─────────────────────────────────────────────────────────
# Salida de equipo
# ─────────────────────────────────────────────────────────

class SalidaEquipo(RetencionFactura):
    """
    Documento de salida del equipo cuando se entrega al cliente.

    El técnico NO necesita rellenar todo el formulario otra vez: la mayoría
    de la información ya está en el IngresoEquipo. Aquí solo se marca el
    estado final (retiro positivo, no reparable, etc.) y se completan los
    datos del cierre.
    """

    ESTADO_REPARACION = [
        ('pendiente_retiro', '⏳ Reparado — pendiente de retiro'),
        ('revision', '🔎 Revisión'),
        ('cliente_no_acepta', '🚫 Cliente no quiso reparar'),
        ('no_reparable', '❌ No se pudo reparar'),
        ('garantia', '🛡 Garantía finalizada'),
        ('garantia_fallos_adicionales', '🛡 Garantía finalizada + fallos adicionales'),
        ('cortesia', 'Equipo de cortesía finalizado'),
        ('retirado', '✅ Salió de la oficina'),
        ('chatarrerizacion', '♻️ Chatarrización'),
    ]

    # Subcategoría obligatoria cuando el resultado es Revisión. El cobro sigue
    # siendo el de Revisión; para puntos y ranking, «No se pudo reparar» y
    # «Cliente no quiso reparar» cuentan como esos estados y «Equipo de
    # prueba» es neutro (ver gamificacion.estado_para_puntos).
    SUBESTADO_REVISION = [
        ('equipo_prueba', '🧪 Equipo en prueba (test)'),
        ('no_reparable', '❌ No se pudo reparar'),
        ('sin_repuesto', '📦 No se pudo reparar por falta de repuesto'),
        ('cliente_no_acepta', '🚫 Cliente no quiso reparar'),
    ]

    # Equipo a domicilio finalizado en casa del cliente: se guarda con el estado
    # de siempre (para puntos, ranking y totales) y la marca
    # finalizado_a_domicilio. El equipo nunca queda en la oficina.
    ESTADOS_DOMICILIO = [
        ('reparado', 'retirado', '✅ Reparado — equipo finalizado (a domicilio)'),
        ('no_reparable', 'no_reparable', '❌ No se pudo reparar (a domicilio)'),
        ('cliente_no_acepta', 'cliente_no_acepta', '🚫 No quiso reparar (a domicilio)'),
    ]
    ESTADOS_DOMICILIO_SIN_REPARAR = ('no_reparable', 'cliente_no_acepta')

    SI_NO = [
        ('si', 'Sí'),
        ('no', 'No'),
    ]

    METODOS_PAGO_FINAL = [
        ('efectivo', 'Efectivo'),
        ('transferencia', 'Transferencia bancaria'),
        ('tarjeta', 'Tarjeta de crédito/débito'),
        ('mixto', 'Pago mixto (2 métodos)'),
        ('cortesia', 'Cortesía / sin cobro'),
        ('sin_pago', 'Sin pago (no aplica)'),
    ]

    ingreso = models.OneToOneField(
        IngresoEquipo, on_delete=models.PROTECT,
        related_name='salida',
        verbose_name='Equipo finalizado',
    )

    # ── Fechas ───────────────────────────────────────────
    fecha_salida = models.DateField(
        verbose_name='Fecha de finalización',
    )

    # ── Estado del trabajo (LO MÁS IMPORTANTE) ───────────
    estado_reparacion = models.CharField(
        max_length=30, choices=ESTADO_REPARACION,
        verbose_name='Resultado final del equipo',
        help_text='¿Cómo termina este equipo? La opción más común es "Reparado — pendiente de retiro".'
    )
    subestado_revision = models.CharField(
        max_length=20, choices=SUBESTADO_REVISION, blank=True, default='',
        verbose_name='Subcategoría de revisión',
        help_text='Solo aplica cuando el resultado es Revisión.',
    )
    fecha_subestado_revision = models.DateTimeField(
        null=True, blank=True,
        verbose_name='Subcategoría de revisión desde',
        help_text='Se actualiza sola cada vez que cambia la subcategoría de revisión.',
    )
    fecha_fin_prueba = models.DateField(
        null=True, blank=True, editable=False,
        verbose_name='Salió de Equipo en prueba el',
        help_text='Se llena sola. Desde esta fecha cuentan los días de gracia del bodegaje.',
    )
    finalizado_a_domicilio = models.BooleanField(
        default=False,
        verbose_name='Finalizado a domicilio',
        help_text='El equipo se finalizó en casa del cliente: no pasa por la oficina '
                  'ni queda pendiente de retiro.',
    )

    # ── Técnico que REPARÓ el equipo (se declara en la salida) ───────────
    # Es el responsable real de la reparación: el técnico seleccionado en la
    # salida asume el resultado. Este técnico —NO el que hizo el
    # ingreso— es el que suma/resta puntos y sube de nivel según el resultado
    # (salida buena = suma, salida mala = resta). Es obligatorio en el
    # formulario; se deja nullable a nivel de BD solo para no romper salidas
    # antiguas y para la hoja móvil (donde se toma automáticamente al técnico
    # que la marca desde su celular).
    tecnico_reparo = models.ForeignKey(
        'auth.User', on_delete=models.PROTECT,
        null=True, blank=True,
        related_name='salidas_como_tecnico',
        limit_choices_to={'is_active': True},
        verbose_name='Técnico que reparó',
        help_text='Técnico responsable de la reparación. Este dato define quién '
                  'recibe el resultado positivo o negativo de la finalización.',
    )
    # En una garantía finalizada los puntos (−4) no son de quien la reparó,
    # sino del técnico que reparó el equipo original. Se calcula al guardar.
    tecnico_garantia_original = models.ForeignKey(
        'auth.User', on_delete=models.SET_NULL,
        null=True, blank=True, editable=False,
        related_name='garantias_de_sus_equipos',
        verbose_name='Técnico del equipo original (garantía)',
    )

    # ── Observaciones (opcionales, casi siempre vacío en retiros normales)
    observaciones = models.TextField(
        blank=True,
        verbose_name='Observaciones del cierre',
        help_text='Solo si necesitas anotar algo sobre la entrega. '
                  'En retiros normales puedes dejarlo vacío.',
    )

    # ── Garantía y cobro final ───────────────────────────
    garantia_dias = models.PositiveIntegerField(
        default=0,
        verbose_name='Garantía (días)',
        help_text='Días de garantía sobre el trabajo realizado.'
    )
    valor_final_cobrado = models.DecimalField(
        max_digits=10, decimal_places=2,
        default=Decimal('0.00'),
        verbose_name='Valor cobrado al finalizar (USD)',
        help_text='Si ya está totalmente pagado, puedes dejar 0.'
    )
    valor_acordado_revision = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        null=True,
        blank=True,
        verbose_name='Valor acordado por revisión (USD)',
        help_text='Solo aplica cuando el estado de salida es Revisión.',
    )
    aplica_valor_acordado_adicional = models.CharField(
        max_length=2,
        choices=SI_NO,
        default='no',
        verbose_name='¿Aplica un valor acordado adicional?',
        help_text='Aplica a equipos pendientes de retiro y a cierres sin reparación.',
    )
    valor_acordado_adicional = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        default=Decimal('0.00'),
        verbose_name='Valor acordado adicional (USD)',
        help_text='Cobro adicional opcional acordado al finalizar el equipo.',
    )
    motivo_valor_acordado_adicional = models.TextField(
        blank=True,
        verbose_name='Motivo del valor acordado adicional',
        help_text='Explicación del motivo por el que se acordó el valor adicional.',
    )
    metodo_pago_final = models.CharField(
        max_length=20, choices=METODOS_PAGO_FINAL, default='efectivo',
        verbose_name='Método de pago del saldo final',
    )
    banco = models.CharField(
        max_length=20, choices=[
            ('pichincha', 'Banco Pichincha'),
            ('guayaquil', 'Banco Guayaquil'),
            ('produbanco', 'Produbanco'),
            ('pacifico', 'Banco Pacífico'),
            ('interbancaria', 'Interbancaria'),
            ('otro', 'Otro banco'),
        ], blank=True,
        verbose_name='Banco',
    )
    banco_otro = models.CharField(
        max_length=100, blank=True,
        verbose_name='Banco (otro)',
        help_text='Completar solo si elegiste "Otro banco".',
    )
    tarjeta_app = models.CharField(
        max_length=20, choices=[
            ('payphone', 'Payphone'),
            ('deuna', 'Deuna'),
        ], blank=True,
        verbose_name='Tarjeta / App',
        help_text='Solo cuando el método es Tarjeta o Payphone.',
    )
    comprobante_url = models.URLField(
        blank=True,
        verbose_name='Link del comprobante',
        help_text='URL del comprobante de transferencia (Google Drive, WhatsApp, etc.).',
    )
    numero_recibo = models.CharField(
        max_length=30, blank=True,
        verbose_name='Número de recibo',
        help_text='Si se deja vacío y hay un cobro, se genera automáticamente.'
    )

    # ── Pago mixto (aplica si metodo_pago_final es 'mixto') ─────────────
    monto_1 = models.DecimalField(
        max_digits=10, decimal_places=2, null=True, blank=True,
        verbose_name='Monto 1'
    )
    metodo_1 = models.CharField(
        max_length=20, choices=METODOS_PAGO_FINAL, blank=True,
        verbose_name='Método 1'
    )
    banco_1 = models.CharField(
        max_length=20, choices=[
            ('pichincha', 'Banco Pichincha'),
            ('guayaquil', 'Banco Guayaquil'),
            ('produbanco', 'Produbanco'),
            ('pacifico', 'Banco Pacífico'),
            ('interbancaria', 'Interbancaria'),
            ('otro', 'Otro banco'),
        ], blank=True,
        verbose_name='Banco 1'
    )

    monto_2 = models.DecimalField(
        max_digits=10, decimal_places=2, null=True, blank=True,
        verbose_name='Monto 2'
    )
    metodo_2 = models.CharField(
        max_length=20, choices=METODOS_PAGO_FINAL, blank=True,
        verbose_name='Método 2'
    )
    banco_2 = models.CharField(
        max_length=20, choices=[
            ('pichincha', 'Banco Pichincha'),
            ('guayaquil', 'Banco Guayaquil'),
            ('produbanco', 'Produbanco'),
            ('pacifico', 'Banco Pacífico'),
            ('interbancaria', 'Interbancaria'),
            ('otro', 'Otro banco'),
        ], blank=True,
        verbose_name='Banco 2'
    )

    # ── Factura ──────────────────────────────────────────
    factura_realizada = models.CharField(
        max_length=2, choices=SI_NO, default='no',
        verbose_name='¿Factura realizada?',
    )
    factura_nombres = models.CharField(
        max_length=100, blank=True, verbose_name='Nombres (factura)',
    )
    factura_apellidos = models.CharField(
        max_length=100, blank=True, verbose_name='Apellidos (factura)',
    )
    factura_cedula = models.CharField(
        max_length=20, blank=True, verbose_name='Cédula / RUC (factura)',
    )
    factura_correo = models.EmailField(
        blank=True, verbose_name='Correo electrónico',
    )
    # Aviso a la asesora para que realice la factura (ver aviso_factura.py).
    factura_asesora = models.ForeignKey(
        'auth.User',
        on_delete=models.SET_NULL,
        null=True, blank=True,
        related_name='salidas_factura_asesora',
        verbose_name='Asesora notificada para la factura',
    )
    factura_notificada_en = models.DateTimeField(
        null=True, blank=True,
        verbose_name='Último aviso de factura a la asesora',
    )

    # ── Repuestos usados (solo lo ve el administrador) ───
    # El técnico declara al finalizar si gastó en repuestos para dejar el
    # equipo operativo. No sale en el PDF del cliente. Genera solo su egreso
    # «Repuestos» en caja (Egreso.salida_repuesto) y se muestra en «Egresos de
    # producto con equipo» del Registro Administrativo.
    # Vacío = finalización anterior a esta pregunta (o hecha por otra vía).
    uso_repuestos = models.CharField(
        max_length=2, choices=SI_NO, blank=True, default='',
        verbose_name='¿Se usaron repuestos?',
    )
    costo_repuestos = models.DecimalField(
        max_digits=10, decimal_places=2, default=Decimal('0.00'),
        verbose_name='Gasto en repuestos (USD)',
        help_text='Valor total gastado en repuestos para dejar el equipo operativo.',
    )
    detalle_repuestos = models.CharField(
        max_length=200, blank=True,
        verbose_name='Repuestos usados',
        help_text='Nombre del repuesto o repuestos (ej.: Cabezal Epson L3150).',
    )
    # Payphone pasa a caja como egreso con tarjeta · Payphone.
    FORMAS_PAGO_REPUESTOS = [
        ('efectivo', 'Efectivo'),
        ('transferencia', 'Transferencia'),
        ('payphone', 'Payphone'),
    ]
    forma_pago_repuestos = models.CharField(
        max_length=15, blank=True, default='',
        choices=FORMAS_PAGO_REPUESTOS,
        verbose_name='Forma de pago del repuesto',
        help_text='Cómo pagó el técnico el repuesto que declaró (la asesora de caja lo ve).',
    )
    banco_repuestos = models.CharField(
        max_length=20, blank=True, default='', choices=IngresoEquipo.BANCOS,
        verbose_name='Banco de la transferencia del repuesto',
    )
    banco_otro_repuestos = models.CharField(
        max_length=100, blank=True, default='',
        verbose_name='Banco (otro) del repuesto',
        help_text='Completar solo si elegiste "Otro banco".',
    )

    @property
    def forma_pago_repuestos_texto(self):
        """«Efectivo», «Transferencia · Banco Pichincha» o «Payphone»."""
        forma = self.get_forma_pago_repuestos_display()
        if self.forma_pago_repuestos != 'transferencia':
            return forma
        banco = (self.banco_otro_repuestos if self.banco_repuestos == 'otro'
                 else self.get_banco_repuestos_display())
        return f'{forma} · {banco}' if banco else forma

    # ── Conformidad del cliente ──────────────────────────
    cliente_recibe_conforme = models.CharField(
        max_length=2, choices=SI_NO, default='si',
        verbose_name='Cliente recibe conforme',
    )

    # ── Cierre de bodegaje (cuando el cliente realmente viene a retirar) ──
    # Cuando se registra la salida, el equipo queda "entregado" en sistema,
    # pero puede que el cliente físicamente NO haya venido a retirarlo todavía.
    # Esto se confirma con "Cliente ya retiró" (botón aparte).
    fecha_retiro_real = models.DateField(
        null=True, blank=True,
        verbose_name='Fecha real en que el cliente retiró',
        help_text='Se llena cuando se confirma que el cliente ya vino. '
                  'Si está vacío, se sigue acumulando bodegaje día a día.',
    )
    retiro_confirmado_por = models.ForeignKey(
        'auth.User',
        on_delete=models.SET_NULL,
        null=True, blank=True,
        related_name='retiros_confirmados',
        verbose_name='Asesora a quien pertenece la salida',
        help_text='Asesora elegida al confirmar la salida de la oficina (salida de retiro).',
    )
    bodegaje_dias_congelado = models.PositiveIntegerField(
        null=True, blank=True,
        verbose_name='Días de bodegaje al cerrar',
    )
    bodegaje_monto_congelado = models.DecimalField(
        max_digits=10, decimal_places=2,
        null=True, blank=True,
        verbose_name='Monto de bodegaje al cerrar (USD)',
    )
    bodegaje_aplicado_al_pago = models.BooleanField(
        default=False,
        verbose_name='Bodegaje cobrado al cliente',
        help_text='Si está marcado, el monto de bodegaje fue sumado al total cobrado.',
    )
    bodegaje_silenciado = models.BooleanField(
        default=False,
        verbose_name='🔕 Alerta de bodegaje silenciada',
        help_text='Si está activo, este equipo no aparecerá en la alerta de bodegaje '
                  'del dashboard (pero el bodegaje sigue acumulándose).',
    )
    bodegaje_correo_enviado_en = models.DateTimeField(
        null=True, blank=True,
        verbose_name='Último aviso de bodegaje por correo',
        help_text='Se llena al enviar al cliente el aviso de retiro y bodegaje, '
                  'a mano o automático; el automático se repite cada 7 días.',
    )

    # ── Auditoría ────────────────────────────────────────
    registrado_por = models.ForeignKey(
        'auth.User', on_delete=models.SET_NULL,
        null=True, blank=True,
        related_name='salidas_registradas',
        verbose_name='Registrado por',
    )
    creado = models.DateTimeField(auto_now_add=True)
    actualizado = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = 'Equipo finalizado'
        verbose_name_plural = 'Equipos finalizados'
        ordering = ['-fecha_salida', '-creado']

    ESPERA_AVISO_FACTURA = timedelta(hours=24)

    @property
    def aviso_factura_disponible_en(self):
        """Desde cuándo se puede volver a avisar a la asesora de la factura."""
        if not self.factura_notificada_en:
            return None
        return self.factura_notificada_en + self.ESPERA_AVISO_FACTURA

    @property
    def muestra_aviso_factura(self):
        """La campanita de factura sale con factura Sí y una asesora asignada."""
        return self.factura_realizada == 'si' and bool(self.factura_asesora_id)

    @property
    def puede_reavisar_factura(self):
        """Se puede volver a avisar una vez cada 24 horas."""
        if not self.muestra_aviso_factura:
            return False
        disponible = self.aviso_factura_disponible_en
        return disponible is None or timezone.now() >= disponible

    @property
    def pago_mixto_partes(self):
        """Desglose legible de las dos partes del pago final mixto."""
        if self.metodo_pago_final != 'mixto':
            return []

        bancos = dict(self._meta.get_field('banco_1').choices)
        metodos = dict(self.METODOS_PAGO_FINAL)

        def armar_parte(numero, monto, metodo, banco):
            if not monto and not metodo:
                return None

            metodo_texto = metodos.get(metodo, metodo or '—')
            banco_texto = ''
            detalle = metodo_texto

            if metodo == 'transferencia':
                banco_texto = bancos.get(banco, banco or '')
                detalle = f'{metodo_texto} - {banco_texto}' if banco_texto else metodo_texto

            return {
                'numero': numero,
                'monto': _q2(monto or Decimal('0.00')),
                'metodo': metodo_texto,
                'banco': banco_texto,
                'detalle': detalle,
            }

        partes = [
            armar_parte(1, self.monto_1, self.metodo_1, self.banco_1),
            armar_parte(2, self.monto_2, self.metodo_2, self.banco_2),
        ]
        return [p for p in partes if p]

    def get_estado_reparacion_display(self):
        """Etiqueta del resultado; los cierres a domicilio dicen «(a domicilio)»."""
        clave = self.estado_domicilio_key
        if clave:
            return next(
                etiqueta
                for key, _estado, etiqueta in self.ESTADOS_DOMICILIO
                if key == clave
            )
        return dict(self.ESTADO_REPARACION).get(self.estado_reparacion, self.estado_reparacion)

    @property
    def estado_domicilio_key(self):
        """'reparado', 'no_reparable' o 'cliente_no_acepta' si se finalizó a domicilio."""
        if not self.finalizado_a_domicilio:
            return ''
        for clave, estado, _etiqueta in self.ESTADOS_DOMICILIO:
            if estado == self.estado_reparacion:
                return clave
        return ''

    @property
    def domicilio_sin_reparar(self):
        """No se pudo reparar / No quiso reparar a domicilio: solo se cobra el domicilio."""
        return self.estado_domicilio_key in self.ESTADOS_DOMICILIO_SIN_REPARAR

    @property
    def es_positivo(self):
        """¿La salida es positiva (cliente se llevó equipo reparado)?"""
        return self.estado_reparacion in (
            'garantia',
            'garantia_fallos_adicionales',
            'cortesia',
            'pendiente_retiro',
            'retirado',
        )

    @property
    def pendiente_de_retiro_fisico(self):
        """¿Está esperando que el cliente venga a retirar (cualquier resultado)?"""
        return self.estado_reparacion in (
            'garantia',
            'garantia_fallos_adicionales',
            'cortesia',
            'pendiente_retiro',
            'retirado',
            'cliente_no_acepta',
            'no_reparable',
            'revision',
        )

    @property
    def cliente_ya_retiro(self):
        """¿El cliente ya vino físicamente a retirar el equipo?"""
        return self.fecha_retiro_real is not None

    @property
    def sin_reparar_por_retirar(self):
        """¿Quedó sin reparar (también como subcategoría de Revisión) y sigue en la oficina?"""
        estado = self.subestado_revision if self.estado_reparacion == 'revision' else self.estado_reparacion
        return estado in ('no_reparable', 'sin_repuesto', 'cliente_no_acepta') and not self.cliente_ya_retiro

    @property
    def en_equipo_prueba(self):
        """¿Está en Revisión — Equipo en prueba (test)? No acumula bodegaje."""
        return self.estado_reparacion == 'revision' and self.subestado_revision == 'equipo_prueba'

    @property
    def fecha_inicio_bodegaje(self):
        """Desde cuándo cuentan los días de gracia: la fecha de finalización o,
        si el equipo pasó por Equipo en prueba, el día en que salió de ahí."""
        if self.fecha_fin_prueba and self.fecha_salida:
            return max(self.fecha_salida, self.fecha_fin_prueba)
        return self.fecha_salida

    @property
    def inicio_gracia_texto(self):
        """Desde cuándo corren los días de gracia, en palabras para el cliente."""
        if self.en_equipo_prueba:
            return 'el día en que el equipo salga de prueba'
        if self.fecha_inicio_bodegaje != self.fecha_salida:
            return f'el día en que el equipo salió de prueba ({self.fecha_inicio_bodegaje:%d/%m/%Y})'
        return 'la fecha de finalización'

    @property
    def estado_operativo_key(self):
        """Estado de ubicación que debe prevalecer en las pantallas operativas."""
        return 'retirado' if self.cliente_ya_retiro else self.estado_reparacion

    @property
    def estado_operativo_display(self):
        """Etiqueta de salida física sin perder el resultado técnico guardado."""
        if self.estado_domicilio_key:
            return self.get_estado_reparacion_display()
        return dict(self.ESTADO_REPARACION).get(
            self.estado_operativo_key,
            self.estado_operativo_key,
        )

    @property
    def tecnico_reparo_nombre(self):
        """Nombre del técnico responsable registrado en la salida."""
        u = self.tecnico_reparo
        if not u:
            return ''
        return (f'{u.first_name} {u.last_name}'.strip()) or u.username

    @property
    def tiene_valor_acordado_adicional(self):
        """Indica si esta salida conserva un cargo adicional válido."""
        return (
            self.aplica_valor_acordado_adicional == 'si'
            and (self.valor_acordado_adicional or Decimal('0.00')) > 0
        )

    def calcular_bodegaje(self, hoy=None, umbral=None, costo_dia=None):
        """
        Calcula el bodegaje acumulado al día de hoy (o al día indicado).

        Reglas:
          - Solo aplica a salidas POSITIVAS (cliente se llevaba equipo).
          - Solo aplica si el cliente NO ha venido a retirar todavía.
          - No aplica mientras esté en Equipo en prueba (test).
          - Empieza a cobrar pasados `umbral` días desde fecha_inicio_bodegaje.
          - Cobra `costo_dia` USD por día acumulado.

        Si la salida ya está cerrada (fecha_retiro_real != None),
        devuelve el monto congelado al momento del cierre.

        Devuelve un dict con: {'aplica', 'dias', 'monto'}.
        """
        from decimal import Decimal as D
        # Importar config local para evitar import circular
        from .alertas import COSTO_BODEGAJE_DIA, UMBRAL_DIAS_BODEGAJE

        if self.estado_reparacion == 'cortesia' or self.ingreso.estado == 'cortesia':
            return {'aplica': False, 'dias': 0, 'monto': D('0.00'), 'cerrado': False}
        
        if costo_dia is None:
            costo_dia = COSTO_BODEGAJE_DIA
        if umbral is None:
            umbral = UMBRAL_DIAS_BODEGAJE

        # Si ya se decidió y congeló el bodegaje, devolver lo congelado.
        if self.bodegaje_dias_congelado is not None:
            return {
                'aplica': True,
                'dias': self.bodegaje_dias_congelado or 0,
                'monto': self.bodegaje_monto_congelado or D('0.00'),
                'cerrado': True,
            }

        # Equipo en prueba: como en reparación, todavía no corre el bodegaje.
        if self.en_equipo_prueba:
            return {'aplica': False, 'dias': 0, 'monto': D('0.00'), 'cerrado': False}

        # Si el cliente ya retiró pero NO se congeló el bodegaje, calculamos
        # los días reales hasta la fecha de retiro (no hasta hoy), para no
        # seguir acumulando después de que físicamente se llevó el equipo.
        hoy_calc = hoy
        if self.cliente_ya_retiro and self.fecha_retiro_real:
            hoy_calc = self.fecha_retiro_real

        # Si no está esperando retiro (y no retiró), no aplica bodegaje
        if not self.pendiente_de_retiro_fisico and not self.cliente_ya_retiro:
            return {'aplica': False, 'dias': 0, 'monto': D('0.00'), 'cerrado': False}

        if hoy_calc is None:
            hoy_calc = date.today()
        if not self.fecha_salida:
            return {'aplica': False, 'dias': 0, 'monto': D('0.00'), 'cerrado': False}

        dias_pasados = (hoy_calc - self.fecha_inicio_bodegaje).days
        if dias_pasados < umbral:
            return {'aplica': False, 'dias': 0, 'monto': D('0.00'), 'cerrado': False}

        dias_cobro = dias_pasados - umbral + 1   # día 5 → 1 día, día 6 → 2, etc.
        monto = D(str(costo_dia)) * dias_cobro
        return {
            'aplica': True,
            'dias': dias_cobro,
            'monto': _q2(monto),
            'cerrado': False,
        }

    @classmethod
    def generar_numero_recibo(cls):
        ultimo = cls.objects.filter(numero_recibo__startswith='RECS-').order_by('-numero_recibo').first()
        if ultimo and ultimo.numero_recibo:
            try:
                siguiente = int(ultimo.numero_recibo[5:]) + 1
            except ValueError:
                siguiente = 1
        else:
            siguiente = 1
        return f'RECS-{siguiente:04d}'

    def save(self, *args, **kwargs):
        # Una salida física ya confirmada queda cerrada. Los cambios posteriores
        # (pagos, abonos, factura, reporte, etc.) no pueden devolverla a un estado
        # de taller. La única reapertura válida primero limpia fecha_retiro_real
        # desde la acción administrativa "Deshacer salida".
        estado_cerrado = None
        # A domicilio el equipo nunca estuvo en la oficina: su resultado se
        # puede corregir entre los estados a domicilio.
        if self.pk and self.fecha_retiro_real is not None and not self.finalizado_a_domicilio:
            anterior = (
                type(self).objects
                .filter(pk=self.pk)
                .values('fecha_retiro_real', 'estado_reparacion')
                .first()
            )
            if anterior and anterior['fecha_retiro_real'] is not None:
                estado_cerrado = anterior['estado_reparacion']

        # Corrige también el caso histórico contradictorio: fecha de retiro
        # confirmada junto con "pendiente de retiro".
        if estado_cerrado == 'pendiente_retiro':
            estado_cerrado = 'retirado'
        if estado_cerrado is not None:
            self.estado_reparacion = estado_cerrado
        elif (
            self.fecha_retiro_real is not None
            and self.estado_reparacion == 'pendiente_retiro'
        ):
            self.estado_reparacion = 'retirado'

        update_fields = kwargs.get('update_fields')
        if update_fields is not None and self.fecha_retiro_real is not None:
            kwargs['update_fields'] = set(update_fields) | {'estado_reparacion'}

        es_cortesia = (
            self.estado_reparacion == 'cortesia'
            or (self.ingreso_id and self.ingreso.estado == 'cortesia')
        )
        if es_cortesia:
            self.estado_reparacion = 'cortesia'
            self.valor_final_cobrado = Decimal('0.00')
            self.valor_acordado_revision = None
            self.metodo_pago_final = 'cortesia'
            self.numero_recibo = ''
            self.banco = ''
            self.banco_otro = ''
            self.tarjeta_app = ''
            self.comprobante_url = ''
            self.monto_1 = None
            self.metodo_1 = ''
            self.banco_1 = ''
            self.monto_2 = None
            self.metodo_2 = ''
            self.banco_2 = ''
            self.factura_realizada = 'no'
            self.factura_nombres = ''
            self.factura_apellidos = ''
            self.factura_cedula = ''
            self.factura_correo = ''

            update_fields = kwargs.get('update_fields')
            if update_fields is not None:
                kwargs['update_fields'] = set(update_fields) | {
                    'estado_reparacion',
                    'valor_final_cobrado',
                    'valor_acordado_revision',
                    'metodo_pago_final',
                    'numero_recibo',
                    'banco',
                    'banco_otro',
                    'tarjeta_app',
                    'comprobante_url',
                    'monto_1',
                    'metodo_1',
                    'banco_1',
                    'monto_2',
                    'metodo_2',
                    'banco_2',
                    'factura_realizada',
                    'factura_nombres',
                    'factura_apellidos',
                    'factura_cedula',
                    'factura_correo',
                }

        # Subcategoría de revisión: se limpia fuera de Revisión y su fecha
        # marca desde cuándo está en ella (alerta de Equipo de prueba).
        if self.estado_reparacion != 'revision':
            self.subestado_revision = ''
        subestado_anterior = None
        if self.pk:
            subestado_anterior = (
                type(self).objects
                .filter(pk=self.pk)
                .values_list('subestado_revision', flat=True)
                .first()
            )
        if not self.subestado_revision:
            self.fecha_subestado_revision = None
        elif self.subestado_revision != subestado_anterior or not self.fecha_subestado_revision:
            self.fecha_subestado_revision = timezone.now()
        # Al salir de Equipo en prueba arrancan los días de gracia del bodegaje.
        if subestado_anterior == 'equipo_prueba' and self.subestado_revision != 'equipo_prueba':
            self.fecha_fin_prueba = date.today()
        update_fields = kwargs.get('update_fields')
        if update_fields is not None:
            kwargs['update_fields'] = set(update_fields) | {
                'subestado_revision',
                'fecha_subestado_revision',
                'fecha_fin_prueba',
            }

        if self.valor_final_cobrado and self.valor_final_cobrado > 0 and not self.numero_recibo:
            self.numero_recibo = SalidaEquipo.generar_numero_recibo()
        # Sincronizar estado del ingreso al guardar la salida
        if self.ingreso_id:
            if self.estado_reparacion == 'cortesia':
                self.ingreso.estado = 'cortesia'
                self.ingreso.subestado_reparacion = ''
                self.ingreso.subestado_entregado = ''
            elif self.estado_reparacion in ('garantia', 'garantia_fallos_adicionales'):
                self.ingreso.estado = 'garantia'
            else:
                self.ingreso.estado = 'entregado'
                if self.estado_reparacion == 'cliente_no_acepta':
                    self.ingreso.subestado_entregado = 'no_quiso_reparar'
                elif self.estado_reparacion == 'retirado':
                    self.ingreso.subestado_entregado = 'con_solucion'
                elif self.estado_reparacion == 'no_reparable':
                    self.ingreso.subestado_entregado = 'sin_solucion'
                elif self.estado_reparacion == 'pendiente_retiro':
                    self.ingreso.subestado_entregado = 'pendiente_retiro'
                elif self.estado_reparacion == 'revision':
                    self.ingreso.subestado_entregado = 'revision'
            self.ingreso.save()
        self.tecnico_garantia_original_id = (
            self.ingreso.tecnico_original_garantia_id()
            if self.ingreso_id and self.estado_reparacion in self.ESTADOS_GARANTIA
            else None
        )
        if kwargs.get('update_fields') is not None:
            kwargs['update_fields'] = set(kwargs['update_fields']) | {'tecnico_garantia_original'}
        super().save(*args, **kwargs)
        # Si cambió quién reparó este equipo, sus garantías le restan a él.
        if self.ingreso_id:
            ingreso = self.ingreso
            SalidaEquipo.recalcular_tecnico_garantia(
                SalidaEquipo.objects.filter(
                    estado_reparacion__in=self.ESTADOS_GARANTIA,
                    ingreso__cliente_id=ingreso.cliente_id,
                )
                .filter(
                    models.Q(ingreso__equipo_garantia_id=ingreso.pk)
                    | models.Q(ingreso__equipo_garantia_manual__icontains=str(ingreso.numero_equipo))
                )
                .exclude(pk=self.pk)
            )

    ESTADOS_GARANTIA = ('garantia', 'garantia_fallos_adicionales')

    @classmethod
    def recalcular_tecnico_garantia(cls, salidas):
        """Vuelve a calcular el técnico del equipo original de estas salidas
        de garantía, sin pasar por save()."""
        for salida in salidas.select_related('ingreso'):
            tecnico_id = salida.ingreso.tecnico_original_garantia_id()
            if tecnico_id != salida.tecnico_garantia_original_id:
                cls.objects.filter(pk=salida.pk).update(tecnico_garantia_original_id=tecnico_id)

    @property
    def tecnico_puntos(self):
        """Técnico al que se le cuentan los puntos de esta salida: en una
        garantía, el del equipo original (si se encuentra); si no, quien la
        reparó."""
        if self.estado_reparacion in self.ESTADOS_GARANTIA and self.tecnico_garantia_original_id:
            return self.tecnico_garantia_original
        return self.tecnico_reparo

    @property
    def tecnico_puntos_id(self):
        if self.estado_reparacion in self.ESTADOS_GARANTIA and self.tecnico_garantia_original_id:
            return self.tecnico_garantia_original_id
        return self.tecnico_reparo_id

    @property
    def tecnico_puntos_nombre(self):
        u = self.tecnico_puntos
        if not u:
            return ''
        return (f'{u.first_name} {u.last_name}'.strip()) or u.username

    @classmethod
    def filtro_puntos_de(cls, user):
        """Q de las salidas cuyos puntos son de `user` (ver tecnico_puntos)."""
        garantia_de_otro = models.Q(
            estado_reparacion__in=cls.ESTADOS_GARANTIA,
            tecnico_garantia_original__isnull=False,
        )
        return (
            models.Q(tecnico_garantia_original=user, estado_reparacion__in=cls.ESTADOS_GARANTIA)
            | (models.Q(tecnico_reparo=user) & ~garantia_de_otro)
        )

    @property
    def revision_con_valor_propio(self):
        """Revisión registrada con «valor acordado por revisión» (forma anterior):
        ese valor reemplaza al valor acordado del equipo. Las revisiones nuevas
        no lo tienen y cobran valor acordado + valor adicional.
        En No se pudo reparar / Cliente no quiso reparar no aplica: ahí el
        valor acordado queda en $0 (ver revision_sin_valor_acordado)."""
        return (
            self.estado_reparacion == 'revision'
            and self.valor_acordado_revision is not None
            and self.subestado_revision not in self.SUBESTADOS_REVISION_SIN_VALOR_ACORDADO
        )

    # En Revisión con estas subcategorías el valor acordado (o el de revisión
    # anterior) queda en $0; se cobra el valor adicional, si lo agregan, más el
    # domicilio (envío), menos lo ya pagado.
    SUBESTADOS_REVISION_SIN_VALOR_ACORDADO = ('no_reparable', 'sin_repuesto', 'cliente_no_acepta')

    @property
    def revision_sin_valor_acordado(self):
        """Revisión — No se pudo reparar / Cliente no quiso reparar."""
        return (
            self.estado_reparacion == 'revision'
            and self.subestado_revision in self.SUBESTADOS_REVISION_SIN_VALOR_ACORDADO
        )

    @property
    def en_revision(self):
        """Sigue en Revisión dentro de la oficina."""
        return self.estado_reparacion == 'revision' and self.fecha_retiro_real is None

    @property
    def subestado_revision_texto(self):
        """Subcategoría sin el ícono, p. ej. «Equipo de prueba»."""
        if not self.subestado_revision:
            return ''
        return self.get_subestado_revision_display().split(' ', 1)[-1]

    def __str__(self):
        return f'Salida Equipo {self.ingreso.codigo_equipo} — {self.get_estado_reparacion_display()}'


# ─────────────────────────────────────────────────────────
# Avisos para administración sobre equipos en Revisión
# ─────────────────────────────────────────────────────────

class NotificacionRevisionAdmin(models.Model):
    """
    Aviso para el admin (campanita 🔎): se aplicó una subcategoría de
    Revisión, se escribió una observación en un equipo en Revisión o un
    Equipo de prueba lleva 5 días o más.
    """
    TIPO_SUBCATEGORIA = 'subcategoria'
    TIPO_OBSERVACION = 'observacion'
    TIPO_PRUEBA_DEMORADA = 'prueba_demorada'
    TIPOS = [
        (TIPO_SUBCATEGORIA, 'Subcategoría de revisión aplicada'),
        (TIPO_OBSERVACION, 'Observación nueva'),
        (TIPO_PRUEBA_DEMORADA, 'Equipo en prueba (test) con 5 días o más'),
    ]

    salida = models.ForeignKey(
        SalidaEquipo,
        on_delete=models.CASCADE,
        related_name='notificaciones_revision',
        verbose_name='Equipo finalizado',
    )
    tipo = models.CharField(max_length=20, choices=TIPOS, verbose_name='Tipo')
    mensaje = models.TextField(blank=True, verbose_name='Mensaje')
    creado_por = models.ForeignKey(
        'auth.User',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='notificaciones_revision_creadas',
        verbose_name='Hecho por',
    )
    dedupe_key = models.CharField(
        max_length=120, blank=True, default='',
        verbose_name='Clave para no repetir el aviso',
    )
    leida = models.BooleanField(default=False, verbose_name='Vista por administración')
    leida_en = models.DateTimeField(null=True, blank=True, verbose_name='Vista el')
    creado = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = 'Aviso de revisión para admin'
        verbose_name_plural = 'Avisos de revisión para admin'
        ordering = ['-creado', '-pk']

    def marcar_vista(self):
        if not self.leida:
            self.leida = True
            self.leida_en = timezone.now()
            self.save(update_fields=['leida', 'leida_en'])

    def __str__(self):
        return f'{self.get_tipo_display()} — {self.salida.ingreso.codigo_equipo}'


# ─────────────────────────────────────────────────────────
# Registro Administrativo: Egresos (gastos del taller)
# ─────────────────────────────────────────────────────────

class CategoriaEgreso(models.Model):
    """Categoría de gasto del taller (sueldos, repuestos, alquiler, etc.)"""
    COLORES = [
        ('#c62828', 'Rojo'),
        ('#f0ad4e', 'Naranja'),
        ('#1a237e', 'Azul'),
        ('#2e7d32', 'Verde'),
        ('#6a1b9a', 'Morado'),
        ('#00838f', 'Cian'),
        ('#5d4037', 'Marrón'),
        ('#455a64', 'Gris'),
    ]

    nombre = models.CharField(max_length=80, unique=True)
    descripcion = models.TextField(blank=True)
    color = models.CharField(max_length=7, choices=COLORES, default='#f0ad4e')
    icono = models.CharField(
        max_length=4, blank=True,
        help_text='Emoji corto (ej.: 🔧, 🏠, 💡, 📦).'
    )
    orden = models.PositiveIntegerField(default=0)
    activo = models.BooleanField(default=True)
    creado = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = 'Categoría de egreso'
        verbose_name_plural = 'Categorías de egresos'
        ordering = ['orden', 'nombre']

    def __str__(self):
        return self.nombre

    # Categorías que piden datos extra al registrar el egreso desde Seguimiento de pago.
    @property
    def es_repuestos(self):
        return (self.nombre or '').strip().lower() == 'repuestos'

    @property
    def es_compra_equipo(self):
        return (self.nombre or '').strip().lower() == 'compra de equipo'


class RepuestoTecnicoAdicional(models.Model):
    """Repuestos 2 a 5 que declaró el técnico al finalizar el equipo.

    El primero sigue en los campos de la finalización (SalidaEquipo.detalle_repuestos,
    costo_repuestos, forma_pago_repuestos…), así los registros viejos y EconoBot
    no cambian. Cada uno lleva su valor y su forma de pago, y genera su propio
    egreso «Repuestos» en caja (Egreso.repuesto_adicional). Ver repuestos_equipo.py.
    """
    MAXIMO = 5  # repuestos del técnico por equipo, contando el primero

    salida = models.ForeignKey(
        SalidaEquipo, on_delete=models.CASCADE, related_name='repuestos_adicionales',
    )
    orden = models.PositiveSmallIntegerField(help_text='2 a 5: el 1 está en la finalización.')
    detalle = models.CharField(max_length=200, verbose_name='Repuesto')
    costo = models.DecimalField(max_digits=10, decimal_places=2, verbose_name='Valor (USD)')
    forma_pago = models.CharField(
        max_length=15, choices=SalidaEquipo.FORMAS_PAGO_REPUESTOS, verbose_name='Forma de pago',
    )
    banco = models.CharField(
        max_length=20, blank=True, default='', choices=IngresoEquipo.BANCOS,
        verbose_name='Banco de la transferencia',
    )
    banco_otro = models.CharField(max_length=100, blank=True, default='', verbose_name='Banco (otro)')

    class Meta:
        verbose_name = 'Repuesto adicional del técnico'
        verbose_name_plural = 'Repuestos adicionales del técnico'
        ordering = ['orden', 'pk']
        constraints = [
            models.UniqueConstraint(fields=['salida', 'orden'], name='repuesto_adicional_unico_por_orden'),
        ]

    def __str__(self):
        return f'{self.detalle} ({self.costo})'

    @property
    def forma_pago_texto(self):
        """«Efectivo», «Transferencia · Banco Pichincha» o «Payphone»."""
        forma = self.get_forma_pago_display()
        if self.forma_pago != 'transferencia':
            return forma
        banco = self.banco_otro if self.banco == 'otro' else self.get_banco_display()
        return f'{forma} · {banco}' if banco else forma


class Egreso(models.Model):
    """Cada gasto del taller (sueldos, repuestos, alquiler, etc.)"""

    METODOS_PAGO = [
        ('efectivo', 'Efectivo'),
        ('transferencia', 'Transferencia bancaria'),
        ('tarjeta', 'Tarjeta de crédito / Débito'),
        ('mixto', 'Pago mixto (2 métodos)'),
    ]
    # De qué caja salió el dinero. «General» es un gasto que no sale de la caja
    # de ninguna oficina (sueldos, alquiler, etc.). Vacío solo en egresos viejos.
    SEDES_EGRESO = [
        ('guayaquil', 'Guayaquil'),
        ('quito', 'Quito'),
        ('general', 'General (no sale de ninguna caja)'),
    ]

    fecha = models.DateField(
        help_text='Fecha en que se efectuó el gasto.'
    )
    sede = models.CharField(
        max_length=20, choices=SEDES_EGRESO, blank=True,
        verbose_name='Oficina',
        help_text='Caja de la que salió el dinero. Los egresos en efectivo de una oficina se restan en su arqueo.',
    )
    categoria = models.ForeignKey(
        CategoriaEgreso, on_delete=models.PROTECT,
        related_name='egresos',
    )
    concepto = models.CharField(
        max_length=200,
        help_text='Descripción corta del gasto (ej.: "Compra de repuestos PS3").'
    )
    monto = models.DecimalField(
        max_digits=12, decimal_places=2,
        help_text='Monto del gasto en USD.'
    )
    notas = models.TextField(blank=True)

    # ── Método de pago ─────────────────────────────────────
    metodo = models.CharField(
        max_length=20, choices=METODOS_PAGO, default='efectivo',
        verbose_name='Método de pago',
    )
    banco = models.CharField(
        max_length=20, choices=[
            ('pichincha', 'Banco Pichincha'),
            ('guayaquil', 'Banco Guayaquil'),
            ('produbanco', 'Produbanco'),
            ('pacifico', 'Banco Pacífico'),
            ('interbancaria', 'Interbancaria'),
            ('otro', 'Otro banco'),
        ], blank=True,
        verbose_name='Banco',
    )
    banco_otro = models.CharField(
        max_length=100, blank=True,
        verbose_name='Banco (otro)',
        help_text='Completar solo si elegiste "Otro banco".',
    )
    tarjeta_app = models.CharField(
        max_length=20, choices=[
            ('payphone', 'Payphone'),
            ('deuna', 'Deuna'),
        ], blank=True,
        verbose_name='Tarjeta / App',
    )
    comprobante_url = models.URLField(
        blank=True,
        verbose_name='Link del comprobante',
        help_text='URL del comprobante de transferencia.',
    )
    numero_recibo = models.CharField(
        max_length=30, unique=True, blank=True, null=True,
        verbose_name='Número de recibo',
    )

    # Origen automático para compras registradas desde Ingreso de Equipo.
    # La relación única evita duplicar el egreso si se edita el ingreso.
    ingreso_compra = models.OneToOneField(
        'IngresoEquipo', on_delete=models.PROTECT,
        null=True, blank=True, related_name='egreso_compra',
        verbose_name='Ingreso de equipo comprado',
    )
    monto_1 = models.DecimalField(
        max_digits=12, decimal_places=2, null=True, blank=True,
        verbose_name='Monto mixto 1',
    )
    metodo_1 = models.CharField(
        max_length=20, choices=METODOS_PAGO, blank=True,
        verbose_name='Método mixto 1',
    )
    banco_1 = models.CharField(
        max_length=20, blank=True, verbose_name='Banco mixto 1',
    )
    banco_otro_1 = models.CharField(
        max_length=100, blank=True, verbose_name='Banco mixto 1 (otro)',
    )
    tarjeta_app_1 = models.CharField(
        max_length=20, blank=True, verbose_name='Tarjeta / App mixta 1',
    )
    monto_2 = models.DecimalField(
        max_digits=12, decimal_places=2, null=True, blank=True,
        verbose_name='Monto mixto 2',
    )
    metodo_2 = models.CharField(
        max_length=20, choices=METODOS_PAGO, blank=True,
        verbose_name='Método mixto 2',
    )
    banco_2 = models.CharField(
        max_length=20, blank=True, verbose_name='Banco mixto 2',
    )
    banco_otro_2 = models.CharField(
        max_length=100, blank=True, verbose_name='Banco mixto 2 (otro)',
    )
    tarjeta_app_2 = models.CharField(
        max_length=20, blank=True, verbose_name='Tarjeta / App mixta 2',
    )

    # ── Factura ──────────────────────────────────────────
    factura_realizada = models.CharField(
        max_length=2, choices=[('no', 'No'), ('si', 'Sí')], default='no',
        verbose_name='¿Factura realizada?',
    )
    factura_nombres = models.CharField(
        max_length=100, blank=True, verbose_name='Nombres (factura)',
    )
    factura_apellidos = models.CharField(
        max_length=100, blank=True, verbose_name='Apellidos (factura)',
    )
    factura_cedula = models.CharField(
        max_length=20, blank=True, verbose_name='Cédula / RUC (factura)',
    )
    factura_correo = models.EmailField(
        blank=True, verbose_name='Correo electrónico (factura)',
    )

    registrado_por = models.ForeignKey(
        'auth.User', on_delete=models.SET_NULL,
        null=True, blank=True, related_name='egresos_registrados',
    )
    # Asesora que aplicó el egreso (se elige al registrarlo desde Seguimiento de pago).
    asesora = models.ForeignKey(
        'auth.User', on_delete=models.SET_NULL,
        null=True, blank=True, related_name='egresos_aplicados',
        verbose_name='Asesora que aplicó',
    )
    # Origen automático: repuesto que declaró el técnico al finalizar el equipo.
    # Se crea, cambia o quita solo desde la finalización (ver repuestos_equipo.py).
    # Un egreso por cada repuesto del técnico: el primero (en la finalización)
    # tiene repuesto_adicional vacío; los demás, el suyo.
    salida_repuesto = models.ForeignKey(
        'SalidaEquipo', on_delete=models.CASCADE,
        null=True, blank=True, related_name='egresos_repuesto_tecnico',
        verbose_name='Repuesto declarado por el técnico',
    )
    repuesto_adicional = models.OneToOneField(
        'RepuestoTecnicoAdicional', on_delete=models.CASCADE,
        null=True, blank=True, related_name='egreso',
        verbose_name='Repuesto adicional del técnico',
    )
    # Categoría «Repuestos»: equipo al que va el repuesto (vacío = repuesto general).
    ingreso_repuesto = models.ForeignKey(
        'IngresoEquipo', on_delete=models.SET_NULL,
        null=True, blank=True, related_name='egresos_repuesto',
        verbose_name='Equipo del repuesto',
    )
    # Categoría «Compra de equipo»: qué equipo se compra.
    compra_tipo_equipo = models.CharField(
        max_length=20, choices=TIPOS_EQUIPO, blank=True,
        verbose_name='Tipo de equipo comprado',
    )
    compra_tipo_equipo_otro = models.CharField(
        max_length=100, blank=True,
        verbose_name='Tipo de equipo comprado (otro)',
    )
    creado = models.DateTimeField(auto_now_add=True)
    actualizado = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = 'Egreso'
        verbose_name_plural = 'Egresos'
        ordering = ['-fecha', '-creado']

    @property
    def monto_efectivo(self):
        """Parte del egreso pagada en efectivo (en mixto, solo sus partes en efectivo)."""
        cero = Decimal('0.00')
        if self.metodo == 'efectivo':
            return self.monto or cero
        if self.metodo != 'mixto':
            return cero
        partes = ((self.monto_1, self.metodo_1), (self.monto_2, self.metodo_2))
        return sum((monto or cero for monto, metodo in partes if metodo == 'efectivo'), cero)

    @property
    def pago_mixto_partes(self):
        """Desglose legible del egreso cuando fue pagado con dos métodos."""
        if self.metodo != 'mixto':
            return []
        metodos = dict(self.METODOS_PAGO)
        bancos = dict(IngresoEquipo.COMPRA_BANCOS)
        partes = []
        for numero, monto, metodo, banco, banco_otro, tarjeta_app in (
            (1, self.monto_1, self.metodo_1, self.banco_1, self.banco_otro_1, self.tarjeta_app_1),
            (2, self.monto_2, self.metodo_2, self.banco_2, self.banco_otro_2, self.tarjeta_app_2),
        ):
            if not monto and not metodo:
                continue
            detalle = metodos.get(metodo, metodo or '—')
            if metodo == 'transferencia' and banco:
                nombre_banco = banco_otro if banco == 'otro' and banco_otro else bancos.get(banco, banco)
                detalle = f'{detalle} ({nombre_banco})'
            elif metodo == 'tarjeta' and tarjeta_app:
                detalle = f'{detalle} ({tarjeta_app.title()})'
            partes.append({'numero': numero, 'monto': _q2(monto), 'detalle': detalle})
        return partes

    @property
    def pago_repuesto_tecnico(self):
        """Monto y forma de pago tal como los declaró el técnico (solo egresos «Del técnico»)."""
        adicional = self.repuesto_adicional
        if adicional is not None:
            return {'monto': adicional.costo, 'forma': adicional.forma_pago,
                    'banco': adicional.banco, 'banco_otro': adicional.banco_otro}
        salida = self.salida_repuesto
        if salida is None:
            return None
        return {'monto': salida.costo_repuestos, 'forma': salida.forma_pago_repuestos or 'efectivo',
                'banco': salida.banco_repuestos, 'banco_otro': salida.banco_otro_repuestos}

    @property
    def compra_tipo_equipo_texto(self):
        if self.compra_tipo_equipo == 'otro' and self.compra_tipo_equipo_otro:
            return self.compra_tipo_equipo_otro
        return self.get_compra_tipo_equipo_display()

    @property
    def es_automatico(self):
        """Se generó solo (Equipo a comprar o repuesto del técnico): no se edita en caja."""
        return bool(self.ingreso_compra_id or self.salida_repuesto_id)

    @property
    def detalle_categoria(self):
        """«Repuesto para G1014 · Randy Rodriguez», «Repuesto general» o «Compra: Impresora»."""
        categoria = self.categoria
        if categoria.es_repuestos:
            ingreso = self.ingreso_repuesto
            if ingreso is None:
                return 'Repuesto general'
            return f'Repuesto para {ingreso.codigo_equipo} · {ingreso.cliente.nombres}'
        if categoria.es_compra_equipo and self.compra_tipo_equipo:
            return f'Compra: {self.compra_tipo_equipo_texto}'
        return ''

    @property
    def forma_pago_texto(self):
        """«Efectivo», «Transferencia · Banco Pichincha», «Tarjeta · Payphone» o el mixto."""
        bancos = dict(self._meta.get_field('banco').choices)
        apps = dict(self._meta.get_field('tarjeta_app').choices)

        def una(metodo, banco, banco_otro, tarjeta_app):
            if metodo == 'transferencia':
                nombre = (banco_otro if banco == 'otro' else bancos.get(banco, banco)) or ''
                return f'Transferencia · {nombre}' if nombre else 'Transferencia'
            if metodo == 'tarjeta':
                app = apps.get(tarjeta_app, tarjeta_app) or ''
                return f'Tarjeta · {app}' if app else 'Tarjeta'
            return dict(self.METODOS_PAGO).get(metodo, metodo or 'Efectivo')

        if self.metodo != 'mixto':
            return una(self.metodo, self.banco, self.banco_otro, self.tarjeta_app)
        def dinero(monto):
            texto = f'{_q2(monto):,.2f}'.replace(',', ' ').replace('.', ',').replace(' ', '.')
            return f'${texto}'

        partes = [
            f'{una(metodo, banco, banco_otro, app)} ({dinero(monto)})'
            for monto, metodo, banco, banco_otro, app in (
                (self.monto_1, self.metodo_1, self.banco_1, self.banco_otro_1, self.tarjeta_app_1),
                (self.monto_2, self.metodo_2, self.banco_2, self.banco_otro_2, self.tarjeta_app_2),
            )
            if monto
        ]
        return 'Mixto: ' + ' + '.join(partes) if partes else 'Pago mixto'

    def __str__(self):
        return f'{self.fecha.strftime("%d/%m/%Y")} — {self.concepto} (${self.monto})'


# ─────────────────────────────────────────────────────────
# Actividad de Usuario
# ─────────────────────────────────────────────────────────

class UsuarioActividad(models.Model):
    """
    Rastrea la última vez que el usuario hizo alguna acción en el sistema
    para poder mostrar si está 'En línea' o no.
    """
    user = models.OneToOneField('auth.User', on_delete=models.CASCADE, related_name='actividad')
    ultima_conexion = models.DateTimeField(auto_now=True)
    fecha_reinicio_perfil = models.DateTimeField(null=True, blank=True)
    perfil_color_asesor = models.CharField(max_length=7, default='#0d47a1')
    ocultar_guia_saldo_pendiente = models.BooleanField(
        default=False,
        verbose_name='No volver a mostrar la guía de saldo pendiente',
    )

    def __str__(self):
        return f'Actividad de {self.user.username}'


class AjustePuntaje(models.Model):
    """Puntos que el administrador suma o resta a mano a un técnico.

    Se registran en el panel de administración («Puntajes»). Cuentan en Mi
    perfil (puntos acumulados y nivel) y en el Ranking de Técnicos del período
    que incluye su `fecha`. Borrar el ajuste deshace sus puntos.
    """

    SUMAR = 'sumar'
    RESTAR = 'restar'
    TIPOS = [
        (SUMAR, 'Sumar puntos'),
        (RESTAR, 'Restar puntos'),
    ]

    tecnico = models.ForeignKey(
        'auth.User', on_delete=models.CASCADE,
        related_name='ajustes_puntaje',
        verbose_name='Técnico',
    )
    tipo = models.CharField(max_length=10, choices=TIPOS, default=SUMAR, verbose_name='Acción')
    puntos = models.PositiveIntegerField(
        validators=[MinValueValidator(1)],
        verbose_name='Puntos',
        help_text='Cuántos puntos sumar o restar (número entero, 1 o más).',
    )
    motivo = models.TextField(
        verbose_name='Motivo',
        help_text='Por qué se suman o restan estos puntos.',
    )
    fecha = models.DateField(
        default=timezone.localdate,
        verbose_name='Fecha',
        help_text='Día en que cuenta el ajuste: el Ranking lo suma en el período que incluye esta fecha.',
    )
    cuenta_como_reparado = models.BooleanField(
        default=False,
        verbose_name='Cuenta como equipo reparado',
        help_text='Márcalo si el ajuste es por un equipo que el técnico reparó: suma +1 en Reparados '
                  'y en equipos finalizados del Ranking. Solo con «Sumar puntos».',
    )
    creado_por = models.ForeignKey(
        'auth.User', on_delete=models.SET_NULL,
        null=True, blank=True,
        related_name='ajustes_puntaje_registrados',
        verbose_name='Registrado por',
    )
    creado = models.DateTimeField(auto_now_add=True, verbose_name='Registrado el')

    class Meta:
        verbose_name = 'Ajuste de puntaje'
        verbose_name_plural = 'Puntajes'
        ordering = ['-fecha', '-creado']

    @property
    def puntos_con_signo(self):
        """Puntos que suma (positivo) o resta (negativo)."""
        return -self.puntos if self.tipo == self.RESTAR else self.puntos

    def clean(self):
        super().clean()
        if self.cuenta_como_reparado and self.tipo == self.RESTAR:
            from django.core.exceptions import ValidationError
            raise ValidationError({
                'cuenta_como_reparado': 'Un equipo reparado suma puntos: elige «Sumar puntos» o desmarca esta casilla.',
            })

    def __str__(self):
        signo = '+' if self.puntos_con_signo > 0 else ''
        nombre = f'{self.tecnico.first_name} {self.tecnico.last_name}'.strip() or self.tecnico.username
        return f'{signo}{self.puntos_con_signo} pts — {nombre}'


class HorarioTecnico(models.Model):
    """
    Horario laboral configurable por técnico.

    El dashboard administrativo usa este registro para mostrar el horario y
    para avisar cuando el técnico entra al sistema en un día laboral.
    """
    tecnico = models.OneToOneField(
        'auth.User',
        on_delete=models.CASCADE,
        related_name='horario_laboral',
    )
    activo = models.BooleanField(default=True)
    lunes = models.BooleanField(default=True)
    martes = models.BooleanField(default=True)
    miercoles = models.BooleanField(default=True)
    jueves = models.BooleanField(default=True)
    viernes = models.BooleanField(default=True)
    hora_inicio = models.TimeField(default=time(9, 0))
    hora_fin = models.TimeField(default=time(18, 0))
    ultima_notificacion_laboral = models.DateTimeField(null=True, blank=True)
    ultima_notificacion_fuera_laboral = models.DateTimeField(null=True, blank=True)
    ultima_notificacion_fuera_motivo = models.CharField(max_length=20, blank=True)
    actualizado = models.DateTimeField(auto_now=True)

    DIAS = [
        ('lunes', 'Lunes'),
        ('martes', 'Martes'),
        ('miercoles', 'Miércoles'),
        ('jueves', 'Jueves'),
        ('viernes', 'Viernes'),
    ]

    class Meta:
        verbose_name = 'Horario de técnico'
        verbose_name_plural = 'Horarios de técnicos'
        ordering = ['tecnico__first_name', 'tecnico__username']

    def __str__(self):
        return f'Horario de {self.nombre_tecnico}'

    @property
    def nombre_tecnico(self):
        return self.tecnico.get_full_name() or self.tecnico.username

    def es_dia_laboral(self, dia=None):
        if not self.activo:
            return False
        dia = dia or timezone.localdate()
        mapa = {
            0: self.lunes,
            1: self.martes,
            2: self.miercoles,
            3: self.jueves,
            4: self.viernes,
        }
        return bool(mapa.get(dia.weekday(), False))

    def esta_en_horario(self, momento=None):
        momento = timezone.localtime(momento or timezone.now())
        if not self.es_dia_laboral(momento.date()):
            return False
        hora = momento.time()
        return self.hora_inicio <= hora <= self.hora_fin

    @property
    def dias_display(self):
        activos = [label for campo, label in self.DIAS if getattr(self, campo)]
        return ', '.join(activos) if activos else 'Sin días asignados'


class NotificacionCambioAdmin(models.Model):
    """Aviso para el admin (campanita 🔔): algo que hizo un técnico o una asesora."""
    creado_por = models.ForeignKey(
        'auth.User',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='notificaciones_cambio_creadas',
        verbose_name='Hecho por',
    )
    usuario_nombre = models.CharField(max_length=150, blank=True, verbose_name='Nombre de quien lo hizo')
    tipo = models.CharField(max_length=40, verbose_name='Tipo')
    mensaje = models.TextField(verbose_name='Qué hizo')
    codigo = models.CharField(max_length=30, blank=True, verbose_name='Código')
    ingreso = models.ForeignKey(
        IngresoEquipo,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='notificaciones_cambio',
        verbose_name='Equipo',
    )
    url = models.CharField(max_length=300, blank=True, verbose_name='Enlace')
    leida = models.BooleanField(default=False, verbose_name='Vista por administración')
    leida_en = models.DateTimeField(null=True, blank=True, verbose_name='Vista el')
    creado = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        verbose_name = 'Aviso de cambio para admin'
        verbose_name_plural = 'Avisos de cambios para admin'
        ordering = ['-creado', '-pk']

    def __str__(self):
        return f'{self.usuario_nombre}: {self.mensaje[:60]}'

    def marcar_vista(self):
        if not self.leida:
            self.leida = True
            self.leida_en = timezone.now()
            self.save(update_fields=['leida', 'leida_en'])


class BitacoraTecnico(models.Model):
    """
    Registro permanente de acciones hechas por cada usuario en el sistema.

    La bitacora diaria se genera desde esta tabla para que no dependa de textos
    editables en pantalla ni se pierda cuando se cierre el modal.
    """
    TIPO_ACCION = [
        ('login', 'Inicio de sesión'),
        ('logout', 'Cierre de sesión'),
        ('ingreso', 'Ingreso de equipo'),
        ('ingreso_editado', 'Edición de equipo'),
        ('estado', 'Cambio de estado'),
        ('reporte', 'Reporte técnico'),
        ('valor_pendiente', 'Valor acordado pendiente'),
        ('salida', 'Salida de equipo'),
        ('salida_editada', 'Edición de salida'),
        ('venta_producto', 'Venta de producto'),
        ('venta_editada', 'Edición de venta'),
        ('abono', 'Abono'),
        ('abono_editado', 'Edición de abono'),
        ('eliminacion', 'Eliminación'),
        ('otro', 'Otra acción'),
    ]

    user = models.ForeignKey(
        'auth.User',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='bitacora_tecnico',
    )
    usuario_nombre = models.CharField(max_length=150, blank=True)
    momento = models.DateTimeField(default=timezone.now, db_index=True)
    tipo = models.CharField(max_length=40, choices=TIPO_ACCION, default='otro')
    texto = models.TextField()
    codigo = models.CharField(max_length=30, blank=True)
    ingreso = models.ForeignKey(
        IngresoEquipo,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='eventos_bitacora',
    )
    salida = models.ForeignKey(
        SalidaEquipo,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='eventos_bitacora',
    )
    abono = models.ForeignKey(
        Abono,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='eventos_bitacora',
    )
    dedupe_key = models.CharField(max_length=200, unique=True, null=True, blank=True)
    metadata = models.JSONField(default=dict, blank=True)
    creado = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = 'Bitácora de técnico'
        verbose_name_plural = 'Bitácora de técnicos'
        ordering = ['momento', 'pk']
        indexes = [
            models.Index(fields=['user', 'momento']),
            models.Index(fields=['tipo', 'momento']),
            models.Index(fields=['codigo']),
        ]

    def __str__(self):
        usuario = self.usuario_nombre or (self.user.username if self.user_id else 'Usuario')
        local = timezone.localtime(self.momento)
        return f'{local.strftime("%d/%m/%Y %H:%M")} — {usuario}: {self.texto[:80]}'


# ─────────────────────────────────────────────────────────
# Avisos del panel principal (banners de inicio)
# ─────────────────────────────────────────────────────────

class AvisoPanel(models.Model):
    """
    Aviso/anuncio que el administrador publica y que ven TODOS los usuarios
    en la pantalla de inicio (bienvenida), mientras esté vigente.

    Vigencia: un aviso se muestra si está activo y la fecha de hoy está dentro
    del rango [fecha_inicio, fecha_fin] (ambas inclusive). Solo el administrador
    puede crear, editar o eliminar avisos.
    """

    TIPOS = [
        ('info', 'Información (azul)'),
        ('exito', 'Éxito / positivo (verde)'),
        ('alerta', 'Alerta / atención (naranja)'),
        ('urgente', 'Urgente (rojo)'),
    ]

    titulo = models.CharField(
        max_length=140,
        verbose_name='Título del aviso',
    )
    mensaje = models.TextField(
        verbose_name='Mensaje',
        help_text='Texto que verán todos los usuarios en el inicio.',
    )
    tipo = models.CharField(
        max_length=10, choices=TIPOS, default='info',
        verbose_name='Tipo / color del aviso',
    )
    fecha_inicio = models.DateField(
        verbose_name='Fecha de inicio',
        help_text='Desde cuándo se muestra el aviso (inclusive).',
    )
    fecha_fin = models.DateField(
        verbose_name='Fecha final',
        help_text='Hasta cuándo se muestra el aviso (inclusive).',
    )
    activo = models.BooleanField(
        default=True,
        verbose_name='Activo',
        help_text='Desmárcalo para ocultar el aviso sin borrarlo.',
    )
    creado_por = models.ForeignKey(
        'auth.User', on_delete=models.SET_NULL,
        null=True, blank=True,
        related_name='avisos_creados',
        verbose_name='Creado por',
    )
    creado = models.DateTimeField(auto_now_add=True)
    actualizado = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = 'Aviso del panel'
        verbose_name_plural = 'Avisos del panel'
        ordering = ['-fecha_inicio', '-creado']

    @property
    def vigente(self):
        """¿El aviso debe mostrarse hoy?"""
        if not self.activo:
            return False
        hoy = date.today()
        return self.fecha_inicio <= hoy <= self.fecha_fin

    @property
    def estado_texto(self):
        """Etiqueta legible del estado de vigencia (para la lista admin)."""
        hoy = date.today()
        if not self.activo:
            return 'Inactivo'
        if hoy < self.fecha_inicio:
            return 'Programado'
        if hoy > self.fecha_fin:
            return 'Expirado'
        return 'Vigente'

    @classmethod
    def vigentes_hoy(cls):
        """Avisos que deben mostrarse hoy en el inicio."""
        hoy = date.today()
        return cls.objects.filter(
            activo=True, fecha_inicio__lte=hoy, fecha_fin__gte=hoy,
        ).order_by('-fecha_inicio', '-creado')

    def __str__(self):
        return f'{self.titulo} ({self.estado_texto})'


# ─────────────────────────────────────────────────────────
# Notificaciones internas para asesoras
# ─────────────────────────────────────────────────────────

class NotificacionAsesora(models.Model):
    """Aviso interno para que una asesora gestione cobros especiales."""

    TIPO_FALLOS_ADICIONALES = 'fallos_adicionales'
    TIPO_REVISION_PENDIENTE = 'revision_pendiente'
    TIPO_SALDO_RETIRO = 'saldo_retiro'
    TIPO_COBRO_ADICIONAL = 'cobro_adicional'
    TIPO_FACTURA = 'factura_pendiente'
    TIPOS = [
        (TIPO_FALLOS_ADICIONALES, 'Garantía con fallos adicionales'),
        (TIPO_REVISION_PENDIENTE, 'Revisión pendiente de pago'),
        (TIPO_SALDO_RETIRO, 'Equipo listo con saldo pendiente'),
        (TIPO_COBRO_ADICIONAL, 'Cobro adicional pendiente'),
        (TIPO_FACTURA, 'Factura por realizar'),
    ]

    tipo = models.CharField(
        max_length=30,
        choices=TIPOS,
        default=TIPO_FALLOS_ADICIONALES,
        verbose_name='Tipo de notificación',
    )
    salida = models.ForeignKey(
        SalidaEquipo,
        on_delete=models.CASCADE,
        related_name='notificaciones_asesora',
        verbose_name='Salida relacionada',
    )
    ingreso = models.ForeignKey(
        IngresoEquipo,
        on_delete=models.CASCADE,
        related_name='notificaciones_asesora',
        verbose_name='Ingreso relacionado',
    )
    asesora = models.ForeignKey(
        'auth.User',
        on_delete=models.CASCADE,
        related_name='notificaciones_asesora',
        verbose_name='Asesora notificada',
    )
    creado_por = models.ForeignKey(
        'auth.User',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='notificaciones_asesora_creadas',
        verbose_name='Notificado por',
    )
    valor_acordado = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        default=Decimal('0.00'),
        verbose_name='Valor acordado por fallos adicionales',
    )
    mensaje = models.TextField(
        blank=True,
        verbose_name='Mensaje para la asesora',
    )
    leida = models.BooleanField(
        default=False,
        verbose_name='Vista por la asesora',
    )
    leida_en = models.DateTimeField(
        null=True,
        blank=True,
        verbose_name='Vista el',
    )
    creado = models.DateTimeField(auto_now_add=True)
    actualizado = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = 'Notificación de asesora'
        verbose_name_plural = 'Notificaciones de asesoras'
        ordering = ['leida', '-creado']
        constraints = [
            models.UniqueConstraint(
                fields=['salida', 'tipo'],
                name='uniq_notificacion_asesora_salida_tipo',
            )
        ]

    def __str__(self):
        return f'{self.get_tipo_display()} — {self.ingreso.codigo_equipo} — {self.asesora}'


class NotificacionTecnico(models.Model):
    """Aviso al técnico: una asesora le pide revisar un equipo con saldo pendiente."""

    salida = models.ForeignKey(
        SalidaEquipo,
        on_delete=models.CASCADE,
        related_name='notificaciones_tecnico',
        verbose_name='Salida relacionada',
    )
    ingreso = models.ForeignKey(
        IngresoEquipo,
        on_delete=models.CASCADE,
        related_name='notificaciones_tecnico',
        verbose_name='Equipo',
    )
    tecnico = models.ForeignKey(
        'auth.User',
        on_delete=models.CASCADE,
        related_name='notificaciones_tecnico',
        verbose_name='Técnico notificado',
    )
    creado_por = models.ForeignKey(
        'auth.User',
        on_delete=models.SET_NULL,
        null=True, blank=True,
        related_name='notificaciones_tecnico_creadas',
        verbose_name='Notificado por',
    )
    saldo_pendiente = models.DecimalField(
        max_digits=10, decimal_places=2, default=Decimal('0.00'),
        verbose_name='Saldo pendiente al notificar',
    )
    mensaje = models.TextField(blank=True, verbose_name='Mensaje para el técnico')
    leida = models.BooleanField(default=False, verbose_name='Vista por el técnico')
    leida_en = models.DateTimeField(null=True, blank=True, verbose_name='Vista el')
    creado = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = 'Notificación de técnico'
        verbose_name_plural = 'Notificaciones de técnicos'
        ordering = ['leida', '-creado']

    def __str__(self):
        return f'{self.ingreso.codigo_equipo} — {self.tecnico}'


class PerfilSocial(models.Model):
    """Espacio personal independiente de las estadísticas y roles operativos."""
    AVATARES = [('heisenberg.jpg', 'Heisenberg'), ('harry-potter.jpg', 'Harry Potter'),
                ('master-chief.webp', 'Master Chief'), ('slytherin.jpg', 'Slytherin'), ('econotec.webp', 'Econotec'), ('scorpions.jpg', 'Scorpions')]
    PORTADAS = [('aurora', 'Aurora'), ('oceano', 'Océano'), ('atardecer', 'Atardecer'), ('bosque', 'Bosque'), ('ciudad', 'Ciudad nocturna'), ('tecnologia', 'Tecnología')]
    usuario = models.OneToOneField('auth.User', on_delete=models.CASCADE, related_name='perfil_social')
    avatar = models.CharField(max_length=40, choices=AVATARES, blank=True)
    portada = models.CharField(max_length=20, choices=PORTADAS, default='aurora')
    biografia = models.TextField(max_length=600, blank=True)
    musica = models.CharField('Gustos musicales', max_length=240, blank=True)
    hobbies = models.CharField(max_length=240, blank=True)
    cancion = models.CharField('Canción favorita', max_length=160, blank=True)
    amigos = models.ManyToManyField('self', blank=True)
    me_gusta = models.ManyToManyField('auth.User', related_name='perfiles_favoritos', blank=True)

    @property
    def musicas(self):
        return [v.strip() for v in self.musica.split(',') if v.strip()]

    @property
    def intereses(self):
        return [v.strip() for v in self.hobbies.split(',') if v.strip()]


class LimiteAcceso(models.Model):
    """Contadores temporales compartidos por todos los procesos del servidor."""
    clave = models.CharField(max_length=64, primary_key=True)
    intentos = models.PositiveIntegerField(default=0)
    expira = models.DateTimeField(db_index=True)


class CajaGrande(models.Model):
    """
    Caja grande comprada para un año. Solo decide cómo se ve el dinero: no guarda
    montos ni descuenta nada; la Caja se sigue calculando de los pagos reales.
    """
    anio = models.PositiveIntegerField('Año', unique=True)
    mezclada = models.BooleanField('Mezclada con años anteriores', default=False)
    comprada_por = models.ForeignKey(
        'auth.User', on_delete=models.SET_NULL,
        null=True, blank=True, related_name='+',
    )
    comprada_en = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = 'Caja grande'
        verbose_name_plural = 'Cajas grandes'
        ordering = ['anio']

    def __str__(self):
        return f'Caja {self.anio}'


# ─────────────────────────────────────────────────────────
# Notificaciones push al celular (la web instalada como app)
# ─────────────────────────────────────────────────────────

class SuscripcionPush(models.Model):
    """Un navegador o celular que aceptó recibir notificaciones de un usuario."""
    usuario = models.ForeignKey(
        'auth.User',
        on_delete=models.CASCADE,
        related_name='suscripciones_push',
        verbose_name='Usuario',
    )
    endpoint = models.CharField(max_length=700, unique=True, verbose_name='Dirección del servicio push')
    p256dh = models.CharField(max_length=200, verbose_name='Clave pública del navegador')
    auth = models.CharField(max_length=100, verbose_name='Secreto del navegador')
    dispositivo = models.CharField(max_length=300, blank=True, verbose_name='Navegador / dispositivo')
    creado = models.DateTimeField(auto_now_add=True)
    ultimo_envio = models.DateTimeField(null=True, blank=True, verbose_name='Último envío correcto')

    class Meta:
        verbose_name = 'Suscripción a notificaciones push'
        verbose_name_plural = 'Suscripciones a notificaciones push'
        ordering = ['-creado']

    def __str__(self):
        return f'{self.usuario} — {self.dispositivo[:60]}'


class ClavesPush(models.Model):
    """Claves VAPID del servidor. Se crean solas la primera vez (una sola fila)."""
    clave_publica = models.CharField(max_length=200)
    clave_privada = models.TextField()
    creado = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = 'Claves de notificaciones push'
        verbose_name_plural = 'Claves de notificaciones push'


class ArqueoCaja(models.Model):
    """Arqueo del efectivo de una oficina al cerrar el día.

    Se escribe el efectivo que hay físicamente en la caja y se compara con el
    efectivo cobrado ese día según Pagos (mismas reglas que Seguimiento de
    pago) menos los egresos pagados en efectivo desde esa oficina ese día. Un
    arqueo por día y oficina: si se vuelve a contar, se actualiza con quien lo
    hizo.
    """

    SEDES_ARQUEO = [(clave, nombre) for clave, nombre in SEDES if clave in SEDES_EQUIPOS]

    fecha = models.DateField(verbose_name='Fecha')
    sede = models.CharField(max_length=20, choices=SEDES_ARQUEO, verbose_name='Oficina')
    efectivo_contado = models.DecimalField(
        max_digits=10, decimal_places=2, validators=[MinValueValidator(Decimal('0.00'))],
        verbose_name='Efectivo contado',
    )
    efectivo_sistema = models.DecimalField(
        max_digits=10, decimal_places=2, default=Decimal('0.00'),
        verbose_name='Efectivo según el sistema',
        help_text='Efectivo cobrado ese día según Pagos menos los egresos en efectivo de la oficina, al momento de guardar el arqueo.',
    )
    observacion = models.TextField(blank=True, verbose_name='Observación')
    registrado_por = models.ForeignKey(
        'auth.User', on_delete=models.SET_NULL, null=True, blank=True,
        related_name='arqueos_caja', verbose_name='Registrado por',
    )
    creado = models.DateTimeField(auto_now_add=True)
    actualizado = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = 'Arqueo de caja'
        verbose_name_plural = 'Arqueos de caja'
        ordering = ['-fecha', 'sede']
        constraints = [
            models.UniqueConstraint(fields=['fecha', 'sede'], name='arqueo_caja_unico_por_dia_y_sede'),
        ]

    def __str__(self):
        return f'Arqueo {self.get_sede_display()} {self.fecha:%d/%m/%Y}'

    @property
    def diferencia(self):
        """Positivo: sobra efectivo. Negativo: falta."""
        return self.efectivo_contado - self.efectivo_sistema
