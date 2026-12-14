"""
Vistas para impresión y generación de PDF de los formularios.

Estrategia:
- "imprimir": muestra la plantilla HTML lista para imprimir (Ctrl+P del navegador,
  con CSS @media print).
- "pdf": genera un PDF descargable usando ReportLab que replica visualmente
  el formulario físico de Econotec.
"""
from io import BytesIO
from decimal import Decimal
import base64
import binascii

from django.http import HttpResponse
from django.shortcuts import get_object_or_404, render
from django.utils import timezone

from .models import IngresoEquipo, SalidaEquipo
from .permisos import admin_requerido, tecnico_requerido
from .qr_utils import qr_data_uri_para_ingreso, url_hoja_movil, qr_png_bytes_para_ingreso
from .retencion import porcentajes_retencion


# ═════════════════════════════════════════════════════════════════
# Versiones HTML imprimibles (para Ctrl+P o "Guardar como PDF" del navegador)
# ═════════════════════════════════════════════════════════════════

@tecnico_requerido
def ingreso_imprimir(request, pk):
    """Vista HTML lista para imprimir, con formato idéntico al papel."""
    ingreso = get_object_or_404(
        IngresoEquipo.objects.select_related('cliente'),
        pk=pk,
    )
    return render(request, 'ingresos/imprimir.html', {
        'ingreso': ingreso,
        'cliente': ingreso.cliente,
        'qr_data_uri': qr_data_uri_para_ingreso(request, ingreso),
        'qr_url': url_hoja_movil(request, ingreso),
    })


@tecnico_requerido
def ingreso_imprimir_qr(request, pk):
    """Muestra una página optimizada para imprimir 2 QRs del equipo."""
    ingreso = get_object_or_404(
        IngresoEquipo.objects.select_related('cliente'),
        pk=pk,
    )
    return render(request, 'ingresos/imprimir_qr.html', {
        'ingreso': ingreso,
        'cliente': ingreso.cliente,
        'qr_data_uri': qr_data_uri_para_ingreso(request, ingreso),
    })


@tecnico_requerido
def ingreso_qr_png(request, pk):
    """
    Descarga el código QR del equipo como imagen PNG.

    El QR es el mismo híbrido (datos embebidos + enlace a la hoja del técnico).
    Se sirve como descarga con un nombre de archivo basado en el código del
    equipo, p.ej. 'QR_Econotec_G3.png'.
    """
    ingreso = get_object_or_404(
        IngresoEquipo.objects.select_related('cliente'),
        pk=pk,
    )
    png = qr_png_bytes_para_ingreso(request, ingreso)
    response = HttpResponse(png, content_type='image/png')
    nombre = f'QR_Econotec_{ingreso.codigo_equipo}.png'
    response['Content-Disposition'] = f'attachment; filename="{nombre}"'
    return response


@tecnico_requerido
def salida_imprimir(request, pk):
    salida = get_object_or_404(
        SalidaEquipo.objects.select_related('ingreso', 'ingreso__cliente', 'tecnico_reparo')
        .prefetch_related('ingreso__abonos'),
        pk=pk,
    )
    return render(request, 'salidas/imprimir.html', {
        'salida': salida,
        'ingreso': salida.ingreso,
        'cliente': salida.ingreso.cliente,
        'mensaje_estado_salida': _mensaje_estado_salida(salida),
        'estado_finalizado': _estado_finalizado_salida(salida),
        # Mismo criterio que el aviso «Su equipo salió de la oficina el …».
        'salio_de_oficina': salida.cliente_ya_retiro or salida.estado_reparacion == 'retirado',
        'pagos_detallados': _pagos_detallados_salida(salida),
    })


def _salida_facturada_or_404(pk):
    return get_object_or_404(
        SalidaEquipo.objects.select_related('ingreso', 'ingreso__cliente', 'tecnico_reparo', 'registrado_por')
        .prefetch_related('ingreso__abonos'),
        pk=pk,
        factura_realizada='si',
    )


def _q_money(valor):
    valor = valor if valor is not None else Decimal('0.00')
    return Decimal(valor).quantize(Decimal('0.01'))


def _money_text_es(valor):
    valor = _q_money(valor)
    texto = f'{valor:,.2f}'
    texto = texto.replace(',', '\x00').replace('.', ',').replace('\x00', '.')
    return f'${texto}'


def _numero_factura_salida(salida):
    ingreso = salida.ingreso
    if ingreso.numero_factura:
        return ingreso.numero_factura
    if salida.numero_recibo:
        return salida.numero_recibo
    return f'FAC-{salida.pk:04d}'


def _descripcion_equipo_factura(ingreso):
    partes = [
        ingreso.tipo_equipo_display,
        ingreso.marca,
        ingreso.modelo_serie_detalle,
    ]
    return ' '.join(str(p).strip() for p in partes if str(p or '').strip())


def _factura_items_salida(salida):
    ingreso = salida.ingreso
    equipo = _descripcion_equipo_factura(ingreso) or ingreso.codigo_equipo
    items = []

    def agregar(descripcion, precio, detalle='', codigo=''):
        precio = _q_money(precio)
        if precio <= 0:
            return
        items.append({
            'descripcion': descripcion,
            'detalle': detalle,
            'codigo': codigo,
            'cantidad': 1,
            'precio_unitario': precio,
            'total': precio,
        })

    if salida.estado_reparacion == 'revision':
        agregar(
            f'Revisión técnica - Equipo {ingreso.codigo_equipo}',
            ingreso.valor_servicio_a_cobrar,
            equipo,
            ingreso.codigo_equipo,
        )
    elif ingreso.reparacion_cancelada:
        descripcion = f'Revisión / diagnóstico técnico - Equipo {ingreso.codigo_equipo}'
        detalle = equipo
        if salida.tiene_valor_acordado_adicional:
            descripcion = f'Cobro adicional de finalización - Equipo {ingreso.codigo_equipo}'
            detalle = salida.motivo_valor_acordado_adicional or equipo
        agregar(
            descripcion,
            ingreso.valor_servicio_a_cobrar,
            detalle,
            ingreso.codigo_equipo,
        )
    else:
        agregar(
            f'Servicio técnico y reparación - Equipo {ingreso.codigo_equipo}',
            ingreso.valor_acordado or ingreso.valor_servicio_a_cobrar,
            equipo,
            ingreso.codigo_equipo,
        )
        if salida.tiene_valor_acordado_adicional:
            agregar(
                'Valor adicional acordado',
                salida.valor_acordado_adicional,
                salida.motivo_valor_acordado_adicional,
                'ADIC',
            )

    agregar('Valor a domicilio', ingreso.valor_domicilio_aplicable,
            'Servicio a domicilio.', 'DOM')

    bodegaje_cobrado = sum(
        (
            abono.bodegaje_monto_aplicado or Decimal('0.00')
            for abono in ingreso.abonos.all()
            if abono.bodegaje_decision == 'si'
        ),
        Decimal('0.00'),
    )
    if bodegaje_cobrado <= 0 and salida.bodegaje_aplicado_al_pago:
        bodegaje_cobrado = salida.bodegaje_monto_congelado or Decimal('0.00')
    agregar('Bodegaje aplicado', bodegaje_cobrado, 'Cargo por días de bodegaje cobrados al cliente.', 'BOD')

    if not items:
        items.append({
            'descripcion': f'Servicio registrado - Equipo {ingreso.codigo_equipo}',
            'detalle': equipo,
            'codigo': ingreso.codigo_equipo,
            'cantidad': 1,
            'precio_unitario': Decimal('0.00'),
            'total': Decimal('0.00'),
        })
    return items


def _usuario_nombre(user):
    if not user or not getattr(user, 'is_authenticated', False):
        return '—'
    return (f'{user.first_name} {user.last_name}'.strip()) or user.username


def _factura_salida_contexto(salida, usuario=None):
    ingreso = salida.ingreso
    cliente = ingreso.cliente
    items = _factura_items_salida(salida)
    pagos_detallados = _pagos_detallados_salida(salida)
    total_facturado = _q_money(sum((item['total'] for item in items), Decimal('0.00')))
    total_pagado = _q_money(sum((pago['monto'] for pago in pagos_detallados), Decimal('0.00')))
    saldo_factura = _q_money(total_facturado - total_pagado)
    registrado_por = salida.registrado_por

    return {
        'salida': salida,
        'ingreso': ingreso,
        'cliente': cliente,
        'numero_factura': _numero_factura_salida(salida),
        'factura_cliente_nombre': salida.factura_nombres or cliente.nombres,
        'factura_cliente_cedula': salida.factura_cedula or cliente.cedula,
        'factura_cliente_correo': salida.factura_correo or cliente.correo,
        'factura_cliente_sector': cliente.sector_display,
        'factura_items': items,
        'pagos_detallados': pagos_detallados,
        'total_facturado': total_facturado,
        'total_pagado': total_pagado,
        'saldo_factura': saldo_factura,
        'saldo_factura_abs': abs(saldo_factura),
        'saldo_factura_negativo': saldo_factura < 0,
        'factura_estado_label': 'Pendiente' if saldo_factura > 0 else 'Pagado',
        'fecha_impresion': timezone.localtime(timezone.now()),
        'usuario_impresion_nombre': _usuario_nombre(usuario),
        'bodega_factura': ingreso.sede_display_corto,
        'descripcion_factura': ' / '.join(item['descripcion'] for item in items),
        'firma_cliente_disponible': bool(ingreso.firma_cliente and ingreso.firma_cliente_imagen),
        'registrado_por_nombre': (
            (f'{registrado_por.first_name} {registrado_por.last_name}'.strip() or registrado_por.username)
            if registrado_por else '—'
        ),
    }


@tecnico_requerido
def salida_factura_imprimir(request, pk):
    salida = _salida_facturada_or_404(pk)
    return render(request, 'facturas/salida_imprimir.html', _factura_salida_contexto(salida, request.user))


def _money_text(valor):
    valor = valor if valor is not None else Decimal('0.00')
    return f'$ {valor:.2f}'


def _detalle_partes_mixtas(partes):
    detalle = []
    for parte in partes or []:
        detalle.append(
            f"Parte {parte['numero']}: {_money_text(parte['monto'])} · {parte['detalle']}"
        )
    return '; '.join(detalle)


def _detalle_pago_simple(obj, metodo, banco_attr='banco', banco_otro_attr='banco_otro',
                         tarjeta_attr='tarjeta_app', comprobante_attr='comprobante_url'):
    detalles = []
    if metodo == 'transferencia':
        banco = getattr(obj, banco_otro_attr, '') if getattr(obj, banco_attr, '') == 'otro' else ''
        if not banco:
            getter = getattr(obj, f'get_{banco_attr}_display', None)
            banco = getter() if getter else getattr(obj, banco_attr, '')
        if banco:
            detalles.append(f'Banco: {banco}')
    elif metodo == 'tarjeta':
        getter = getattr(obj, f'get_{tarjeta_attr}_display', None)
        tarjeta = getter() if getter and getattr(obj, tarjeta_attr, '') else getattr(obj, tarjeta_attr, '')
        if tarjeta:
            detalles.append(f'Tarjeta/App: {tarjeta}')

    comprobante = getattr(obj, comprobante_attr, '')
    if comprobante:
        detalles.append(f'Comprobante: {comprobante}')
    return ' · '.join(detalles)


def _pagos_detallados_ingreso(ingreso):
    """Historial económico del ingreso antes del pago propio de la salida."""
    pagos = []

    if ingreso.diagnostico_inmediato == 'si' and ingreso.valor_diagnostico and ingreso.valor_diagnostico > 0:
        detalle = _detalle_partes_mixtas(ingreso.diagnostico_mixto_partes)
        if not detalle:
            detalle = _detalle_pago_simple(
                ingreso,
                ingreso.diagnostico_metodo,
                banco_attr='diagnostico_banco',
                banco_otro_attr='diagnostico_banco_otro',
                tarjeta_attr='diagnostico_tarjeta_app',
                comprobante_attr='diagnostico_comprobante_url',
            )
        pagos.append({
            'fecha': ingreso.fecha_ingreso,
            'concepto': 'Diagnóstico rápido',
            'monto': ingreso.valor_diagnostico,
            'metodo': ingreso.get_diagnostico_metodo_display(),
            'detalle': detalle or '—',
        })

    if ingreso.abono_anticipo and ingreso.abono_anticipo > 0:
        detalle = _detalle_partes_mixtas(ingreso.anticipo_mixto_partes)
        if not detalle:
            detalle = _detalle_pago_simple(
                ingreso,
                ingreso.anticipo_metodo,
                banco_attr='anticipo_banco',
                banco_otro_attr='anticipo_banco_otro',
                tarjeta_attr='anticipo_tarjeta_app',
                comprobante_attr='anticipo_comprobante_url',
            )
        pagos.append({
            'fecha': ingreso.fecha_ingreso,
            'concepto': 'Anticipo / abono inicial',
            'monto': ingreso.abono_anticipo,
            'metodo': ingreso.get_anticipo_metodo_display(),
            'detalle': detalle or '—',
        })

    if ingreso.domicilio_cobrado and ingreso.domicilio_cobrado > 0:
        detalle = _detalle_partes_mixtas(ingreso.domicilio_mixto_partes)
        if not detalle:
            detalle = _detalle_pago_simple(
                ingreso,
                ingreso.domicilio_metodo,
                banco_attr='domicilio_banco',
                banco_otro_attr='domicilio_banco_otro',
                tarjeta_attr='domicilio_tarjeta_app',
                comprobante_attr='domicilio_comprobante_url',
            )
        pagos.append({
            'fecha': ingreso.fecha_ingreso,
            'concepto': 'Domicilio',
            'monto': ingreso.domicilio_cobrado,
            'metodo': ingreso.get_domicilio_metodo_display(),
            'detalle': detalle or '—',
        })

    for abono in ingreso.abonos.all().order_by('fecha', 'creado'):
        detalle = _detalle_pago_simple(abono, abono.metodo)
        extras = []
        if abono.numero_recibo:
            extras.append(f'Recibo: {abono.numero_recibo}')
        if abono.bodegaje_decision == 'si':
            extras.append(f'Incluye bodegaje: {_money_text(abono.bodegaje_monto_aplicado)}')
        elif abono.bodegaje_decision == 'no':
            extras.append('Bodegaje perdonado')
        if abono.observaciones:
            extras.append(abono.observaciones)
        if extras:
            detalle = ' · '.join(part for part in [detalle, *extras] if part)
        pagos.append({
            'fecha': abono.fecha,
            'concepto': 'Abono registrado',
            'monto': abono.monto,
            'metodo': abono.get_metodo_display(),
            'detalle': detalle or '—',
        })

    return pagos


def _pagos_detallados_salida(salida):
    """Historial económico completo, incluido el pago propio de la salida."""
    ingreso = salida.ingreso
    pagos = _pagos_detallados_ingreso(ingreso)

    if salida.valor_final_cobrado and salida.valor_final_cobrado > 0:
        detalle = _detalle_partes_mixtas(salida.pago_mixto_partes)
        if not detalle:
            detalle = _detalle_pago_simple(
                salida,
                salida.metodo_pago_final,
                banco_attr='banco',
                banco_otro_attr='banco_otro',
                tarjeta_attr='tarjeta_app',
                comprobante_attr='comprobante_url',
            )
        if salida.numero_recibo:
            detalle = ' · '.join(part for part in [detalle, f'Recibo: {salida.numero_recibo}'] if part)
        pagos.append({
            'fecha': salida.fecha_salida,
            'concepto': 'Pago al finalizar',
            'monto': salida.valor_final_cobrado,
            'metodo': salida.get_metodo_pago_final_display(),
            'detalle': detalle or '—',
        })

    return pagos


