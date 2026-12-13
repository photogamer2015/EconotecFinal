"""Buscador global del inicio.

Con la cédula, el nombre, el teléfono o el código del equipo (G1024, U1025 o
solo 1024) devuelve los clientes con sus equipos y, en cada equipo, las
acciones según el rol:

- Técnico (y administrador): pago, gestionar pagos, cambiar estado, editar y
  finalizar el equipo.
- Asesora (y administrador): solo la salida de la oficina, con la misma lógica
  que la ficha del equipo (saldo pendiente, bodegaje, asesora de la salida). Si
  los técnicos aún no finalizan el equipo, se le avisa.

Las acciones usan las mismas rutas y validaciones que ya existen; este módulo
solo busca y arma el listado.
"""
import re
from difflib import SequenceMatcher

from django.contrib.auth.decorators import login_required
from django.http import HttpResponseForbidden
from django.shortcuts import render
from django.urls import reverse
from django.utils.http import urlencode

from .busqueda import normalizar_texto_busqueda
from .models import SEDES_EQUIPOS, Cliente, IngresoEquipo, SEDE_PREFIJOS
from .permisos import (
    es_admin,
    es_tecnico,
    puede_confirmar_salida_fisica,
    puede_gestionar_equipos,
    puede_gestionar_pagos,
)

from .views import CEDULA_CONSUMIDOR_FINAL

MAX_CLIENTES = 15
MAX_EQUIPOS_VISIBLES = 5
MIN_CARACTERES = 2
SIMILITUD_MINIMA = 0.78

_PATRON_CODIGO = re.compile(r'^([A-Za-z])?-?\s*(\d{1,6})$')
_LETRA_A_SEDE = {letra: sede for sede, letra in SEDE_PREFIJOS.items() if sede in SEDES_EQUIPOS}


def _solo_digitos(valor):
    return re.sub(r'\D', '', str(valor or ''))


def _telefono_local(valor):
    """0962706308, 593962706308 y +593 96 270 6308 quedan igual: 962706308."""
    digitos = _solo_digitos(valor)
    if digitos.startswith('593'):
        digitos = digitos[3:]
    return digitos.lstrip('0')


def _codigo_equipo(termino):
    """(sede o None, número) si el término parece un código de equipo."""
    coincide = _PATRON_CODIGO.match(termino.strip())
    if not coincide:
        return None
    letra, numero = coincide.groups()
    if letra:
        sede = _LETRA_A_SEDE.get(letra.upper())
        if not sede:
            return None
        return sede, int(numero)
    # Solo números: hasta 6 cifras puede ser un número de equipo.
    return None, int(numero)


def _nombre_parecido(nombre_normalizado, palabras_busqueda):
    """Cada palabra buscada se parece a alguna palabra del nombre (errores de tipeo)."""
    palabras_nombre = nombre_normalizado.split()
    if not palabras_nombre:
        return False
    for palabra in palabras_busqueda:
        mejor = max(SequenceMatcher(None, palabra, p).ratio() for p in palabras_nombre)
        if mejor < SIMILITUD_MINIMA:
            return False
    return True