def _mensaje_estado_salida(salida):
    estado = salida.estado_reparacion
    if salida.cliente_ya_retiro or estado == 'retirado':
        fecha = salida.fecha_retiro_real or salida.fecha_salida
        return f'Su equipo salió de la oficina el {fecha.strftime("%d/%m/%Y")}.'
    if estado == 'revision':
        if salida.en_equipo_prueba:
            inicio = 'Su equipo se encuentra en prueba'
        elif salida.sin_reparar_por_retirar:
            inicio = 'Por favor, venga a retirar su equipo en estado de revisión'
        else:
            inicio = 'Su equipo está listo para su retiro en estado de revisión'
        if salida.ingreso.diferencia > 0:
            return f'{inicio}. Debe cancelar el saldo pendiente antes de retirarlo.'
        return f'{inicio}.'
    if estado == 'no_reparable':
        return 'Por favor, venga a retirar su equipo. No se pudo reparar.'
    if estado == 'cliente_no_acepta':
        return 'Por favor, venga a retirar su equipo. El cliente no aceptó la reparación.'
    if estado == 'garantia':
        return 'Su equipo ya está listo para su retiro por garantía.'
    if estado == 'garantia_fallos_adicionales':
        return 'Su equipo ya está listo para su retiro por garantía con fallos adicionales pendientes.'
    if estado == 'cortesia':
        return 'Su equipo de cortesía está finalizado y listo para retiro, sin cobro.'
    return 'Su equipo ya está listo para su retiro.'


def _estado_finalizado_salida(salida):
    """Resultado con el que se finalizó el equipo, para el acta.

    Al confirmar la salida de la oficina, «Reparado — pendiente de retiro»
    pasa a «Salió de la oficina» (los demás resultados se conservan). El acta
    debe seguir mostrando el resultado de la finalización; la salida solo
    aporta su fecha, que va en el recuadro de abajo. «Deshacer salida» hace
    la misma conversión al revés.
    """
    if salida.estado_reparacion == 'retirado' and not salida.finalizado_a_domicilio:
        return 'pendiente_retiro'
    return salida.estado_reparacion


# ═════════════════════════════════════════════════════════════════
# Versiones PDF descargables (ReportLab)
# ═════════════════════════════════════════════════════════════════

# Color naranja Econotec
ECO_NARANJA = (0xF9 / 255, 0x76 / 255, 0x18 / 255)
ECO_GRIS_BORDE = (0.78, 0.78, 0.78)

# Paletas de los PDF. La hoja de ingreso y el resto de documentos usan la
# naranja de Econotec; el acta de equipo finalizado (y su anexo económico)
# usa verde para distinguirla a simple vista de la hoja de ingreso.
PDF_TEMA_NARANJA = {
    'principal': ECO_NARANJA,
    'cabecera': (1, 0.95, 0.90),
    'fondo': (1, 0.97, 0.94),
    'fondo_reporte': (1, 0.98, 0.96),
    'borde': (0.93, 0.78, 0.66),
    'divisor': (0.95, 0.88, 0.82),
    'borde_tabla': (0.88, 0.72, 0.6),
    'borde_anexo': (0.88, 0.78, 0.72),
    'aviso_borde': (0.88, 0.68, 0.2),
    'aviso_fondo': (1, 0.98, 0.88),
    'aviso_texto': (0.43, 0.30, 0.0),
    'marco': False,
}

# Verde oscuro (#166534) para títulos y bordes; verdes muy claros para fondos.
ECO_VERDE = (0x16 / 255, 0x65 / 255, 0x34 / 255)
PDF_TEMA_VERDE = {
    'principal': ECO_VERDE,
    'cabecera': (0xE8 / 255, 0xF5 / 255, 0xEC / 255),
    'fondo': (0xF0 / 255, 0xFA / 255, 0xF3 / 255),
    'fondo_reporte': (0xF6 / 255, 0xFC / 255, 0xF8 / 255),
    'borde': (0x9F / 255, 0xD4 / 255, 0xB0 / 255),
    'divisor': (0xD4 / 255, 0xEC / 255, 0xDB / 255),
    'borde_tabla': (0x86 / 255, 0xC4 / 255, 0x9B / 255),
    'borde_anexo': (0x9F / 255, 0xD4 / 255, 0xB0 / 255),
    'aviso_borde': (0x2F / 255, 0x85 / 255, 0x5A / 255),
    'aviso_fondo': (0xEC / 255, 0xF8 / 255, 0xF0 / 255),
    'aviso_texto': (0x14 / 255, 0x53 / 255, 0x2D / 255),
    'marco': True,
}

# Ladrillo claro (#B54A3C, un poco más claro que rgb(171, 49, 33)) para la
# hoja de ingreso, y rosados muy suaves para sus fondos.
ECO_LADRILLO = (0xB5 / 255, 0x4A / 255, 0x3C / 255)
PDF_TEMA_LADRILLO = {
    'principal': ECO_LADRILLO,
    'cabecera': (0xFB / 255, 0xEC / 255, 0xE9 / 255),
    'fondo': (0xFD / 255, 0xF3 / 255, 0xF1 / 255),
    'fondo_reporte': (0xFE / 255, 0xF7 / 255, 0xF6 / 255),
    'borde': (0xE6 / 255, 0xB3 / 255, 0xAB / 255),
    'divisor': (0xF3 / 255, 0xDA / 255, 0xD6 / 255),
    'borde_tabla': (0xDB / 255, 0x9C / 255, 0x92 / 255),
    'borde_anexo': (0xE6 / 255, 0xB3 / 255, 0xAB / 255),
    'aviso_borde': ECO_LADRILLO,
    'aviso_fondo': (0xFD / 255, 0xF3 / 255, 0xF1 / 255),
    'aviso_texto': (0x7A / 255, 0x2A / 255, 0x1F / 255),
    'marco': False,
}

# Azul marino (#1F3B6E) para el registro de venta de productos, con azules
# muy suaves para sus fondos y bordes.
ECO_AZUL_MARINO = (0x1F / 255, 0x3B / 255, 0x6E / 255)
PDF_TEMA_AZUL_MARINO = {
    'principal': ECO_AZUL_MARINO,
    'cabecera': (0xEA / 255, 0xF0 / 255, 0xF8 / 255),
    'fondo': (0xF2 / 255, 0xF6 / 255, 0xFB / 255),
    'fondo_reporte': (0xF7 / 255, 0xF9 / 255, 0xFD / 255),
    'borde': (0xB7 / 255, 0xC6 / 255, 0xDD / 255),
    'divisor': (0xD9 / 255, 0xE2 / 255, 0xEF / 255),
    'borde_tabla': (0x9D / 255, 0xB2 / 255, 0xD1 / 255),
    'borde_anexo': (0xB7 / 255, 0xC6 / 255, 0xDD / 255),
    'aviso_borde': ECO_AZUL_MARINO,
    'aviso_fondo': (0xF2 / 255, 0xF6 / 255, 0xFB / 255),
    'aviso_texto': (0x15 / 255, 0x29 / 255, 0x4D / 255),
    'marco': False,
}


def _draw_marco_pagina(c, width, height, color):
    """Marco doble alrededor de la hoja (borde grueso + filete interior)."""
    from reportlab.lib.colors import Color

    c.saveState()
    c.setStrokeColor(Color(*color))
    c.setLineWidth(1.6)
    c.rect(16, 16, width - 32, height - 32, stroke=1, fill=0)
    c.setLineWidth(0.5)
    c.rect(20, 20, width - 40, height - 40, stroke=1, fill=0)
    c.restoreState()


def _setup_pdf(buf, title='Documento Econotec'):
    """Crea un canvas A4 y devuelve (canvas, width, height)."""
    from reportlab.pdfgen import canvas
    from reportlab.lib.pagesizes import A4

    c = canvas.Canvas(buf, pagesize=A4)
    c.setTitle(title)
    width, height = A4
    return c, width, height


def _draw_header_econotec(c, width, height, doc_title, tema=None):
    """Dibuja el cabezal con logo, nombre y datos de Econotec."""
    from reportlab.lib.colors import Color, black
    from reportlab.lib.utils import ImageReader
    from django.conf import settings
    import os

    tema = tema or PDF_TEMA_NARANJA
    naranja = Color(*tema['principal'])
    if tema.get('marco'):
        _draw_marco_pagina(c, width, height, tema['principal'])

    # Logo oficial Econotec — cargado desde /static/logo.jpg
    logo_path = os.path.join(settings.BASE_DIR, 'static', 'logo.jpg')
    if not os.path.exists(logo_path):
        logo_path = os.path.join(settings.BASE_DIR, 'static', 'logo.png')

    logo_size = 50
    logo_x = width / 2 - logo_size / 2
    logo_y = height - 75

    if os.path.exists(logo_path):
        try:
            logo = ImageReader(logo_path)
            # Fondo negro circular tras el logo (porque el logo tiene fondo oscuro)
            c.setFillColor(Color(0.1, 0.1, 0.1))
            c.circle(width / 2, logo_y + logo_size / 2, logo_size / 2 + 1, fill=1, stroke=0)
            c.drawImage(logo, logo_x, logo_y, width=logo_size, height=logo_size,
                        mask='auto', preserveAspectRatio=True)
        except Exception:
            # Fallback: círculo con texto
            c.setFillColor(naranja)
            c.circle(width / 2, logo_y + logo_size / 2, 16, fill=1, stroke=0)
            c.setFillColor(Color(1, 1, 1))
            c.setFont('Helvetica-Bold', 18)
            c.drawCentredString(width / 2, logo_y + logo_size / 2 - 6, 'O')
    else:
        # Fallback si no hay logo
        c.setFillColor(naranja)
        c.circle(width / 2, logo_y + logo_size / 2, 16, fill=1, stroke=0)
        c.setFillColor(Color(1, 1, 1))
        c.setFont('Helvetica-Bold', 18)
        c.drawCentredString(width / 2, logo_y + logo_size / 2 - 6, 'O')

    # Título grande del documento
    c.setFillColor(naranja)
    c.setFont('Helvetica-Bold', 22)
    c.drawCentredString(width / 2, height - 95, doc_title)

    # Direcciones (texto pequeño negro)
    c.setFillColor(black)
    c.setFont('Helvetica', 8)
    info_lines = [
        'Guayaquil: Sauces 8 Mz 462 Solar / 6 Piso 2 Oficina 2',
        'Quito: Av. Amazonas y 18 de septiembre / Piso 2 Oficina 102',
        'Celular / WhatsApp: 0963289727 — 0980758747',
        'Web: https://econotec-ec.com/   Correo: econotec002@gmail.com',
    ]
    y = height - 112
    for line in info_lines:
        c.drawCentredString(width / 2, y, line)
        y -= 11

    return y - 8  # devuelve la y donde empezar el cuerpo


def _draw_label_value(c, x, y, label, value, label_w=140, font_size=9, line_w=300, tema=None):
    """Dibuja una línea estilo formulario: 'Etiqueta: ___valor___'."""
    from reportlab.lib.colors import Color, black

    naranja = Color(*(tema or PDF_TEMA_NARANJA)['principal'])
    c.setFillColor(naranja)
    c.setFont('Helvetica-Bold', font_size)
    c.drawString(x, y, label)

    # Línea
    c.setStrokeColor(Color(0.6, 0.6, 0.6))
    c.setLineWidth(0.4)
    c.line(x + label_w, y - 1, x + label_w + line_w, y - 1)

    # Valor
    c.setFillColor(black)
    c.setFont('Helvetica', font_size)
    c.drawString(x + label_w + 4, y + 1, str(value or '—'))


def _signature_image_reader(data_uri):
    if not data_uri or not data_uri.startswith('data:image/png;base64,'):
        return None
    try:
        raw = base64.b64decode(data_uri.split(',', 1)[1], validate=True)
    except (binascii.Error, ValueError, IndexError):
        return None

    from reportlab.lib.utils import ImageReader
    return ImageReader(BytesIO(raw))


def _draw_signature_image(c, data_uri, x, y, w, h):
    imagen = _signature_image_reader(data_uri)
    if not imagen:
        return
    try:
        c.drawImage(imagen, x, y, width=w, height=h, mask='auto', preserveAspectRatio=True, anchor='c')
    except Exception:
        return


def _draw_static_image(c, filename, x, y, w, h):
    from django.conf import settings
    from reportlab.lib.utils import ImageReader
    import os

    image_path = os.path.join(settings.BASE_DIR, 'static', filename)
    if not os.path.exists(image_path):
        return
    try:
        imagen = ImageReader(image_path)
        c.drawImage(imagen, x, y, width=w, height=h, mask='auto')
    except Exception:
        return


def _draw_box_field(c, x, y, w, h, label, value, fill_label_color=None, tema=None):
    """Dibuja una caja con etiqueta arriba y valor adentro (estilo Equipo N°)."""
    from reportlab.lib.colors import Color, black

    naranja = Color(*(tema or PDF_TEMA_NARANJA)['principal'])
    if fill_label_color is None:
        fill_label_color = naranja

    # Etiqueta
    c.setFillColor(fill_label_color)
    c.setFont('Helvetica-Bold', 9)
    c.drawString(x, y + h + 3, label)

    # Caja
    c.setStrokeColor(naranja)
    c.setLineWidth(1)
    c.rect(x, y, w, h, stroke=1, fill=0)

    # Valor centrado
    c.setFillColor(black)
    c.setFont('Helvetica-Bold', 14)
    c.drawCentredString(x + w / 2, y + h / 2 - 4, str(value or ''))


def _draw_checkbox_row(c, x, y, items, marcado_key=None, tema=None):
    """Dibuja una fila de checkboxes tipo: [ ] Impresora  [ ] Laptop ..."""
    from reportlab.lib.colors import Color, black

    naranja = Color(*(tema or PDF_TEMA_NARANJA)['principal'])
    c.setFont('Helvetica-Bold', 9)
    cur_x = x
    for key, label in items:
        # Caja
        c.setStrokeColor(naranja)
        c.setLineWidth(0.8)
        c.rect(cur_x, y - 2, 12, 12, stroke=1, fill=0)
        if key == marcado_key:
            c.setFillColor(black)
            c.setFont('Helvetica-Bold', 13)
            c.drawString(cur_x + 1.5, y, 'X')
            c.setFont('Helvetica-Bold', 9)
        # Texto
        c.setFillColor(naranja)
        c.drawString(cur_x + 16, y + 1, label)
        cur_x += 70 + len(label) * 1.5  # espaciado dinámico


def _draw_paragraph(c, x, y, label, text, max_w=520, font_size=9, lines=3, tema=None):
    """Dibuja un párrafo con etiqueta arriba y subrayado por cada línea."""
    from reportlab.lib.colors import Color, black

    naranja = Color(*(tema or PDF_TEMA_NARANJA)['principal'])
    c.setFillColor(naranja)
    c.setFont('Helvetica-Bold', font_size)
    c.drawString(x, y, label)

    # Texto
    c.setFillColor(black)
    c.setFont('Helvetica', font_size)
    text = (text or '').strip()

    line_h = 14
    cy = y - 15
    # Word-wrap simple
    palabras = text.split()
    line = ''
    cuenta_lineas = 0
    for w in palabras:
        prueba = (line + ' ' + w).strip()
        if c.stringWidth(prueba, 'Helvetica', font_size) > max_w:
            c.drawString(x, cy, line)
            c.setStrokeColor(Color(0.6, 0.6, 0.6))
            c.line(x, cy - 2, x + max_w, cy - 2)
            cy -= line_h
            line = w
            cuenta_lineas += 1
            if cuenta_lineas >= lines:
                break
        else:
            line = prueba
    if line and cuenta_lineas < lines:
        c.drawString(x, cy, line)
        c.setStrokeColor(Color(0.6, 0.6, 0.6))
        c.line(x, cy - 2, x + max_w, cy - 2)
        cy -= line_h
        cuenta_lineas += 1
    # Líneas vacías restantes para "rellenar" el formulario
    while cuenta_lineas < lines:
        c.setStrokeColor(Color(0.6, 0.6, 0.6))
        c.line(x, cy - 2, x + max_w, cy - 2)
        cy -= line_h
        cuenta_lineas += 1

    return cy


def _texto_una_linea(c, texto, font, size, max_w):
    """Recorta un texto a una línea con «…» si no entra en el ancho."""
    texto = ' '.join(str(texto or '').split()) or '—'
    if c.stringWidth(texto, font, size) <= max_w:
        return texto
    while texto and c.stringWidth(f'{texto}…', font, size) > max_w:
        texto = texto[:-1]
    return f'{texto.rstrip()}…'


def _draw_cliente_card(c, x, y, ancho, cliente, tema=None):
    """Cuadro con los datos del cliente tomados en la solicitud de ingreso.

    Devuelve la coordenada y libre debajo del cuadro.
    """
    from reportlab.lib.colors import Color, black

    tema = tema or PDF_TEMA_NARANJA
    naranja = Color(*tema['principal'])
    gris = Color(0.42, 0.42, 0.42)
    borde = Color(*tema['borde'])
    divisor = Color(*tema['divisor'])
    cabecera_h = 20
    fila_h = 30
    alto = cabecera_h + fila_h * 2 + 6

    # Marco y cabecera
    c.setLineWidth(0.9)
    c.setStrokeColor(borde)
    c.setFillColorRGB(1, 1, 1)
    c.roundRect(x, y - alto, ancho, alto, 6, stroke=1, fill=1)
    c.setFillColorRGB(*tema['cabecera'])
    c.roundRect(x, y - cabecera_h, ancho, cabecera_h, 6, stroke=0, fill=1)
    c.rect(x, y - cabecera_h, ancho, cabecera_h / 2, stroke=0, fill=1)
    c.setStrokeColor(borde)
    c.line(x, y - cabecera_h, x + ancho, y - cabecera_h)
    c.setFillColor(naranja)
    c.rect(x, y - cabecera_h + 5, 3, cabecera_h - 10, stroke=0, fill=1)
    c.setFont('Helvetica-Bold', 9.5)
    c.drawString(x + 11, y - 13.5, 'DATOS DEL CLIENTE')
    c.setFillColor(gris)
    c.setFont('Helvetica-Oblique', 7)
    c.drawRightString(x + ancho - 10, y - 13, 'Tomados en la solicitud de ingreso')

    nombre_w = ancho * 0.48
    resto_w = (ancho - nombre_w) / 2
    filas = [
        [
            ('NOMBRES DEL CLIENTE', cliente.nombres, nombre_w),
            ('CÉDULA O RUC', cliente.cedula, resto_w),
            ('WHATSAPP', cliente.whatsapp, resto_w),
        ],
        [
            ('CORREO', cliente.correo, nombre_w),
            ('SECTOR', cliente.sector_display if cliente.sector else '', ancho - nombre_w),
        ],
    ]
    fila_y = y - cabecera_h
    for indice_fila, celdas in enumerate(filas):
        if indice_fila:
            c.setStrokeColor(divisor)
            c.setLineWidth(0.6)
            c.line(x + 8, fila_y, x + ancho - 8, fila_y)
        celda_x = x
        for indice, (etiqueta, valor, celda_w) in enumerate(celdas):
            if indice:
                c.setStrokeColor(divisor)
                c.setLineWidth(0.6)
                c.line(celda_x, fila_y - 5, celda_x, fila_y - fila_h + 3)
            c.setFillColor(gris)
            c.setFont('Helvetica-Bold', 6.6)
            c.drawString(celda_x + 10, fila_y - 11, etiqueta)
            c.setFillColor(black)
            c.setFont('Helvetica-Bold', 9.2)
            c.drawString(
                celda_x + 10,
                fila_y - 24,
                _texto_una_linea(c, valor, 'Helvetica-Bold', 9.2, celda_w - 18),
            )
            celda_x += celda_w
        fila_y -= fila_h
    return y - alto - 12


def _draw_reporte_tecnico_card(c, x, y, ancho, ingreso, max_lineas=6, tema=None):
    """Cuadro con el reporte del técnico (lo que se le realizó al equipo).

    Siempre se dibuja: si el técnico no escribió nada, lo dice claramente.
    Devuelve la coordenada y libre debajo del cuadro.
    """
    from reportlab.lib.colors import Color, black
    from reportlab.lib.utils import simpleSplit

    tema = tema or PDF_TEMA_NARANJA
    naranja = Color(*tema['principal'])
    gris = Color(0.42, 0.42, 0.42)
    font, size, leading = 'Helvetica', 8.6, 11
    texto = (ingreso.reporte_tecnico or '').strip()
    lineas = []
    for parrafo in texto.splitlines():
        if parrafo.strip():
            lineas.extend(simpleSplit(parrafo.strip(), font, size, ancho - 22))
    if len(lineas) > max_lineas:
        lineas = lineas[:max_lineas]
        lineas[-1] = f'{lineas[-1].rstrip()[:-1]}…'

    autor = ''
    if texto and ingreso.reporte_por_id:
        usuario = ingreso.reporte_por
        autor = (usuario.get_full_name() or usuario.username).strip()

    cuerpo_h = max(len(lineas), 1) * leading
    alto = 22 + cuerpo_h + 10
    c.setLineWidth(0.9)
    c.setStrokeColor(Color(*tema['borde']))
    c.setFillColorRGB(*tema['fondo_reporte'])
    c.roundRect(x, y - alto, ancho, alto, 6, stroke=1, fill=1)
    c.setFillColor(naranja)
    c.rect(x, y - alto + 6, 3, alto - 12, stroke=0, fill=1)
    c.setFont('Helvetica-Bold', 9.5)
    c.drawString(x + 11, y - 14, 'REPORTE DEL TÉCNICO')
    c.setFillColor(gris)
    c.setFont('Helvetica', 7)
    c.drawString(
        x + 11 + c.stringWidth('REPORTE DEL TÉCNICO', 'Helvetica-Bold', 9.5) + 6,
        y - 14,
        '· lo que se le realizó al equipo',
    )
    if autor:
        c.setFont('Helvetica-Oblique', 7)
        c.drawRightString(x + ancho - 10, y - 14, f'Escrito por: {autor}')

    linea_y = y - 28
    if lineas:
        c.setFillColor(black)
        c.setFont(font, size)
        for linea in lineas:
            c.drawString(x + 11, linea_y, linea)
            linea_y -= leading
    else:
        c.setFillColor(gris)
        c.setFont('Helvetica-Oblique', size)
        c.drawString(x + 11, linea_y, 'El técnico no registró un reporte para este equipo.')
    return y - alto - 20


PDF_INVENTARIO_CATEGORIAS = {
    'impresora': {
        'nombre': 'Impresora',
        'tipos': {
            'impresora-laser': 'Impresora Laser',
            'impresora-inyeccion': 'Impresora Inyección',
        },
    },
    'computadora': {
        'nombre': 'Computadora',
        'tipos': {
            'pc': 'PC',
            'laptops': 'Laptops',
        },
    },
    'consola': {
        'nombre': 'Consola',
        'tipos': {
            'consola-de-mesa': 'Consola de mesa',
            'portatil': 'Portátil',
        },
    },
    'celular': {'nombre': 'Celular', 'tipos': {'celular': 'Celular'}},
    'tablet': {'nombre': 'Tablet', 'tipos': {'tablet': 'Tablet'}},
    'mando': {'nombre': 'Mando', 'tipos': {'mando': 'Mando'}},
    'otros-equipos-materiales': {
        'nombre': 'Otros equipos/materiales',
        'tipos': {
            'otros-equipos-materiales': 'Otros equipos/materiales',
        },
    },
}


def _texto_slug_legible(valor):
    valor = (valor or '').strip()
    if not valor:
        return ''
    return valor.replace('-', ' ').replace('_', ' ').title()


def _valor_producto_visible(valor):
    valor = str(valor or '').strip()
    if not valor or valor.upper() in {'N/A', 'NA', 'NONE', '—', '-'}:
        return ''
    return valor


def _venta_categoria_nombre(categoria):
    info = PDF_INVENTARIO_CATEGORIAS.get(categoria or '')
    return (info or {}).get('nombre') or _texto_slug_legible(categoria)


def _venta_tipo_nombre(categoria, tipo):
    info = PDF_INVENTARIO_CATEGORIAS.get(categoria or '')
    tipo_nombre = ((info or {}).get('tipos') or {}).get(tipo or '')
    return tipo_nombre or _texto_slug_legible(tipo)


def _venta_productos_pdf_items(ingreso):
    """Detalles de productos para el PDF de venta, sin sede ni stock."""
    relaciones = list(
        ingreso.productos_inventario
        .select_related('inventario_item')
        .all()
    )
    if not relaciones:
        descripcion = (ingreso.problema_reportado or '').strip()
        return [{'titulo': descripcion or 'Producto vendido', 'detalles': []}]

    items = []
    for relacion in relaciones:
        item = relacion.inventario_item
        categoria = _valor_producto_visible(_venta_categoria_nombre(item.categoria))
        tipo = _valor_producto_visible(_venta_tipo_nombre(item.categoria, item.tipo))
        marca = _valor_producto_visible(item.marca)
        modelo = _valor_producto_visible(item.modelo)
        serie = _valor_producto_visible(item.serie)

        detalles = []
        if categoria:
            detalles.append(f'Categoría: {categoria}')
        if tipo and tipo != categoria:
            detalles.append(f'Tipo: {tipo}')
        if marca:
            detalles.append(f'Marca: {marca}')
        if modelo:
            detalles.append(f'Modelo: {modelo}')
        if serie:
            detalles.append(f'Serie: {serie}')
        observacion = (relacion.observacion or '').strip()
        if observacion:
            detalles.append(f'Observación: {observacion}')

        items.append({
            'titulo': f'{relacion.cantidad} x {item.producto}',
            'detalles': detalles,
        })
    return items


def _wrap_pdf_text(c, text, font_name, font_size, max_w, max_lines=None):
    palabras = str(text or '').split()
    if not palabras:
        return []

    lineas = []
    linea = ''
    for palabra in palabras:
        prueba = (linea + ' ' + palabra).strip()
        if linea and c.stringWidth(prueba, font_name, font_size) > max_w:
            lineas.append(linea)
            linea = palabra
            if max_lines and len(lineas) >= max_lines:
                break
        else:
            linea = prueba
    if linea and (not max_lines or len(lineas) < max_lines):
        lineas.append(linea)
    return lineas


def _clip_pdf_text(c, text, font_name, font_size, max_w):
    text = str(text or '—')
    if c.stringWidth(text, font_name, font_size) <= max_w:
        return text
    sufijo = '...'
    while text and c.stringWidth(text + sufijo, font_name, font_size) > max_w:
        text = text[:-1]
    return (text + sufijo) if text else sufijo


def _venta_metodo_pago_pdf(ingreso):
    """Método de pago del producto. El del domicilio va en su propia línea."""
    resumen = ' / '.join(
        parte for parte in (ingreso.resumen_metodos_pago or '').split(' / ')
        if parte.strip() and not parte.strip().startswith('Domicilio:')
    ).strip()
    if resumen:
        return resumen
    metodo = (ingreso.anticipo_metodo or '').strip()
    if metodo:
        return ingreso.get_anticipo_metodo_display()
    return '—'


def _draw_productos_venta_pdf(c, x, y, ingreso, max_w=510, tema=None):
    from reportlab.lib.colors import Color, black

    tema = tema or PDF_TEMA_NARANJA
    naranja = Color(*tema['principal'])
    borde = Color(*tema['borde_anexo'])

    c.setFillColor(naranja)
    c.setFont('Helvetica-Bold', 10)
    c.drawString(x, y, 'PRODUCTOS VENDIDOS')
    y -= 14

    for item in _venta_productos_pdf_items(ingreso):
        titulo_lineas = _wrap_pdf_text(c, item['titulo'], 'Helvetica-Bold', 8.8, max_w - 18, max_lines=1)
        detalle_texto = ' · '.join(item['detalles'])
        detalle_lineas = _wrap_pdf_text(c, detalle_texto, 'Helvetica', 7.6, max_w - 18, max_lines=2)
        if not titulo_lineas:
            titulo_lineas = ['Producto vendido']

        row_h = 16 + (len(titulo_lineas) * 10) + (max(len(detalle_lineas), 1) * 9)
        c.setStrokeColor(borde)
        c.setLineWidth(0.5)
        c.rect(x, y - row_h, max_w, row_h, stroke=1, fill=0)

        cy = y - 12
        c.setFillColor(black)
        c.setFont('Helvetica-Bold', 8.8)
        for linea in titulo_lineas:
            c.drawString(x + 8, cy, linea)
            cy -= 10

        c.setFont('Helvetica', 7.6)
        detalle_lineas = detalle_lineas or ['Detalle registrado en hoja de venta.']
        for linea in detalle_lineas:
            c.drawString(x + 8, cy, linea)
            cy -= 9

        y -= row_h + 6

    return y