def buscar_clientes(termino):
    """Lista de dicts {cliente, motivo, parecido, codigos} ordenada por relevancia."""
    termino = (termino or '').strip()
    if len(termino) < MIN_CARACTERES:
        return []

    encontrados = {}  # pk -> dict

    def agregar(cliente, motivo, parecido=False, codigo=None):
        item = encontrados.get(cliente.pk)
        if item is None:
            item = {'cliente': cliente, 'motivo': motivo, 'parecido': parecido, 'codigos': set()}
            encontrados[cliente.pk] = item
        elif item['parecido'] and not parecido:
            item['parecido'] = False
            item['motivo'] = motivo
        if codigo:
            item['codigos'].add(codigo)

    # 1. Código de equipo (G1024 / U1025 / 1024).
    codigo = _codigo_equipo(termino)
    if codigo:
        sede, numero = codigo
        equipos = IngresoEquipo.objects.select_related('cliente').filter(
            sede__in=SEDES_EQUIPOS, numero_equipo=numero,
        )
        if sede:
            equipos = equipos.filter(sede=sede)
        for equipo in equipos:
            if equipo.cliente and equipo.cliente.cedula != CEDULA_CONSUMIDOR_FINAL:
                agregar(equipo.cliente, f'Equipo {equipo.codigo_equipo}', codigo=equipo.pk)

    # 2. Cédula, teléfono y nombre.
    termino_norm = normalizar_texto_busqueda(termino)
    digitos = _solo_digitos(termino)
    es_numerico = bool(digitos) and len(digitos) == len(re.sub(r'[\s+\-()]', '', termino))
    telefono = _telefono_local(termino) if es_numerico and len(digitos) >= 6 else ''
    palabras = [p for p in termino_norm.split() if len(p) >= 3]

    clientes = Cliente.objects.exclude(cedula=CEDULA_CONSUMIDOR_FINAL).only(
        'pk', 'cedula', 'nombres', 'whatsapp', 'correo',
    )
    parecidos = []
    for cliente in clientes:
        if cliente.pk in encontrados:
            continue
        if es_numerico and len(digitos) >= 4 and digitos in _solo_digitos(cliente.cedula):
            agregar(cliente, 'Cédula')
            continue
        # Pasaportes y cédulas con letras.
        if len(termino_norm) >= 4 and ' ' not in termino_norm and termino_norm in normalizar_texto_busqueda(cliente.cedula):
            agregar(cliente, 'Cédula')
            continue
        if telefono and telefono in _telefono_local(cliente.whatsapp):
            agregar(cliente, 'Teléfono')
            continue
        if es_numerico:
            continue
        nombre_norm = normalizar_texto_busqueda(cliente.nombres)
        if termino_norm in nombre_norm or (palabras and all(p in nombre_norm for p in palabras)):
            agregar(cliente, 'Nombre')
        elif palabras and _nombre_parecido(nombre_norm, palabras):
            parecidos.append(cliente)

    for cliente in parecidos:
        agregar(cliente, 'Nombre parecido', parecido=True)

    resultados = sorted(
        encontrados.values(),
        key=lambda r: (r['parecido'], normalizar_texto_busqueda(r['cliente'].nombres)),
    )
    # Los que se encontraron por código de equipo van primero.
    resultados.sort(key=lambda r: 0 if r['codigos'] else 1)
    return resultados[:MAX_CLIENTES]


def _cargar_equipos(resultados):
    """Equipos de cada cliente (más recientes primero; el buscado arriba)."""
    pks = [r['cliente'].pk for r in resultados]
    if not pks:
        return
    equipos = (
        IngresoEquipo.objects
        .filter(cliente_id__in=pks, sede__in=SEDES_EQUIPOS)
        .select_related('cliente', 'tecnico_encargado', 'salida', 'salida__tecnico_reparo')
        .prefetch_related('abonos')
        .order_by('-fecha_ingreso', '-pk')
    )
    por_cliente = {}
    for equipo in equipos:
        por_cliente.setdefault(equipo.cliente_id, []).append(equipo)
    for r in resultados:
        lista = por_cliente.get(r['cliente'].pk, [])
        # Primero el buscado, luego los que siguen en la oficina (donde hay
        # algo por hacer) y al final los ya entregados, más recientes primero.
        lista.sort(key=lambda e: (0 if e.pk in r['codigos'] else 1, 1 if e.retirado_por_cliente else 0))
        visibles = [e for e in lista if e.pk in r['codigos'] or not e.retirado_por_cliente]
        for equipo in lista:
            if len(visibles) >= MAX_EQUIPOS_VISIBLES:
                break
            if equipo not in visibles:
                visibles.append(equipo)
        r['equipos'] = visibles
        r['total_equipos'] = len(lista)
        r['equipos_ocultos'] = len(lista) - len(visibles)
        palabras = (r['cliente'].nombres or '?').split()
        r['iniciales'] = ''.join(p[0] for p in palabras[:2]).upper()


@login_required
def busqueda_global(request):
    """Fragmento HTML con los resultados del buscador del inicio."""
    if not puede_gestionar_equipos(request.user):
        return HttpResponseForbidden('No tienes permiso para buscar clientes.')

    termino = (request.GET.get('q') or '').strip()[:80]
    resultados = buscar_clientes(termino)
    _cargar_equipos(resultados)

    admin = es_admin(request.user)
    return render(request, 'includes/busqueda_global_resultados.html', {
        'q': termino,
        'muy_corto': 0 < len(termino) < MIN_CARACTERES,
        'resultados': resultados,
        'total_exactos': sum(1 for r in resultados if not r['parecido']),
        'hay_parecidos': any(r['parecido'] for r in resultados),
        # Técnico (y admin): todo el proceso del equipo.
        'acciones_tecnico': admin or es_tecnico(request.user),
        'acciones_pago': puede_gestionar_pagos(request.user) and (admin or es_tecnico(request.user)),
        # Asesora (y admin): solo la salida de la oficina.
        'acciones_salida': puede_confirmar_salida_fisica(request.user),
        # Tras confirmar la salida se vuelve al inicio con la misma búsqueda.
        'url_retorno': f"{reverse('econotec:bienvenida')}?{urlencode({'q': termino})}",
    })