def generar_ingreso_pdf_bytes(ingreso):
    """Genera el PDF oficial de la solicitud y devuelve su contenido en bytes."""
    from reportlab.lib.colors import Color, black

    cliente = ingreso.cliente
    buf = BytesIO()
    
    es_venta = (ingreso.sede == 'ventas')
    # La solicitud de ingreso va en ladrillo claro y el registro de venta en
    # azul marino (el acta de equipo finalizado, en verde).
    tema = PDF_TEMA_AZUL_MARINO if es_venta else PDF_TEMA_LADRILLO
    naranja = Color(*tema['principal'])
    titulo_doc = 'REGISTRO DE VENTA' if es_venta else 'SOLICITUD DE INGRESO'
    c, width, height = _setup_pdf(buf, f'{titulo_doc} {ingreso.codigo_equipo}')

    body_y = _draw_header_econotec(c, width, height, titulo_doc, tema=tema)

    # Cajas Equipo N° y Factura N° (a izquierda y derecha del título)
    lbl_codigo = 'VENTA N°' if es_venta else 'EQUIPO'
    _draw_box_field(c, 40, height - 95, 90, 32, lbl_codigo, ingreso.codigo_equipo, tema=tema)
    _draw_box_field(c, width - 130, height - 95, 90, 32, 'FACTURA N°', ingreso.numero_factura or '', tema=tema)

    # ── Datos generales ─────────────
    y = body_y - 10
    margen = 50
    line_w = 380

    if es_venta:
        _draw_label_value(c, margen, y, 'Asesor Comercial:', ingreso.asesor_comercial, label_w=120, line_w=line_w, tema=tema)
        y -= 22
        _draw_label_value(c, margen, y, 'Técnico vendió:', ingreso.tecnico_encargado_nombre, label_w=120, line_w=line_w, tema=tema)
        y -= 22
        _draw_label_value(c, margen, y, 'Fecha de Venta:', ingreso.fecha_ingreso.strftime('%d/%m/%Y'), label_w=120, line_w=line_w, tema=tema)
        y -= 22
    else:
        _draw_label_value(c, margen, y, 'Asesora Comercial:', ingreso.asesor_comercial, label_w=120, line_w=line_w, tema=tema)
        y -= 19
        _draw_label_value(c, margen, y, 'Técnico Encargado:', ingreso.tecnico_encargado_nombre, label_w=120, line_w=line_w, tema=tema)
        y -= 19
        _draw_label_value(c, margen, y, 'Fecha de Ingreso:', ingreso.fecha_ingreso.strftime('%d/%m/%Y'), label_w=120, line_w=line_w, tema=tema)
        y -= 19

    _draw_label_value(c, margen, y, 'Nombres del Cliente:', cliente.nombres, label_w=120, line_w=line_w, tema=tema)
    y -= 22 if es_venta else 19
    _draw_label_value(c, margen, y, 'Cédula o Ruc / Para la emisión de la factura:', cliente.cedula, label_w=240, line_w=260, tema=tema)
    y -= 22 if es_venta else 19
    _draw_label_value(c, margen, y, 'WhatsApp:', cliente.whatsapp, label_w=80, line_w=420, tema=tema)
    y -= 22 if es_venta else 19

    # Correo + Sector en una línea
    c.setFillColor(naranja)
    c.setFont('Helvetica-Bold', 9)
    c.drawString(margen, y, 'Correo:')
    c.setStrokeColor(Color(0.6, 0.6, 0.6))
    c.line(margen + 50, y - 1, margen + 290, y - 1)
    c.setFillColor(black)
    c.setFont('Helvetica', 9)
    c.drawString(margen + 54, y + 1, cliente.correo or '—')

    c.setFillColor(naranja)
    c.setFont('Helvetica-Bold', 9)
    c.drawString(margen + 320, y, 'Sector:')
    c.line(margen + 360, y - 1, margen + 500, y - 1)
    c.setFillColor(black)
    c.setFont('Helvetica', 9)
    c.drawString(margen + 364, y + 1, cliente.sector_display)
    if not es_venta:
        y -= 18
        _draw_label_value(c, margen, y, 'A domicilio:', ingreso.get_a_domicilio_display(), label_w=80, line_w=420, tema=tema)
    y -= 30

    if es_venta:
        # ── DETALLES DEL PRODUCTO VENDIDO ─────────
        c.setFillColor(naranja)
        c.setFont('Helvetica-Bold', 11)
        c.drawString(margen, y, 'DETALLES DEL PRODUCTO VENDIDO')
        y -= 18

        # ── Productos vendidos ─────────
        y = _draw_productos_venta_pdf(c, margen, y, ingreso, max_w=510, tema=tema)
        y -= 14

        # ── Valores ──────
        c.setFillColor(naranja)
        c.setFont('Helvetica-Bold', 9)
        c.drawString(margen, y, 'Valor total de la venta:')
        c.setStrokeColor(Color(0.6, 0.6, 0.6))
        c.line(margen + 120, y - 1, margen + 220, y - 1)
        c.setFillColor(black)
        c.setFont('Helvetica', 9)
        val_acord_str = f'$ {ingreso.valor_acordado:.2f}' if ingreso.valor_acordado is not None else '—'
        c.drawString(margen + 124, y + 1, val_acord_str)

        metodo_pago_txt = _venta_metodo_pago_pdf(ingreso)

        c.setFillColor(naranja)
        c.setFont('Helvetica-Bold', 9)
        c.drawString(margen + 250, y, 'Método de pago:')
        c.setStrokeColor(Color(0.6, 0.6, 0.6))
        c.line(margen + 340, y - 1, margen + 480, y - 1)
        c.setFillColor(black)
        c.setFont('Helvetica', 7.8)
        c.drawString(margen + 344, y + 1, _clip_pdf_text(c, metodo_pago_txt, 'Helvetica', 7.8, 165))

        # ── A domicilio (solo si se hizo) ──
        if ingreso.a_domicilio == 'si':
            y -= 20
            c.setFillColor(naranja)
            c.setFont('Helvetica-Bold', 9)
            c.drawString(margen, y, 'Valor a domicilio:')
            c.setStrokeColor(Color(0.6, 0.6, 0.6))
            c.line(margen + 120, y - 1, margen + 220, y - 1)
            c.setFillColor(black)
            c.setFont('Helvetica', 9)
            c.drawString(margen + 124, y + 1, f'$ {ingreso.valor_domicilio_aplicable:.2f}')

            metodo_domicilio = (
                ingreso.domicilio_metodo_texto
                or ingreso.get_domicilio_metodo_display()
                or '—'
            )
            c.setFillColor(naranja)
            c.setFont('Helvetica-Bold', 9)
            c.drawString(margen + 250, y, 'Pago domicilio:')
            c.line(margen + 340, y - 1, margen + 480, y - 1)
            c.setFillColor(black)
            c.setFont('Helvetica', 7.8)
            c.drawString(margen + 344, y + 1, _clip_pdf_text(c, metodo_domicilio, 'Helvetica', 7.8, 165))

            y -= 20
            total_cobrar = (ingreso.valor_acordado or 0) + ingreso.valor_domicilio_aplicable
            c.setFillColor(naranja)
            c.setFont('Helvetica-Bold', 9)
            c.drawString(margen, y, 'Total (producto + domicilio):')
            c.line(margen + 150, y - 1, margen + 250, y - 1)
            c.setFillColor(black)
            c.setFont('Helvetica-Bold', 9)
            c.drawString(margen + 154, y + 1, f'$ {total_cobrar:.2f}')

        y -= 40

        # ── Nota importante (Ventas) ──
        y -= 6
        c.setStrokeColor(naranja)
        c.setLineWidth(1)
        c.rect(margen, y - 40, 510, 40, stroke=1, fill=0)

        c.setFillColor(naranja)
        c.setFont('Helvetica-Bold', 10)
        c.drawString(margen + 6, y - 12, 'NOTA')

        c.setFillColor(black)
        c.setFont('Helvetica', 7.5)
        nota_lines = [
            'Los productos vendidos cuentan con garantía de fábrica según las políticas de cada marca.',
            'Conserve este documento para cualquier reclamo o devolución.',
        ]
        cy = y - 24
        for line in nota_lines:
            c.drawString(margen + 6, cy, line)
            cy -= 9

        y -= 80

        # ── Firmas ──
        c.setStrokeColor(Color(0.4, 0.4, 0.4))
        if ingreso.firma_cliente and ingreso.firma_cliente_imagen:
            _draw_signature_image(c, ingreso.firma_cliente_imagen, margen + 12, y + 1, 176, 32)
        _draw_static_image(c, 'firma_tecnico_recibe.png', margen + 326, y + 1, 168, 32)
        c.line(margen, y, margen + 200, y)
        c.line(margen + 310, y, margen + 510, y)

        c.setFillColor(naranja)
        c.setFont('Helvetica-Bold', 7.5)
        c.drawString(margen + 50, y - 10, 'FIRMA DEL CLIENTE')
        c.drawString(margen + 365, y - 10, 'FIRMA DEL TÉCNICO')

    else:
        # ── DETALLES DEL EQUIPO (Reparaciones) ─────────
        c.setFillColor(naranja)
        c.setFont('Helvetica-Bold', 11)
        c.drawString(margen, y, 'DETALLES DEL EQUIPO')
        y -= 18

        # Checkboxes
        tipos_fila1 = [
            ('impresora', 'IMPRESORA'), ('laptop', 'LAPTOP'),
            ('pc', 'PC'), ('monitor', 'MONITOR'), ('cpu', 'CPU'),
        ]
        tipos_fila2 = [
            ('celular', 'CELULAR'), ('tablet', 'TABLET'),
            ('consola', 'CONSOLA'), ('mando', 'MANDO'),
            ('maquina_coser', 'MAQUINA DE COSER'),
            ('otro', 'OTROS EQUIPOS'),
        ]
        _draw_checkbox_row(c, margen, y, tipos_fila1, marcado_key=ingreso.tipo_equipo, tema=tema)
        y -= 22
        _draw_checkbox_row(c, margen, y, tipos_fila2, marcado_key=ingreso.tipo_equipo, tema=tema)
        y -= 25

        _draw_label_value(c, margen, y, 'MARCA:', ingreso.marca, label_w=60, line_w=440, tema=tema)
        y -= 22
        _draw_label_value(c, margen, y, 'MODELO:', ingreso.modelo_serie, label_w=70, line_w=430, tema=tema)
        y -= 22
        _draw_label_value(c, margen, y, 'SERIE:', ingreso.serie, label_w=60, line_w=440, tema=tema)
        y -= 22
        _draw_label_value(c, margen, y, 'ACCESORIOS ENTREGADOS:', ingreso.accesorios_entregados[:60] if ingreso.accesorios_entregados else '', label_w=170, line_w=330, tema=tema)
        y -= 30

        # ── PROBLEMA REPORTADO ─────────
        y = _draw_paragraph(c, margen, y, 'PROBLEMA REPORTADO',
                           ingreso.problema_reportado, max_w=500, lines=2, tema=tema)
        y -= 12

        # ── REPORTE DEL TÉCNICO ────────
        y = _draw_paragraph(c, margen, y,
                           'REPORTE DEL TÉCNICO DETALLAR LO QUE SE LE REALIZÓ AL EQUIPO:',
                           ingreso.reporte_tecnico, max_w=500, lines=4, tema=tema)
        y -= 18

        # ── Diagnóstico / Valores ──────
        c.setFillColor(naranja)
        c.setFont('Helvetica-Bold', 9)
        c.drawString(margen, y, 'Diagnóstico Inmediato:')

        # Checkbox SI
        c.setStrokeColor(naranja)
        c.rect(margen + 130, y - 2, 12, 12, stroke=1, fill=0)
        c.drawString(margen + 117, y + 1, 'SI')
        if ingreso.diagnostico_inmediato == 'si':
            c.setFillColor(black)
            c.setFont('Helvetica-Bold', 13)
            c.drawString(margen + 131, y, 'X')
            c.setFillColor(naranja)
            c.setFont('Helvetica-Bold', 9)
        # Checkbox NO
        c.rect(margen + 175, y - 2, 12, 12, stroke=1, fill=0)
        c.drawString(margen + 162, y + 1, 'NO')
        if ingreso.diagnostico_inmediato == 'no':
            c.setFillColor(black)
            c.setFont('Helvetica-Bold', 13)
            c.drawString(margen + 176, y, 'X')
            c.setFillColor(naranja)
            c.setFont('Helvetica-Bold', 9)

        c.setFont('Helvetica-Bold', 8)
        c.drawString(margen + 200, y, 'Valor del Diagnóstico:')
        c.setStrokeColor(Color(0.6, 0.6, 0.6))
        c.line(margen + 290, y - 1, margen + 340, y - 1)
        c.setFillColor(black)
        c.setFont('Helvetica', 8)
        c.drawString(margen + 294, y + 1, f'$ {ingreso.valor_diagnostico:.2f}')
        c.setFillColor(naranja)
        c.setFont('Helvetica-Bold', 8)
        c.drawString(margen + 350, y, 'Valor a domicilio:')
        c.line(margen + 420, y - 1, margen + 510, y - 1)
        c.setFillColor(black)
        c.setFont('Helvetica', 8)
        c.drawString(margen + 424, y + 1, f'$ {ingreso.valor_domicilio_aplicable:.2f}')

        y -= 22

        # Valor acordado / Abono / Diferencia
        c.setFillColor(naranja)
        c.setFont('Helvetica-Bold', 9)
        c.drawString(margen, y, 'Valor acordado:')
        c.setStrokeColor(Color(0.6, 0.6, 0.6))
        c.line(margen + 95, y - 1, margen + 200, y - 1)
        c.setFillColor(black)
        c.setFont('Helvetica', 9)
        if ingreso.adicional_suma_al_valor_acordado:
            val_acord_str = f'$ {ingreso.valor_servicio_a_cobrar:.2f} (+${ingreso.salida.valor_acordado_adicional:.2f})'
        else:
            val_acord_str = f'$ {ingreso.valor_acordado:.2f}' if ingreso.valor_acordado is not None else '—'
        c.drawString(margen + 99, y + 1, val_acord_str)

        c.setFillColor(naranja)
        c.setFont('Helvetica-Bold', 9)
        c.drawString(margen + 215, y, 'Total abonado:')
        c.setStrokeColor(Color(0.6, 0.6, 0.6))
        c.line(margen + 310, y - 1, margen + 395, y - 1)
        c.setFillColor(black)
        c.setFont('Helvetica', 9)
        c.drawString(margen + 314, y + 1, f'$ {ingreso.total_abonado:.2f}')

        c.setFillColor(naranja)
        c.setFont('Helvetica-Bold', 9)
        c.drawString(margen + 400, y, 'Diferencia:')
        c.setStrokeColor(Color(0.6, 0.6, 0.6))
        c.line(margen + 448, y - 1, margen + 510, y - 1)
        val_dif_str = f'$ {ingreso.diferencia:.2f}' if ingreso.valor_acordado is not None or ingreso.valor_domicilio_aplicable else '—'
        c.drawString(margen + 452, y + 1, val_dif_str)

        y -= 22

        # ── Nota importante ──
        y -= 6
        c.setStrokeColor(naranja)
        c.setLineWidth(1)
        nota_alto = 96
        c.rect(margen, y - nota_alto, 510, nota_alto, stroke=1, fill=0)

        c.setFillColor(naranja)
        c.setFont('Helvetica-Bold', 10)
        c.drawString(margen + 6, y - 12, 'NOTA IMPORTANTE')

        c.setFillColor(black)
        c.setFont('Helvetica', 7.1)
        nota_lines = [
            'El tiempo de revisión GRATUITA es de 24 a 96 horas, tiempo en el cual el cliente recibirá un mensaje con el',
            'informe técnico y la respectiva cotización. Si el presupuesto es menor a $40,00 se procederá a reparar el equipo.',
            '',
            'Si el técnico encargado le otorga el diagnóstico del equipo y usted decide NO REPARARLO porque el valor de la',
            'reparación no se ajusta a su presupuesto, deberá pagar el valor de $5,00 que es el costo de la revisión profunda',
            'del equipo. Pero si en el diagnóstico gratuito se determina que el equipo NO TIENE SOLUCIÓN, la revisión no',
            'tendrá ningún costo y deberá acercarse a las instalaciones a retirarlo.',
            '',
            'ADICIONAL: pasados 5 DÍAS a partir de que el técnico le indique que puede retirar el equipo, deberá cancelar',
            '$1,00 diario por concepto de bodegaje.',
        ]
        cy = y - 23
        for line in nota_lines:
            c.drawString(margen + 6, cy, line)
            cy -= 8

        y -= 130

        # ── Firmas ──
        c.setStrokeColor(Color(0.4, 0.4, 0.4))
        if ingreso.firma_cliente and ingreso.firma_cliente_imagen:
            _draw_signature_image(c, ingreso.firma_cliente_imagen, margen + 8, y + 1, 124, 28)
        _draw_static_image(c, 'firma_tecnico_recibe.png', margen + 181, y + 1, 138, 26)
        c.line(margen, y, margen + 140, y)
        c.line(margen + 180, y, margen + 320, y)
        c.line(margen + 360, y, margen + 510, y)

        c.setFillColor(naranja)
        c.setFont('Helvetica-Bold', 7.5)
        c.drawString(margen + 30, y - 10, 'FIRMA DEL CLIENTE')
        c.drawString(margen + 190, y - 10, 'FIRMA DEL TÉCNICO QUE RECIBE')
        c.drawString(margen + 370, y - 10, 'FIRMA DEL TÉCNICO QUE REPARA')

    c.showPage()
    c.save()

    pdf = buf.getvalue()
    buf.close()

    return pdf


@tecnico_requerido
def ingreso_pdf(request, pk):
    """Descarga el PDF oficial de la Solicitud de Ingreso."""
    ingreso = get_object_or_404(
        IngresoEquipo.objects.select_related('cliente', 'tecnico_encargado'),
        pk=pk,
    )
    pdf = generar_ingreso_pdf_bytes(ingreso)

    response = HttpResponse(pdf, content_type='application/pdf')
    nombre_descarga = 'registro_venta' if ingreso.sede == 'ventas' else 'ingreso_equipo'
    response['Content-Disposition'] = (
        f'attachment; filename="{nombre_descarga}_{ingreso.codigo_equipo}.pdf"'
    )
    return response


def _draw_anexo_economico_salida(c, width, height, salida, pagos, tema=None):
    """Dibuja el historial completo y la regla de bodegaje en páginas seguras."""
    from reportlab.lib.colors import Color, black
    from reportlab.lib.utils import simpleSplit

    from .alertas import COSTO_BODEGAJE_DIA, UMBRAL_DIAS_BODEGAJE

    ingreso = salida.ingreso
    tema = tema or PDF_TEMA_NARANJA
    principal = Color(*tema['principal'])
    gris = Color(0.42, 0.45, 0.52)
    borde = Color(*tema['borde_anexo'])
    margen = 48
    ancho = width - (margen * 2)

    def encabezado(pagina):
        y_inicio = _draw_header_econotec(
            c,
            width,
            height,
            'ANEXO ECONÓMICO Y BODEGAJE',
            tema=tema,
        )
        c.setFillColor(gris)
        c.setFont('Helvetica', 7.5)
        c.drawRightString(width - margen, height - 154, f'Equipo {ingreso.codigo_equipo} · Página {pagina}')
        return y_inicio - 8

    def tabla_encabezado(y):
        c.setFillColor(principal)
        c.setFont('Helvetica-Bold', 7.5)
        columnas = [('FECHA', 0), ('CONCEPTO', 62), ('VALOR', 190), ('MÉTODO', 260), ('DETALLE', 355)]
        for texto, offset in columnas:
            c.drawString(margen + offset, y, texto)
        c.setStrokeColor(borde)
        c.line(margen, y - 5, margen + ancho, y - 5)
        return y - 16

    pagina = 1
    y = encabezado(pagina)

    c.setFillColor(principal)
    c.setFont('Helvetica-Bold', 11)
    c.drawString(margen, y, 'RESUMEN ACTUALIZADO')
    y -= 18

    saldo = max(ingreso.diferencia, Decimal('0.00'))
    resumen = [
        (
            'Servicio + bodegaje cobrado'
            if ingreso.bodegaje_cobrado_en_abonos > 0
            else 'Valor total del servicio',
            ingreso.valor_total_con_bodegaje,
        ),
        ('Total de pagos registrados', ingreso.total_abonado),
        ('Saldo pendiente', saldo),
    ]
    caja_w = ancho / 3
    for indice, (etiqueta, monto) in enumerate(resumen):
        x = margen + (indice * caja_w)
        c.setStrokeColor(borde)
        c.setFillColorRGB(*tema['fondo'])
        c.rect(x, y - 42, caja_w, 42, stroke=1, fill=1)
        c.setFillColor(gris)
        c.setFont('Helvetica-Bold', 7)
        c.drawString(x + 8, y - 13, etiqueta.upper())
        c.setFillColor(black)
        c.setFont('Helvetica-Bold', 12)
        c.drawString(x + 8, y - 31, _money_text(monto))
    y -= 58

    calculo = salida.calcular_bodegaje()
    if salida.bodegaje_dias_congelado is not None:
        if salida.bodegaje_aplicado_al_pago:
            estado_bodegaje = 'Cobrado y cerrado'
        elif (salida.bodegaje_monto_congelado or Decimal('0.00')) > Decimal('0.00'):
            estado_bodegaje = 'Perdonado y cerrado'
        else:
            estado_bodegaje = 'Cerrado sin cargos'
    elif salida.en_equipo_prueba:
        estado_bodegaje = 'En prueba: todavía no corre el bodegaje'
    elif ingreso.bodegaje_pendiente > Decimal('0.00'):
        estado_bodegaje = 'Pendiente de decisión'
    else:
        estado_bodegaje = 'Dentro del período de gracia'

    regla = (
        f'Regla: {UMBRAL_DIAS_BODEGAJE} días de gracia desde {salida.inicio_gracia_texto}. '
        f'Al cumplirse el plazo se cobra {_money_text(COSTO_BODEGAJE_DIA)} por cada día '
        'de bodegaje hasta el retiro del equipo.'
    )
    situacion = f'Situación actual: {estado_bodegaje}.'
    if calculo['aplica'] and calculo['monto'] > 0:
        if salida.bodegaje_dias_congelado is not None:
            concepto_bodegaje = (
                'Monto cobrado'
                if salida.bodegaje_aplicado_al_pago
                else 'Monto perdonado'
            )
        else:
            concepto_bodegaje = 'Acumulado actual'
        situacion += (
            f" {calculo['dias']} día(s). {concepto_bodegaje}: "
            f"{_money_text(calculo['monto'])}."
        )

    regla_lineas = simpleSplit(regla, 'Helvetica', 8, ancho - 20)
    situacion_lineas = simpleSplit(situacion, 'Helvetica-Bold', 8, ancho - 20)
    caja_h = 24 + ((len(regla_lineas) + len(situacion_lineas)) * 10)
    c.setStrokeColor(Color(*tema['aviso_borde']))
    c.setFillColorRGB(*tema['aviso_fondo'])
    c.roundRect(margen, y - caja_h, ancho, caja_h, 5, stroke=1, fill=1)
    c.setFillColor(Color(*tema['aviso_texto']))
    c.setFont('Helvetica-Bold', 9)
    c.drawString(margen + 10, y - 14, 'REGLA DE BODEGAJE')
    cy = y - 27
    c.setFont('Helvetica', 8)
    for linea in regla_lineas:
        c.drawString(margen + 10, cy, linea)
        cy -= 10
    c.setFont('Helvetica-Bold', 8)
    for linea in situacion_lineas:
        c.drawString(margen + 10, cy, linea)
        cy -= 10
    y -= caja_h + 22

    c.setFillColor(principal)
    c.setFont('Helvetica-Bold', 11)
    c.drawString(margen, y, 'HISTORIAL COMPLETO DE PAGOS')
    y -= 16
    y = tabla_encabezado(y)

    if not pagos:
        c.setFillColor(black)
        c.setFont('Helvetica', 8.5)
        c.drawString(margen, y, 'No existen pagos ni abonos registrados.')
        return

    font = 'Helvetica'
    tamano = 6.8
    leading = 8
    anchos = [55, 118, 62, 85, 143]
    for pago in pagos:
        c.setFont(font, tamano)
        celdas = [
            [pago['fecha'].strftime('%d/%m/%Y')],
            simpleSplit(str(pago['concepto']), font, tamano, anchos[1]) or ['—'],
            [_money_text(pago['monto'])],
            simpleSplit(str(pago['metodo']), font, tamano, anchos[3]) or ['—'],
            simpleSplit(str(pago['detalle'] or '—'), font, tamano, anchos[4]) or ['—'],
        ]
        celdas = [lineas[:4] for lineas in celdas]
        alto = (max(len(lineas) for lineas in celdas) * leading) + 8
        if y - alto < 52:
            c.showPage()
            pagina += 1
            y = encabezado(pagina)
            c.setFillColor(principal)
            c.setFont('Helvetica-Bold', 11)
            c.drawString(margen, y, 'CONTINUACIÓN DEL HISTORIAL DE PAGOS')
            y -= 16
            y = tabla_encabezado(y)

        offsets = [0, 62, 190, 260, 355]
        c.setFillColor(black)
        c.setFont(font, tamano)
        for columna, lineas in enumerate(celdas):
            for indice, linea in enumerate(lineas):
                c.drawString(margen + offsets[columna], y - (indice * leading), linea)
        y -= alto
        c.setStrokeColor(Color(0.9, 0.9, 0.9))
        c.line(margen, y + 3, margen + ancho, y + 3)


def _mensaje_estado_domicilio(salida):
    fecha = salida.fecha_salida.strftime('%d/%m/%Y')
    clave = salida.estado_domicilio_key
    if clave == 'reparado':
        return f'Servicio a domicilio finalizado el {fecha}: el equipo quedó reparado y en manos del cliente.'
    if clave == 'no_reparable':
        return f'Servicio a domicilio del {fecha}: no se pudo reparar el equipo. Solo se cobra el valor a domicilio.'
    return f'Servicio a domicilio del {fecha}: el cliente decidió no reparar. Solo se cobra el valor a domicilio.'


def generar_salida_domicilio_pdf_bytes(salida):
    """Acta del equipo finalizado a domicilio.

    El equipo se quedó con el cliente: no hay retiro ni bodegaje. Muestra el
    resultado a domicilio, el total, lo que el cliente pagó y el saldo.
    """
    from reportlab.lib.colors import Color, black
    from reportlab.lib.utils import simpleSplit

    ingreso = salida.ingreso
    cliente = ingreso.cliente
    clave = salida.estado_domicilio_key
    titulo = 'SERVICIO A DOMICILIO'
    naranja = Color(*ECO_NARANJA)
    verde = Color(0.02, 0.45, 0.33)
    gris = Color(0.38, 0.38, 0.38)
    margen = 50
    ancho = 500
    limite_inferior = 60

    pagos = [
        {**pago, 'concepto': 'Pago del servicio a domicilio'}
        if pago['concepto'] == 'Pago al finalizar'
        else pago
        for pago in _pagos_detallados_salida(salida)
    ]
    servicio = ingreso.valor_servicio_a_cobrar
    domicilio = ingreso.valor_domicilio_aplicable
    total = ingreso.valor_efectivo_a_cobrar
    pagado = ingreso.total_abonado
    saldo = max(ingreso.diferencia, Decimal('0.00'))

    buf = BytesIO()
    c, width, height = _setup_pdf(buf, f'Servicio a domicilio {ingreso.codigo_equipo}')

    def nueva_pagina():
        c.showPage()
        y_nuevo = _draw_header_econotec(c, width, height, titulo)
        c.setFillColor(gris)
        c.setFont('Helvetica', 7.5)
        c.drawRightString(margen + ancho, y_nuevo + 2, f'Equipo {ingreso.codigo_equipo} · continuación')
        return y_nuevo - 14

    def con_espacio(y, alto):
        return nueva_pagina() if y - alto < limite_inferior else y

    body_y = _draw_header_econotec(c, width, height, titulo)
    _draw_box_field(c, 40, height - 95, 90, 32, 'EQUIPO', ingreso.codigo_equipo)
    _draw_box_field(c, width - 130, height - 95, 90, 32, 'FECHA',
                   salida.fecha_salida.strftime('%d/%m/%Y'))

    # ── Franja a domicilio ──
    y = body_y - 4
    c.setStrokeColor(verde)
    c.setLineWidth(1)
    c.setFillColorRGB(0.92, 0.98, 0.95)
    c.roundRect(margen, y - 26, ancho, 26, 5, stroke=1, fill=1)
    c.setFillColor(verde)
    c.setFont('Helvetica-Bold', 10.5)
    c.drawCentredString(
        margen + ancho / 2,
        y - 17,
        'EQUIPO FINALIZADO A DOMICILIO · EL EQUIPO QUEDÓ CON EL CLIENTE',
    )
    y -= 46

    y = _draw_cliente_card(c, margen, y + 10, ancho, cliente)
    filas = [
        ('Equipo:', f'{ingreso.tipo_equipo_display} — {ingreso.marca} {ingreso.modelo_serie_detalle}', 60),
        ('Técnico:', salida.tecnico_reparo_nombre or '— Sin técnico registrado —', 60),
    ]
    for etiqueta, valor, label_w in filas:
        _draw_label_value(c, margen, y, etiqueta, valor, label_w=label_w, line_w=ancho - label_w)
        y -= 21
    y -= 8

    # ── Resultado a domicilio ──
    c.setFillColor(naranja)
    c.setFont('Helvetica-Bold', 11)
    c.drawString(margen, y, 'RESULTADO DEL SERVICIO A DOMICILIO')
    y -= 18
    for key, _estado, etiqueta in SalidaEquipo.ESTADOS_DOMICILIO:
        texto_estado = etiqueta.split(' ', 1)[1]
        marcado = key == clave
        c.setStrokeColor(naranja)
        c.setLineWidth(0.8)
        c.rect(margen, y - 2, 12, 12, stroke=1, fill=0)
        if marcado:
            c.setFillColor(black)
            c.setFont('Helvetica-Bold', 13)
            c.drawString(margen + 1.5, y, 'X')
        c.setFillColor(black if marcado else naranja)
        c.setFont('Helvetica-Bold' if marcado else 'Helvetica', 9)
        c.drawString(margen + 18, y + 1, texto_estado)
        y -= 16
    y -= 8

    mensaje_lineas = simpleSplit(_mensaje_estado_domicilio(salida), 'Helvetica-Bold', 8.5, ancho - 20)[:2]
    alto_mensaje = 12 + len(mensaje_lineas) * 11
    c.setStrokeColor(verde)
    c.setFillColorRGB(0.92, 0.98, 0.95)
    c.roundRect(margen, y - alto_mensaje, ancho, alto_mensaje, 4, stroke=1, fill=1)
    c.setFillColor(black)
    c.setFont('Helvetica-Bold', 8.5)
    for indice, linea in enumerate(mensaje_lineas):
        c.drawCentredString(margen + ancho / 2, y - 14 - (indice * 11), linea)
    y -= alto_mensaje + 16

    # ── Problema, reporte y observaciones ──
    y = _draw_paragraph(c, margen, y, 'PROBLEMA REPORTADO ORIGINALMENTE',
                       ingreso.problema_reportado, max_w=ancho, lines=2)
    y -= 6
    y = con_espacio(y, 70)
    y = _draw_reporte_tecnico_card(c, margen, y + 6, ancho, ingreso)
    if salida.observaciones:
        y = con_espacio(y, 46)
        y = _draw_paragraph(c, margen, y, 'OBSERVACIONES',
                           salida.observaciones, max_w=ancho, lines=2)
        y -= 6

    # ── Factura ──
    if salida.factura_realizada == 'si':
        def _clip(valor, max_len):
            texto = str(valor or '—')
            return texto if len(texto) <= max_len else f'{texto[:max_len - 1]}…'

        y = con_espacio(y, 70)
        c.setStrokeColor(naranja)
        c.setLineWidth(0.8)
        c.rect(margen, y - 52, ancho, 52, stroke=1, fill=0)
        c.setFillColor(naranja)
        c.setFont('Helvetica-Bold', 10)
        c.drawString(margen + 8, y - 14, 'FACTURA REALIZADA')
        c.setFillColor(black)
        c.setFont('Helvetica-Bold', 9)
        c.drawRightString(margen + ancho - 10, y - 14, 'SI')
        c.setFillColor(naranja)
        c.setFont('Helvetica-Bold', 7.5)
        c.drawString(margen + 8, y - 29, 'NOMBRES / RAZÓN SOCIAL')
        c.drawString(margen + 235, y - 29, 'CÉDULA / RUC')
        c.drawString(margen + 350, y - 29, 'CORREO')
        c.setFillColor(black)
        c.setFont('Helvetica', 8)
        c.drawString(margen + 8, y - 43, _clip(salida.factura_nombres, 38))
        c.drawString(margen + 235, y - 43, _clip(salida.factura_cedula, 18))
        c.drawString(margen + 350, y - 43, _clip(salida.factura_correo, 30))
        y -= 66

    # ── Detalle de pago ──
    y = con_espacio(y, 130)
    c.setFillColor(naranja)
    c.setFont('Helvetica-Bold', 11)
    c.drawString(margen, y, 'DETALLE DE PAGO A DOMICILIO')
    y -= 10
    if salida.domicilio_sin_reparar:
        cajas = [
            ('REPARACIÓN', 'NO SE COBRA'),
            ('VALOR A DOMICILIO', _money_text(domicilio)),
            ('TOTAL A PAGAR', _money_text(total)),
        ]
    else:
        cajas = [
            ('VALOR DE LA REPARACIÓN', _money_text(servicio)),
            ('VALOR A DOMICILIO', _money_text(domicilio)),
            ('TOTAL A PAGAR', _money_text(total)),
        ]
    caja_w = ancho / 3
    for indice, (etiqueta, valor) in enumerate(cajas):
        x = margen + indice * caja_w
        c.setStrokeColor(Color(0.88, 0.78, 0.72))
        c.setFillColorRGB(1, 0.97, 0.94)
        c.rect(x, y - 40, caja_w, 40, stroke=1, fill=1)
        c.setFillColor(gris)
        c.setFont('Helvetica-Bold', 7)
        c.drawString(x + 8, y - 13, etiqueta)
        c.setFillColor(black)
        c.setFont('Helvetica-Bold', 12)
        c.drawString(x + 8, y - 30, valor)
    y -= 50

    # Estado del pago: valor pagado (solo si pagó algo) y saldo pendiente.
    pagado_todo = saldo <= 0
    c.setLineWidth(1)
    if pagado_todo:
        c.setStrokeColor(verde)
        c.setFillColorRGB(0.92, 0.98, 0.95)
    else:
        c.setStrokeColor(naranja)
        c.setFillColorRGB(1, 0.97, 0.94)
    c.roundRect(margen, y - 36, ancho, 36, 5, stroke=1, fill=1)
    if pagado > 0:
        c.setFillColor(verde)
        c.setFont('Helvetica-Bold', 11)
        c.drawString(margen + 12, y - 22, f'Valor pagado: {_money_text(pagado)}')
    elif not pagado_todo:
        c.setFillColor(gris)
        c.setFont('Helvetica', 9)
        c.drawString(margen + 12, y - 22, 'El cliente pagará después.')
    if pagado_todo:
        c.setFillColor(verde)
        c.setFont('Helvetica-Bold', 11)
        c.drawRightString(margen + ancho - 12, y - 22, 'Ningún saldo pendiente — todo pagado')
    else:
        c.setFillColor(Color(0.78, 0.16, 0.16))
        c.setFont('Helvetica-Bold', 12)
        c.drawRightString(margen + ancho - 12, y - 22, f'Saldo pendiente: {_money_text(saldo)}')
    y -= 52

    # ── Pagos registrados ──
    if pagos:
        font_name = 'Helvetica'
        font_size = 6.8
        leading = 8
        offsets = [0, 58, 178, 248, 350]
        anchos_col = [55, 115, 65, 98, 150]

        def encabezado_pagos(y_actual):
            c.setFillColor(black)
            c.setFont('Helvetica-Bold', 8.5)
            c.drawString(margen, y_actual, 'Pagos registrados')
            y_actual -= 12
            c.setFillColor(naranja)
            c.setFont('Helvetica-Bold', 7.5)
            for texto_col, offset in zip(('Fecha', 'Concepto', 'Valor', 'Método', 'Detalle'), offsets):
                c.drawString(margen + offset, y_actual, texto_col)
            y_actual -= 6
            c.setStrokeColor(Color(0.88, 0.72, 0.6))
            c.line(margen, y_actual, margen + ancho, y_actual)
            return y_actual - 8

        y = con_espacio(y, 40)
        y = encabezado_pagos(y)
        for pago in pagos:
            celdas = [
                [pago['fecha'].strftime('%d/%m/%Y')],
                simpleSplit(str(pago['concepto']), font_name, font_size, anchos_col[1])[:2] or ['—'],
                [_money_text(pago['monto'])],
                simpleSplit(str(pago['metodo'] or '—'), font_name, font_size, anchos_col[3])[:2] or ['—'],
                simpleSplit(str(pago['detalle'] or '—'), font_name, font_size, anchos_col[4])[:3] or ['—'],
            ]
            alto = max(len(lineas) for lineas in celdas) * leading + 5
            if y - alto < limite_inferior:
                y = encabezado_pagos(nueva_pagina())
            c.setFillColor(black)
            c.setFont(font_name, font_size)
            for columna, lineas in enumerate(celdas):
                for indice, linea in enumerate(lineas):
                    c.drawString(margen + offsets[columna], y - (indice * leading), linea)
            y -= alto

    # ── Firma ──
    y = con_espacio(y - 40, 30)
    c.setStrokeColor(Color(0.4, 0.4, 0.4))
    firma_x = margen + 140
    _draw_static_image(c, 'firma_tecnico_recibe.png', firma_x + 52, y + 4, 112, 28)
    c.line(firma_x, y, firma_x + 220, y)
    c.setFillColor(naranja)
    c.setFont('Helvetica-Bold', 8)
    c.drawCentredString(firma_x + 110, y - 10, 'FIRMA DEL TÉCNICO')

    c.showPage()
    c.save()
    pdf = buf.getvalue()
    buf.close()
    return pdf


def generar_salida_pdf_bytes(salida):
    """Genera el acta oficial de equipo finalizado y devuelve sus bytes."""
    if salida.estado_domicilio_key:
        return generar_salida_domicilio_pdf_bytes(salida)
    ingreso = salida.ingreso
    cliente = ingreso.cliente
    # La responsabilidad de la salida nunca se hereda del técnico asignado
    # al ingreso. Los registros históricos incompletos se muestran sin técnico.
    tecnico_nombre = salida.tecnico_reparo_nombre or '— Sin técnico registrado —'
    pagos_detallados = _pagos_detallados_salida(salida)
    mensaje_estado = _mensaje_estado_salida(salida)
    buf = BytesIO()
    c, width, height = _setup_pdf(buf, f'Equipo Finalizado {ingreso.codigo_equipo}')
    # El acta va en verde para distinguirla de la hoja de ingreso (principal).
    tema = PDF_TEMA_VERDE

    body_y = _draw_header_econotec(c, width, height, 'ACTA DE EQUIPO FINALIZADO', tema=tema)

    # Cajas equipo y fecha
    _draw_box_field(c, 40, height - 95, 90, 32, 'EQUIPO', ingreso.codigo_equipo, tema=tema)
    _draw_box_field(c, width - 130, height - 95, 90, 32, 'FECHA FINAL',
                   salida.fecha_salida.strftime('%d/%m/%Y'), tema=tema)

    margen = 50
    y = body_y - 4
    line_w = 380
    limite_inferior = 60

    def con_espacio(y_actual, alto):
        """Pasa a una página nueva si el bloque no entra en la actual."""
        if y_actual - alto >= limite_inferior:
            return y_actual
        c.showPage()
        y_nuevo = _draw_header_econotec(c, width, height, 'ACTA DE EQUIPO FINALIZADO', tema=tema)
        c.setFillColorRGB(0.38, 0.38, 0.38)
        c.setFont('Helvetica', 7.5)
        c.drawRightString(margen + 500, y_nuevo + 2, f'Equipo {ingreso.codigo_equipo} · continuación')
        return y_nuevo - 14

    y = _draw_cliente_card(c, margen, y, 500, cliente, tema=tema)
    _draw_label_value(c, margen, y, 'Equipo:',
                     f'{ingreso.tipo_equipo_display} — {ingreso.marca} {ingreso.modelo_serie_detalle}',
                     label_w=60, line_w=line_w + 60, tema=tema)
    y -= 22
    _draw_label_value(c, margen, y, 'Técnico que reparó:', tecnico_nombre,
                     label_w=130, line_w=line_w - 10, tema=tema)
    y -= 30

    from reportlab.lib.colors import Color, black
    from reportlab.lib.utils import simpleSplit
    principal = Color(*tema['principal'])

    # ── Estado de la reparación (destacado) ──
    c.setFillColor(principal)
    c.setFont('Helvetica-Bold', 11)
    c.drawString(margen, y, 'RESULTADO FINAL DEL EQUIPO')
    y -= 18

    # Mostrar las 5 opciones con marcado
    estados = (
        [('cortesia', 'EQUIPO DE CORTESÍA FINALIZADO')]
        if salida.estado_reparacion == 'cortesia'
        else [
            ('pendiente_retiro', 'Reparado — pendiente de retiro'),
            ('retirado', 'Salió de la oficina'),
            # En Revisión se muestra la subcategoría elegida, p. ej.
            # «Revisión — No se pudo reparar por falta de repuesto».
            (
                'revision',
                f'Revisión — {salida.subestado_revision_texto}'
                if salida.estado_reparacion == 'revision' and salida.subestado_revision
                else 'Revisión',
            ),
            ('reparado_parcial', 'Reparado parcialmente'),
            ('no_reparable', 'No se pudo reparar'),
            ('cliente_no_acepta', 'Cliente no quiso reparar'),
            ('garantia', 'Garantía finalizada'),
            ('garantia_fallos_adicionales', 'Garantía finalizada + fallos adicionales'),
        ]
    )
    estado_finalizado = _estado_finalizado_salida(salida)
    for key, label in estados:
        c.setStrokeColor(principal)
        c.setLineWidth(0.8)
        c.rect(margen, y - 2, 12, 12, stroke=1, fill=0)
        if key == estado_finalizado:
            c.setFillColor(black)
            c.setFont('Helvetica-Bold', 13)
            c.drawString(margen + 1.5, y, 'X')
        c.setFillColor(principal if key != estado_finalizado else black)
        c.setFont('Helvetica-Bold' if key == estado_finalizado else 'Helvetica', 9)
        c.drawString(margen + 18, y + 1, label)
        y -= 16

    y -= 10

    # ── Problema reportado (del ingreso) ──
    y = _draw_paragraph(c, margen, y, 'PROBLEMA REPORTADO ORIGINALMENTE',
                       ingreso.problema_reportado, max_w=500, lines=2, tema=tema)
    y -= 4

    # Cuando el equipo ya salió de la oficina, el aviso con la fecha de salida
    # se resalta en naranja (mismo criterio que _mensaje_estado_salida).
    if salida.cliente_ya_retiro or salida.estado_reparacion == 'retirado':
        c.setStrokeColor(Color(*ECO_NARANJA))
        c.setFillColorRGB(0xFF / 255, 0xED / 255, 0xD5 / 255)
    else:
        c.setStrokeColor(principal)
        c.setFillColorRGB(*tema['fondo'])
    c.roundRect(margen, y - 24, 500, 24, 4, stroke=1, fill=1)
    c.setFillColor(black)
    c.setFont('Helvetica-Bold', 8.5)
    c.drawCentredString(margen + 250, y - 15, mensaje_estado[:128])
    y -= 36

    # ── Reporte del técnico (del ingreso) ──
    y = con_espacio(y, 70)
    y = _draw_reporte_tecnico_card(c, margen, y, 500, ingreso, tema=tema)

    # ── Observaciones del cierre ──
    if salida.observaciones:
        y = con_espacio(y, 46)
        y = _draw_paragraph(c, margen, y, 'OBSERVACIONES DEL CIERRE',
                           salida.observaciones, max_w=500, lines=2, tema=tema)
        y -= 8

    if salida.estado_reparacion == 'cortesia':
        y = con_espacio(y - 48, 30)
        c.setStrokeColor(Color(0.4, 0.4, 0.4))
        firma_x = margen + 145
        _draw_static_image(c, 'firma_tecnico_recibe.png', firma_x + 52, y + 4, 112, 28)
        c.line(firma_x, y, firma_x + 220, y)
        c.setFillColor(principal)
        c.setFont('Helvetica-Bold', 8)
        c.drawCentredString(firma_x + 110, y - 10, 'FIRMA DEL TÉCNICO')

        c.showPage()
        c.save()
        pdf = buf.getvalue()
        buf.close()
        return pdf

    # ── Factura ──
    def _clip_factura(valor, max_len=42):
        texto = str(valor or '—')
        return texto if len(texto) <= max_len else f'{texto[:max_len - 1]}…'

    if salida.factura_realizada == 'si':
        y = con_espacio(y, 78)
        c.setStrokeColor(principal)
        c.setLineWidth(0.8)
        c.rect(margen, y - 62, 500, 62, stroke=1, fill=0)
        c.setFillColor(principal)
        c.setFont('Helvetica-Bold', 10)
        c.drawString(margen + 8, y - 14, 'FACTURA REALIZADA')
        c.setFillColor(black)
        c.setFont('Helvetica-Bold', 9)
        c.drawRightString(margen + 490, y - 14, 'SI')
        c.setFillColor(principal)
        c.setFont('Helvetica-Bold', 7.5)
        c.drawString(margen + 8, y - 32, 'NOMBRES / RAZÓN SOCIAL')
        c.drawString(margen + 235, y - 32, 'CÉDULA / RUC')
        c.drawString(margen + 350, y - 32, 'CORREO')
        c.setFillColor(black)
        c.setFont('Helvetica', 8)
        c.drawString(margen + 8, y - 47, _clip_factura(salida.factura_nombres, 38))
        c.drawString(margen + 235, y - 47, _clip_factura(salida.factura_cedula, 18))
        c.drawString(margen + 350, y - 47, _clip_factura(salida.factura_correo, 30))
        y -= 78

    # ── Cierre económico ──
    y = con_espacio(y, 70 + (70 if salida.tiene_valor_acordado_adicional else 0))
    c.setFillColor(principal)
    c.setFont('Helvetica-Bold', 11)
    c.drawString(margen, y, 'CIERRE ECONÓMICO')
    y -= 18

    if salida.tiene_valor_acordado_adicional:
        es_cierre_sin_reparacion = salida.estado_reparacion in (
            'cliente_no_acepta',
            'no_reparable',
        )
        box_h = 62
        c.setStrokeColor(principal)
        c.setFillColorRGB(*tema['fondo'])
        c.roundRect(margen, y - box_h, 500, box_h, 4, stroke=1, fill=1)
        c.setFillColor(principal)
        c.setFont('Helvetica-Bold', 8.5)
        titulo_adicional = (
            'DETALLE DEL COBRO ADICIONAL'
            if es_cierre_sin_reparacion
            else 'DETALLE DEL VALOR ACORDADO ADICIONAL'
        )
        c.drawString(margen + 10, y - 13, titulo_adicional)

        if es_cierre_sin_reparacion:
            columnas = [
                ('RESULTADO BASE', 'SIN COBRO', margen + 10),
                ('COBRO ADICIONAL', salida.valor_acordado_adicional, margen + 175),
                ('TOTAL A COBRAR', ingreso.valor_efectivo_a_cobrar, margen + 340),
            ]
        else:
            columnas = [
                ('VALOR ORIGINAL', ingreso.valor_acordado or Decimal('0.00'), margen + 10),
                ('VALOR ADICIONAL', salida.valor_acordado_adicional, margen + 175),
                ('TOTAL ACTUALIZADO', ingreso.valor_efectivo_a_cobrar, margen + 340),
            ]
        for etiqueta, monto, x in columnas:
            c.setFillColor(Color(0.38, 0.38, 0.38))
            c.setFont('Helvetica-Bold', 6.8)
            c.drawString(x, y - 27, etiqueta)
            c.setFillColor(black)
            c.setFont('Helvetica-Bold', 9.2)
            valor_mostrado = monto if isinstance(monto, str) else _money_text(monto)
            c.drawString(x, y - 39, valor_mostrado)

        motivo = f'Motivo acordado: {salida.motivo_valor_acordado_adicional}'
        motivo_lineas = simpleSplit(motivo, 'Helvetica', 7.2, 475)[:2] or ['—']
        c.setFillColor(black)
        c.setFont('Helvetica', 7.2)
        for idx, linea in enumerate(motivo_lineas):
            c.drawString(margen + 10, y - 51 - (idx * 8), linea)
        y -= box_h + 8

    c.setStrokeColor(principal)
    c.setLineWidth(0.8)
    c.roundRect(margen, y - 34, 500, 34, 4, stroke=1, fill=0)
    c.setFillColor(principal)
    c.setFont('Helvetica-Bold', 11)
    c.drawString(margen + 10, y - 21, 'Su valor pendiente es:')
    c.setFillColor(black)
    c.setFont('Helvetica-Bold', 13)
    c.drawRightString(
        margen + 490,
        y - 21,
        _money_text(max(ingreso.diferencia, Decimal('0.00'))),
    )
    y -= 48

    if pagos_detallados:
        y = con_espacio(y, 40)
        c.setFillColor(black)
        c.setFont('Helvetica-Bold', 8.5)
        c.drawString(margen, y, 'Pagos / abonos registrados')
        y -= 12
        headers = [('Fecha', 0), ('Concepto', 58), ('Valor', 178), ('Método', 248), ('Detalle', 350)]
        c.setFillColor(principal)
        c.setFont('Helvetica-Bold', 7.5)
        for label, offset in headers:
            c.drawString(margen + offset, y, label)
        y -= 6
        c.setStrokeColor(Color(*tema['borde_tabla']))
        c.line(margen, y, margen + 500, y)
        y -= 8
        c.setFillColor(black)
        font_name = 'Helvetica'
        font_size = 6.8
        leading = 8
        c.setFont(font_name, font_size)

        def _cell_lines(texto, ancho, max_lines=3):
            lineas = simpleSplit(str(texto or '—'), font_name, font_size, ancho)
            if not lineas:
                return ['—']
            if len(lineas) > max_lines:
                lineas = lineas[:max_lines]
                lineas[-1] = f'{lineas[-1].rstrip()[:-1]}…' if len(lineas[-1].rstrip()) > 1 else '…'
            return lineas

        max_pagos_pdf = 4 if salida.tiene_valor_acordado_adicional else 6
        for pago in pagos_detallados[:max_pagos_pdf]:
            fecha_lineas = [pago['fecha'].strftime('%d/%m/%Y')]
            concepto_lineas = _cell_lines(pago['concepto'], 110, max_lines=2)
            monto_lineas = [_money_text(pago['monto'])]
            metodo_lineas = _cell_lines(pago['metodo'], 92, max_lines=2)
            detalle_lineas = _cell_lines(pago['detalle'], 145, max_lines=3)
            filas = max(
                len(fecha_lineas),
                len(concepto_lineas),
                len(monto_lineas),
                len(metodo_lineas),
                len(detalle_lineas),
            )
            if y - (filas * leading) < limite_inferior:
                y = con_espacio(y, filas * leading + limite_inferior)
                c.setFillColor(black)
                c.setFont(font_name, font_size)

            for idx, texto in enumerate(fecha_lineas):
                c.drawString(margen, y - (idx * leading), texto)
            for idx, texto in enumerate(concepto_lineas):
                c.drawString(margen + 58, y - (idx * leading), texto)
            for idx, texto in enumerate(monto_lineas):
                c.drawString(margen + 178, y - (idx * leading), texto)
            for idx, texto in enumerate(metodo_lineas):
                c.drawString(margen + 248, y - (idx * leading), texto)
            for idx, texto in enumerate(detalle_lineas):
                c.drawString(margen + 350, y - (idx * leading), texto)

            y -= (filas * leading) + 5
        if len(pagos_detallados) > max_pagos_pdf:
            c.setFont('Helvetica-Oblique', 6.8)
            c.drawString(
                margen,
                y,
                'Consulta el historial completo de pagos en el anexo económico de este documento.',
            )
            y -= 10
    else:
        c.setFillColor(black)
        c.setFont('Helvetica', 8)
        c.drawString(margen, y, 'Este equipo no registra pagos ni abonos previos.')
        y -= 12

    y = con_espacio(y - 48, 30)
    # ── Firmas ──
    c.setStrokeColor(Color(0.4, 0.4, 0.4))
    firma_x = margen + 145
    _draw_static_image(c, 'firma_tecnico_recibe.png', firma_x + 52, y + 4, 112, 28)
    c.line(firma_x, y, firma_x + 220, y)
    c.setFillColor(principal)
    c.setFont('Helvetica-Bold', 8)
    c.drawCentredString(firma_x + 110, y - 10, 'FIRMA DEL TÉCNICO')

    c.showPage()
    _draw_anexo_economico_salida(c, width, height, salida, pagos_detallados, tema=tema)
    c.showPage()
    c.save()

    pdf = buf.getvalue()
    buf.close()

    return pdf


@tecnico_requerido
def salida_pdf(request, pk):
    """Descarga el PDF oficial del acta de equipo finalizado."""
    salida = get_object_or_404(
        SalidaEquipo.objects.select_related(
            'ingreso',
            'ingreso__cliente',
            'tecnico_reparo',
        ).prefetch_related('ingreso__abonos'),
        pk=pk,
    )
    pdf = generar_salida_pdf_bytes(salida)
    response = HttpResponse(pdf, content_type='application/pdf')
    if salida.estado_reparacion == 'cortesia':
        nombre = f'equipo_finalizado_cortesia_{salida.ingreso.codigo_equipo}.pdf'
    elif salida.estado_domicilio_key:
        nombre = f'equipo_finalizado_a_domicilio_{salida.ingreso.codigo_equipo}.pdf'
    else:
        nombre = f'equipo_finalizado_{salida.ingreso.codigo_equipo}.pdf'
    response['Content-Disposition'] = f'attachment; filename="{nombre}"'
    return response


@tecnico_requerido
def salida_factura_pdf(request, pk):
    """Genera el PDF comercial de factura, separado del Acta de Salida."""
    from reportlab.lib.colors import Color
    from reportlab.lib.utils import simpleSplit

    salida = _salida_facturada_or_404(pk)
    ctx = _factura_salida_contexto(salida, request.user)
    ingreso = ctx['ingreso']
    cliente = ctx['cliente']
    buf = BytesIO()
    c, width, height = _setup_pdf(buf, f'Factura {ctx["numero_factura"]} {ingreso.codigo_equipo}')

    brand = Color(*ECO_NARANJA)
    tinta = Color(0.14, 0.10, 0.10)
    muted = Color(0.42, 0.45, 0.52)
    rojo_logo = Color(0.76, 0.22, 0.07)
    line_color = Color(0.20, 0.20, 0.20)

    margin_x = 42
    right_x = width - margin_x

    def draw_text(x, y, text, font='Helvetica', size=9, color=tinta):
        c.setFillColor(color)
        c.setFont(font, size)
        c.drawString(x, y, str(text or ''))

    def draw_right(x, y, text, font='Helvetica', size=9, color=tinta):
        c.setFillColor(color)
        c.setFont(font, size)
        c.drawRightString(x, y, str(text or ''))

    def draw_wrapped(x, y, text, max_w, font='Helvetica', size=8.5, leading=10, max_lines=3):
        lines = simpleSplit(str(text or '-'), font, size, max_w)[:max_lines] or ['-']
        c.setFillColor(tinta)
        c.setFont(font, size)
        for idx, line in enumerate(lines):
            c.drawString(x, y - (idx * leading), line)
        return len(lines)

    def draw_info_row(x, y, label, value, label_w=125, value_w=250):
        draw_text(x, y, label, 'Helvetica-Bold', 9)
        lines = simpleSplit(str(value or 'N/A'), 'Helvetica', 9, value_w)[:2] or ['N/A']
        c.setFont('Helvetica', 9)
        c.setFillColor(tinta)
        for idx, line in enumerate(lines):
            c.drawString(x + label_w, y - (idx * 11), line)
        return y - max(17, len(lines) * 11)

    # Encabezado
    _draw_static_image(c, 'logo.jpg', margin_x + 28, height - 86, 54, 54)
    draw_right(right_x, height - 48, 'ECONOTEC - REPARACIÓN DE TECNOLOGÍA', 'Helvetica-Bold', 10.5, rojo_logo)
    draw_right(right_x, height - 66, f'Usuario: {ctx["usuario_impresion_nombre"]}', 'Helvetica', 9)
    draw_right(right_x, height - 82, f'Fecha de impresión: {ctx["fecha_impresion"].strftime("%d/%m/%Y %H:%M")}', 'Helvetica', 9)
    c.setStrokeColor(line_color)
    c.setLineWidth(0.8)
    c.line(margin_x, height - 101, right_x, height - 101)

    draw_right(
        (width / 2) + 145,
        height - 154,
        f'Comprobante de Compra/Venta: {ctx["numero_factura"]}',
        'Helvetica-Bold',
        15,
    )

    # Datos del comprobante
    y = height - 218
    y_left = y
    y_left = draw_info_row(margin_x + 4, y_left, 'Fecha de emisión:', salida.fecha_salida.strftime('%d/%m/%Y'))
    y_left = draw_info_row(margin_x + 4, y_left, 'Documento:', ctx['numero_factura'])
    y_left = draw_info_row(
        margin_x + 4,
        y_left,
        'Cliente:',
        f'{ctx["factura_cliente_nombre"]} - RUC/C.I.: {ctx["factura_cliente_cedula"]}',
    )
    y_left = draw_info_row(margin_x + 4, y_left, 'Teléfonos:', cliente.whatsapp or 'N/A')
    y_left = draw_info_row(margin_x + 4, y_left, 'Estado:', ctx['factura_estado_label'])
    y_left = draw_info_row(margin_x + 4, y_left, 'Bodega:', ctx['bodega_factura'])
    y_left = draw_info_row(margin_x + 4, y_left, 'Dirección:', ctx['factura_cliente_sector'] or 'N/A')

    y_right = y
    y_right = draw_info_row(margin_x + 330, y_right, 'Vencimiento:', '0 días', label_w=120, value_w=120)
    y_right = draw_info_row(margin_x + 330, y_right, 'Equipo:', ingreso.codigo_equipo, label_w=120, value_w=120)
    y_right = draw_info_row(margin_x + 330, y_right, 'Registró salida:', ctx['registrado_por_nombre'], label_w=120, value_w=120)
    y_right = draw_info_row(margin_x + 330, y_right, 'Correo:', ctx['factura_cliente_correo'] or 'N/A', label_w=120, value_w=120)

    y = min(y_left, y_right) - 26

    # Tabla de bienes/servicios
    draw_text(margin_x + 4, y, 'Bienes/Servicios', 'Helvetica-BoldOblique', 11)
    c.setLineWidth(1)
    c.line(margin_x + 4, y - 3, margin_x + 105, y - 3)
    y -= 22

    table_x = margin_x + 4
    widths = [58, 54, 132, 112, 64, 72]
    headers = ['Cantidad', 'Código', 'Bien/Servicio', 'Detalle', 'Precio', 'Subtotal']
    row_h = 20
    c.setStrokeColor(line_color)
    c.setLineWidth(0.6)
    c.rect(table_x, y - row_h, sum(widths), row_h, stroke=1, fill=0)
    cur_x = table_x
    for idx, header in enumerate(headers):
        if idx:
            c.line(cur_x, y, cur_x, y - row_h)
        draw_text(cur_x + 6, y - 14, header, 'Helvetica-Bold', 8.2)
        cur_x += widths[idx]
    y -= row_h

    for item in ctx['factura_items']:
        servicio_lines = simpleSplit(str(item['descripcion']), 'Helvetica', 8.4, widths[2] - 12)[:3] or ['-']
        detalle_lines = simpleSplit(str(item.get('detalle') or '-'), 'Helvetica', 8.4, widths[3] - 12)[:3] or ['-']
        item_row_h = max(38, (max(len(servicio_lines), len(detalle_lines)) * 10) + 14)
        if y - item_row_h < 190:
            c.showPage()
            y = height - 70
        c.rect(table_x, y - item_row_h, sum(widths), item_row_h, stroke=1, fill=0)
        cur_x = table_x
        for w in widths[:-1]:
            cur_x += w
            c.line(cur_x, y, cur_x, y - item_row_h)
        draw_text(table_x + 6, y - 16, f'{item["cantidad"]}.00 Unid.', 'Helvetica', 8.4)
        draw_text(table_x + widths[0] + 6, y - 16, item.get('codigo') or '-', 'Helvetica', 8.4)
        draw_wrapped(table_x + widths[0] + widths[1] + 6, y - 16, item['descripcion'], widths[2] - 12, size=8.4)
        draw_wrapped(table_x + widths[0] + widths[1] + widths[2] + 6, y - 16, item.get('detalle') or '-', widths[3] - 12, size=8.4)
        draw_right(table_x + sum(widths[:-1]) - 8, y - 16, _money_text_es(item['precio_unitario']), 'Helvetica', 8.4)
        draw_right(table_x + sum(widths) - 8, y - 16, _money_text_es(item['total']), 'Helvetica', 8.4)
        y -= item_row_h

    y -= 32
    draw_text(margin_x + 4, y, 'Descripción:', 'Helvetica-Bold', 9.2)
    draw_wrapped(margin_x + 88, y, ctx['descripcion_factura'], 255, size=9, max_lines=3)

    totals_x = right_x - 150
    totals_y = y + 2
    total_rows = [
        ('Subtotal 15%:', '$0,00'),
        ('Subtotal 5%:', '$0,00'),
        ('Subtotal 0%:', _money_text_es(ctx['total_facturado'])),
        ('IVA 15%:', '$0,00'),
        ('IVA 5%:', '$0,00'),
        ('Total:', _money_text_es(ctx['total_facturado'])),
        ('Pagado:', _money_text_es(ctx['total_pagado'])),
        ('Saldo a favor:' if ctx['saldo_factura_negativo'] else 'Saldo:', _money_text_es(ctx['saldo_factura_abs'])),
    ]
    for label, value in total_rows:
        draw_right(totals_x + 92, totals_y, label, 'Helvetica-Bold', 9)
        draw_right(totals_x + 150, totals_y, value, 'Helvetica', 9)
        totals_y -= 15

    if salida.tiene_retencion:
        pct = porcentajes_retencion()
        filas_retencion = [
            ('Subtotal a facturar:', _money_text_es(salida.retencion_subtotal)),
            (f'IVA {pct["iva"]}%:', _money_text_es(salida.retencion_iva)),
            ('Total factura:', _money_text_es(salida.valor_con_retencion)),
            (f'Ret. IVA {pct["retencion_iva"]}%:', '-' + _money_text_es(salida.retencion_iva_retenido)),
            (f'Ret. Renta {pct["retencion_renta"]}%:', '-' + _money_text_es(salida.retencion_renta_retenida)),
            ('Valor a recibir:', _money_text_es(salida.retencion_valor_recibido)),
        ]
        # Columna izquierda, debajo de la descripción (a la derecha van los totales).
        ret_x = margin_x + 4
        ret_w = 250
        ret_y = y - 46
        # Que el bloque no pise las firmas: si no cabe, va en una hoja nueva.
        if ret_y - 16 - len(filas_retencion) * 14 < 150:
            c.showPage()
            ret_y = height - 70
        draw_text(ret_x, ret_y, 'RETENCIÓN APLICADA', 'Helvetica-Bold', 9, brand)
        c.setStrokeColor(line_color)
        c.setLineWidth(0.6)
        c.line(ret_x, ret_y - 5, ret_x + ret_w, ret_y - 5)
        ret_y -= 18
        for label, value in filas_retencion:
            draw_text(ret_x, ret_y, label, 'Helvetica-Bold', 9)
            draw_right(ret_x + ret_w, ret_y, value, 'Helvetica', 9)
            ret_y -= 14

    # Firmas del comprobante: técnico con imagen fija, cliente solo con línea.
    sig_y = 95
    sig_w = 190
    tech_x = margin_x + 4
    client_x = right_x - sig_w

    _draw_static_image(c, 'firma_tecnico_recibe.png', tech_x + 48, sig_y + 9, 96, 28)
    c.setStrokeColor(line_color)
    c.setLineWidth(0.8)
    c.line(tech_x, sig_y, tech_x + sig_w, sig_y)
    draw_text(tech_x, sig_y - 18, 'Firma del técnico', 'Helvetica-Bold', 9.2)

    c.line(client_x, sig_y, client_x + sig_w, sig_y)
    draw_text(client_x, sig_y - 18, 'Firma del cliente', 'Helvetica-Bold', 9.2)

    draw_right(width / 2 + 125, 38, 'Documento comercial generado desde el sistema Econotec.', 'Helvetica', 7.5, muted)

    c.showPage()
    c.save()

    pdf = buf.getvalue()
    buf.close()

    response = HttpResponse(pdf, content_type='application/pdf')
    response['Content-Disposition'] = (
        f'attachment; filename="factura_{ingreso.codigo_equipo}.pdf"'
    )
    return response


# ─────────────────────────────────────────────────────────────────
# Donados y Compras: hoja de equipo donado / equipo comprado
# ─────────────────────────────────────────────────────────────────

def _texto_presente(valor):
    """Devuelve el texto limpio o '' si no hay dato (para omitir la fila)."""
    return str(valor or '').strip()


def generar_equipo_administrativo_pdf_bytes(ingreso):
    """Hoja «EQUIPO DONADO» o «EQUIPO COMPRADO» con cliente y equipo.

    La de comprado incluye el detalle del pago y del egreso vinculado. Las
    filas sin dato se omiten; la franja y la constancia dicen siempre si el
    equipo fue donado o comprado, aunque falten datos.
    """
    from reportlab.lib.colors import Color, black
    from reportlab.lib.utils import simpleSplit
    from .alertas import metodo_pago_compra_texto

    es_donado = ingreso.estado == 'donado'
    cliente = ingreso.cliente
    titulo = 'EQUIPO DONADO' if es_donado else 'EQUIPO COMPRADO'
    naranja = Color(*ECO_NARANJA)
    verde = Color(0.02, 0.45, 0.33)
    gris = Color(0.38, 0.38, 0.38)
    margen = 50
    ancho = 500
    limite_inferior = 70
    fecha = ingreso.fecha_ingreso.strftime('%d/%m/%Y')

    buf = BytesIO()
    c, width, height = _setup_pdf(buf, f'{titulo.capitalize()} {ingreso.codigo_equipo}')

    def nueva_pagina():
        c.showPage()
        y_nuevo = _draw_header_econotec(c, width, height, titulo)
        c.setFillColor(gris)
        c.setFont('Helvetica', 7.5)
        c.drawRightString(margen + ancho, y_nuevo + 2, f'Equipo {ingreso.codigo_equipo} · continuación')
        return y_nuevo - 14

    def con_espacio(y, alto):
        return nueva_pagina() if y - alto < limite_inferior else y

    def titulo_seccion(y, texto):
        y = con_espacio(y, 40)
        c.setFillColor(naranja)
        c.setFont('Helvetica-Bold', 11)
        c.drawString(margen, y, texto)
        return y - 18

    def filas(y, datos):
        for etiqueta, valor in datos:
            valor = _texto_presente(valor)
            if not valor:
                continue
            y = con_espacio(y, 19)
            label_w = max(70, c.stringWidth(etiqueta, 'Helvetica-Bold', 9) + 10)
            _draw_label_value(
                c, margen, y, etiqueta,
                _clip_pdf_text(c, valor, 'Helvetica', 9, ancho - label_w - 8),
                label_w=label_w, line_w=ancho - label_w,
            )
            y -= 19
        return y - 4

    body_y = _draw_header_econotec(c, width, height, titulo)
    _draw_box_field(c, 40, height - 95, 90, 32, 'EQUIPO', ingreso.codigo_equipo)
    _draw_box_field(c, width - 130, height - 95, 90, 32, 'FECHA', fecha)

    # ── Franja del estado ──
    y = body_y - 4
    c.setStrokeColor(verde)
    c.setLineWidth(1)
    c.setFillColorRGB(0.92, 0.98, 0.95)
    c.roundRect(margen, y - 26, ancho, 26, 5, stroke=1, fill=1)
    c.setFillColor(verde)
    c.setFont('Helvetica-Bold', 10.5)
    c.drawCentredString(
        margen + ancho / 2, y - 17,
        'EQUIPO DONADO A ECONOTEC · SIN COSTO' if es_donado
        else 'EQUIPO COMPRADO POR ECONOTEC',
    )
    y -= 46

    # ── Cliente ──
    y = titulo_seccion(y, 'DATOS DEL CLIENTE')
    y = filas(y, [
        ('Cliente:', cliente.nombres),
        ('Cédula / RUC:', cliente.cedula),
        ('WhatsApp:', cliente.whatsapp),
        ('Correo:', cliente.correo),
        ('Sector:', cliente.get_sector_display() if cliente.sector else ''),
    ])

    # ── Equipo ──
    y = titulo_seccion(y, 'DATOS DEL EQUIPO')
    y = filas(y, [
        ('Tipo:', ingreso.tipo_equipo_display),
        ('Marca:', ingreso.marca),
        ('Modelo:', ingreso.modelo_serie),
        ('Serie:', ingreso.serie),
        ('Accesorios:', ingreso.accesorios_entregados),
        ('Sede:', ingreso.get_sede_display()),
    ])

    # ── Pago (solo comprado) ──
    if not es_donado:
        y = titulo_seccion(y, 'DETALLE DEL PAGO')
        y = con_espacio(y, 50)
        caja_w = ancho / 2
        cajas = [
            ('VALOR PAGADO AL CLIENTE',
             _money_text(ingreso.valor_acordado) if ingreso.valor_acordado is not None else 'Sin registrar'),
            ('MÉTODO DE PAGO', ingreso.get_compra_metodo_pago_display() if ingreso.compra_metodo_pago else 'Sin registrar'),
        ]
        for indice, (etiqueta, valor) in enumerate(cajas):
            x = margen + indice * caja_w
            c.setStrokeColor(Color(0.88, 0.78, 0.72))
            c.setFillColorRGB(1, 0.97, 0.94)
            c.rect(x, y - 40, caja_w, 40, stroke=1, fill=1)
            c.setFillColor(gris)
            c.setFont('Helvetica-Bold', 7)
            c.drawString(x + 8, y - 13, etiqueta)
            c.setFillColor(black)
            c.setFont('Helvetica-Bold', 12)
            c.drawString(x + 8, y - 30, _clip_pdf_text(c, valor, 'Helvetica-Bold', 12, caja_w - 16))
        y -= 56

        detalle_metodo = metodo_pago_compra_texto(ingreso, dinero=_money_text)
        datos_pago = []
        if ingreso.compra_metodo_pago == 'mixto':
            for parte in ingreso.compra_pago_mixto_partes:
                datos_pago.append((
                    f"Parte {parte['numero']}:",
                    f"{_money_text(parte['monto'])} · {parte['detalle']}",
                ))
        elif detalle_metodo and detalle_metodo != ingreso.get_compra_metodo_pago_display():
            datos_pago.append(('Detalle:', detalle_metodo))
        datos_pago.append(('Comprobante:', ingreso.compra_comprobante_url))
        y = filas(y, datos_pago)

        egreso = getattr(ingreso, 'egreso_compra', None)
        if egreso is not None:
            y = titulo_seccion(y, 'EGRESO REGISTRADO')
            y = filas(y, [
                ('Fecha:', egreso.fecha.strftime('%d/%m/%Y') if egreso.fecha else ''),
                ('Categoría:', egreso.categoria.nombre if egreso.categoria_id else ''),
                ('Concepto:', egreso.concepto),
                ('Monto:', _money_text(egreso.monto) if egreso.monto is not None else ''),
                ('Método:', egreso.get_metodo_display() if egreso.metodo else ''),
                ('Recibo N.°:', egreso.numero_recibo),
            ])

    # ── Constancia ──
    if es_donado:
        constancia = (
            f'Econotec deja constancia de que el equipo {ingreso.codigo_equipo} fue DONADO por el '
            f'cliente el {fecha}, sin costo para la empresa. Gracias por su donación.'
        )
    else:
        valor = (
            f' por {_money_text(ingreso.valor_acordado)}'
            if ingreso.valor_acordado is not None else ''
        )
        constancia = (
            f'Econotec deja constancia de que COMPRÓ al cliente el equipo '
            f'{ingreso.codigo_equipo}{valor} el {fecha}.'
        )
    lineas = simpleSplit(constancia, 'Helvetica-Bold', 9, ancho - 24)[:3]
    alto = 14 + len(lineas) * 12
    y = con_espacio(y, alto + 10)
    c.setStrokeColor(verde)
    c.setFillColorRGB(0.92, 0.98, 0.95)
    c.roundRect(margen, y - alto, ancho, alto, 4, stroke=1, fill=1)
    c.setFillColor(black)
    c.setFont('Helvetica-Bold', 9)
    for indice, linea in enumerate(lineas):
        c.drawCentredString(margen + ancho / 2, y - 15 - indice * 12, linea)
    y -= alto + 16

    # ── Firmas (pueden bajar hasta el margen; el bloque solo mide 12 pt) ──
    y = y - 36 if y - 36 - 12 >= 40 else nueva_pagina() - 36
    c.setStrokeColor(Color(0.4, 0.4, 0.4))
    c.setLineWidth(0.8)
    for x, etiqueta in ((margen + 10, 'FIRMA DEL CLIENTE'), (margen + ancho - 230, 'ECONOTEC')):
        c.line(x, y, x + 220, y)
        c.setFillColor(naranja)
        c.setFont('Helvetica-Bold', 8)
        c.drawCentredString(x + 110, y - 10, etiqueta)

    c.showPage()
    c.save()
    pdf = buf.getvalue()
    buf.close()
    return pdf


@admin_requerido
def equipo_administrativo_pdf(request, pk):
    """Descarga la hoja de equipo donado o comprado desde Donados y Compras."""
    ingreso = get_object_or_404(
        IngresoEquipo.objects.select_related(
            'cliente', 'egreso_compra', 'egreso_compra__categoria',
        ),
        pk=pk,
        estado__in=('donado', 'equipo_a_comprar'),
    )
    pdf = generar_equipo_administrativo_pdf_bytes(ingreso)
    prefijo = 'equipo_donado' if ingreso.estado == 'donado' else 'equipo_comprado'
    response = HttpResponse(pdf, content_type='application/pdf')
    response['Content-Disposition'] = (
        f'attachment; filename="{prefijo}_{ingreso.codigo_equipo}.pdf"'
    )
    return response


class _ReportePdf:
    """Páginas del reporte del día y del personal: cabezal, datos y tablas."""

    margen = 40
    ancho = 515
    limite_inferior = 60
    font_size = 8.5
    leading = 10.5

    def __init__(self, titulo_documento, titulo_cabezal, pie):
        from reportlab.lib.colors import Color

        self.naranja = Color(*ECO_NARANJA)
        self.gris = Color(0.38, 0.38, 0.38)
        self.fondo = Color(0.97, 0.94, 0.90)
        self.linea = Color(0.88, 0.88, 0.88)
        self.pie = pie
        self.buf = BytesIO()
        self.c, self.width, self.height = _setup_pdf(self.buf, title=titulo_documento)
        self.y = _draw_header_econotec(self.c, self.width, self.height, titulo_cabezal) - 6

    def nueva_pagina(self):
        self.c.showPage()
        self.c.setFillColor(self.gris)
        self.c.setFont('Helvetica', 8)
        self.c.drawString(self.margen, self.height - 40, self.pie)
        self.y = self.height - 58

    def espacio(self, alto):
        if self.y - alto < self.limite_inferior:
            self.nueva_pagina()

    def datos(self, filas, label_w=120):
        for etiqueta, valor in filas:
            self.espacio(16)
            _draw_label_value(self.c, self.margen, self.y, etiqueta, valor, label_w=label_w)
            self.y -= 16

    def nota(self, texto):
        self.espacio(14)
        self.c.setFillColor(self.gris)
        self.c.setFont('Helvetica-Oblique', 7.5)
        self.c.drawString(self.margen, self.y - 2, texto)
        self.y -= 14

    def subtitulo(self, texto):
        self.espacio(40)
        self.y -= 8
        self.c.setFillColor(self.naranja)
        self.c.setFont('Helvetica-Bold', 11)
        self.c.drawString(self.margen, self.y, texto)
        self.y -= 16

    def texto(self, texto, negrita=False):
        from reportlab.lib.colors import black

        self.espacio(14)
        self.c.setFillColor(black)
        self.c.setFont('Helvetica-Bold' if negrita else 'Helvetica', 9)
        self.c.drawString(self.margen, self.y, texto)
        self.y -= 14

    def _encabezado(self, columnas):
        self.c.setFillColor(self.fondo)
        self.c.rect(self.margen, self.y - 5, self.ancho, 16, fill=1, stroke=0)
        self.c.setFillColor(self.naranja)
        self.c.setFont('Helvetica-Bold', 8.5)
        x = self.margen + 4
        for titulo, ancho_col in columnas:
            self.c.drawString(x, self.y, titulo)
            x += ancho_col
        self.y -= 18

    def tabla(self, columnas, filas):
        """columnas: [(título, ancho)]; filas: [[texto por columna]]. Se parte en páginas."""
        from reportlab.lib.colors import black
        from reportlab.lib.utils import simpleSplit

        self.espacio(40)
        self._encabezado(columnas)
        for fila in filas:
            celdas = [
                simpleSplit(str(texto or '—'), 'Helvetica', self.font_size, ancho_col - 6)[:3] or ['—']
                for texto, (_titulo, ancho_col) in zip(fila, columnas)
            ]
            alto = max(len(lineas) for lineas in celdas) * self.leading + 5
            if self.y - alto < self.limite_inferior:
                self.nueva_pagina()
                self._encabezado(columnas)
            self.c.setFillColor(black)
            self.c.setFont('Helvetica', self.font_size)
            x = self.margen + 4
            for lineas, (_titulo, ancho_col) in zip(celdas, columnas):
                for indice, linea in enumerate(lineas):
                    self.c.drawString(x, self.y - indice * self.leading, linea)
                x += ancho_col
            self.c.setStrokeColor(self.linea)
            self.c.line(self.margen, self.y - alto + 8, self.margen + self.ancho, self.y - alto + 8)
            self.y -= alto

    def terminar(self):
        self.c.showPage()
        self.c.save()
        pdf = self.buf.getvalue()
        self.buf.close()
        return pdf


COLUMNAS_REGISTRADOS = (('N°', 22), ('Código', 50), ('Hora', 36), ('Cliente', 115), ('Equipo', 137), ('Estado', 155))
COLUMNAS_FINALIZADOS = (('N°', 22), ('Código', 50), ('Ingresó', 52), ('Cliente', 115), ('Equipo', 121), ('Estado', 155))
COLUMNAS_COBROS = (('N°', 22), ('Hora', 36), ('Código', 50), ('Cliente', 110), ('Concepto', 88), ('Método', 137),
                   ('Monto', 72))


def _secciones_reporte_dia(pdf, datos):
    """Las tres tablas de una persona: registrados, finalizados y cobros."""
    from .econobot.equipos import descripcion_equipo
    from .econobot.reporte_dia import dinero, estado_texto, hora_registro, texto_metodos

    if datos['registrados']:
        pdf.subtitulo(f'Equipos registrados ({len(datos["registrados"])})')
        pdf.tabla(COLUMNAS_REGISTRADOS, [
            [str(n), i.codigo_equipo, hora_registro(i), i.cliente.nombres, descripcion_equipo(i), estado_texto(i)]
            for n, i in enumerate(datos['registrados'], 1)
        ])
    if datos['finalizados']:
        pdf.subtitulo(f'Equipos finalizados como técnico que reparó ({len(datos["finalizados"])})')
        pdf.tabla(COLUMNAS_FINALIZADOS, [
            [str(n), i.codigo_equipo, f'{i.fecha_ingreso:%d/%m/%Y}', i.cliente.nombres, descripcion_equipo(i),
             estado_texto(i)]
            for n, i in enumerate(datos['finalizados'], 1)
        ])
    if datos['cobros']:
        pdf.subtitulo(f'Cobros registrados ({len(datos["cobros"])}) · {dinero(datos["total_cobrado"])}')
        pdf.tabla(COLUMNAS_COBROS, [
            [str(n), c['hora'] or '—', c['codigo'], c['cliente'], c['concepto'], c['metodo'], dinero(c['monto'])]
            for n, c in enumerate(datos['cobros'], 1)
        ])
        pdf.y -= 4
        pdf.texto(f'Por método: {texto_metodos(datos["por_metodo"])}', negrita=True)


def generar_reporte_dia_pdf_bytes(datos):
    """Reporte del día de una persona (datos de `reporte_dia.datos_dia`)."""
    from .econobot.reporte_dia import dinero, fecha_larga, tiene_movimientos

    usuario, fecha = datos['usuario'], datos['fecha']
    pdf = _ReportePdf(f'Reporte del día {fecha:%d/%m/%Y}', 'REPORTE DEL DÍA',
                      f'Reporte del día · {_usuario_nombre(usuario)} · {fecha:%d/%m/%Y}')
    pdf.datos([
        ('Usuario:', _usuario_nombre(usuario)),
        ('Fecha:', fecha_larga(fecha).capitalize()),
        ('Equipos registrados:', str(len(datos['registrados']))),
        ('Equipos finalizados:', str(len(datos['finalizados']))),
        ('Cobrado:', f'{dinero(datos["total_cobrado"])} en {len(datos["cobros"])} cobro(s)'),
    ])
    pdf.nota(f'Estados al {timezone.localtime():%d/%m/%Y %H:%M}. Los cobros siguen las reglas de Seguimiento de pago.')
    if not tiene_movimientos(datos):
        pdf.texto('No registraste equipos, ni finalizaste, ni cobraste en esta fecha.')
    else:
        _secciones_reporte_dia(pdf, datos)
    return pdf.terminar()


def generar_reporte_personal_pdf_bytes(datos):
    """Reporte del personal (datos de `reporte_dia.datos_personal`): resumen y detalle por persona."""
    from .econobot.reporte_dia import dinero, fecha_larga, nombre_completo, texto_metodos

    fecha = datos['fecha']
    pdf = _ReportePdf(f'Reporte del personal {fecha:%d/%m/%Y}', 'REPORTE DEL PERSONAL',
                      f'Reporte del personal · {fecha:%d/%m/%Y}')
    pdf.datos([
        ('Fecha:', fecha_larga(fecha).capitalize()),
        ('Personas con movimientos:', str(len(datos['personas']))),
        ('Equipos registrados:', str(datos['registrados'])),
        ('Equipos finalizados:', str(datos['finalizados'])),
        ('Cobrado:', f'{dinero(datos["total_cobrado"])} en {datos["cobros"]} cobro(s)'),
    ], label_w=140)
    if datos['por_metodo']:
        pdf.texto(f'Por método: {texto_metodos(datos["por_metodo"])}', negrita=True)
    pdf.nota(f'Estados al {timezone.localtime():%d/%m/%Y %H:%M}. Los cobros siguen las reglas de Seguimiento de pago.')
    if not datos['personas']:
        pdf.texto('Nadie registró, finalizó ni cobró equipos en esta fecha.')
        return pdf.terminar()

    pdf.subtitulo('Resumen por persona')
    pdf.tabla((('Persona', 175), ('Registró', 70), ('Finalizó', 70), ('Cobros', 60), ('Cobrado', 140)), [
        [nombre_completo(p['usuario']), str(len(p['registrados'])), str(len(p['finalizados'])), str(len(p['cobros'])),
         dinero(p['total_cobrado'])]
        for p in datos['personas']
    ])
    for persona in datos['personas']:
        pdf.espacio(80)
        pdf.y -= 10
        pdf.c.setFillColor(pdf.naranja)
        pdf.c.setFont('Helvetica-Bold', 13)
        pdf.c.drawString(pdf.margen, pdf.y, nombre_completo(persona['usuario']))
        pdf.y -= 6
        _secciones_reporte_dia(pdf, persona)
    return pdf.terminar()
