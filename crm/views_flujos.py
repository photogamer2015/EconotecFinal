"""Flujos automáticos: lista, Centro de IA (orden), editor visual y simulador «Probar flujo»."""
import json

from django.contrib import messages
from django.db.models import Max
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_POST

from . import flujos
from . import notificaciones as notif
from .models import Categoria, Configuracion, Etiqueta, Flujo, Oportunidad, Respuesta, Rol, SEDES_CRM
from .roles import rol_requerido, usuarios_crm

SUP = (Rol.ADMIN, Rol.GERENTE)


def _json(request):
    try:
        return json.loads(request.body or "{}")
    except json.JSONDecodeError:
        return {}


def _nuevo_grafo():
    return {"nodos": {"n1": {"tipo": "disparador", "x": 60, "y": 200, "config": {"evento": "mensaje"}}},
            "conexiones": []}


@rol_requerido(*SUP)
def lista(request):
    return render(request, "crm/flujos.html", {"flujos": Flujo.objects.select_related("actualizado_por")})


@rol_requerido(*SUP)
@require_POST
def nuevo(request):
    orden = (Flujo.objects.aggregate(m=Max("orden"))["m"] or 0) + 1
    f = Flujo.objects.create(nombre="Nuevo flujo", datos=_nuevo_grafo(), orden=orden, actualizado_por=request.user)
    return redirect("crm:flujo_editar", pk=f.pk)


@rol_requerido(*SUP)
@require_POST
def duplicar(request, pk):
    f = get_object_or_404(Flujo, pk=pk)
    orden = (Flujo.objects.aggregate(m=Max("orden"))["m"] or 0) + 1
    copia = Flujo.objects.create(nombre=f"{f.nombre} (copia)"[:120], descripcion=f.descripcion, datos=f.datos,
                                 orden=orden, activo=False, actualizado_por=request.user)
    messages.success(request, f"Se creó «{copia.nombre}» como borrador.")
    return redirect("crm:flujos")


@rol_requerido(*SUP)
@require_POST
def borrar(request, pk):
    f = get_object_or_404(Flujo, pk=pk)
    nombre = f.nombre
    f.delete()
    notif.notificar(request.user, notif.Tipo.CONFIG, f"{notif.nombre(request.user)} eliminó el flujo «{nombre}».",
                    reverse("crm:flujos"))
    messages.success(request, f"Flujo «{nombre}» eliminado.")
    return redirect(request.POST.get("next") or "crm:flujos")


@rol_requerido(*SUP)
@require_POST
def activar(request, pk):
    f = get_object_or_404(Flujo, pk=pk)
    quiere = not f.activo
    errores = flujos.validar(f.datos) if quiere else []
    if errores:
        msg = "No se puede activar: " + " ".join(errores)
        if request.headers.get("x-requested-with") == "fetch":
            return JsonResponse({"ok": False, "error": msg}, status=400)
        messages.error(request, msg)
    else:
        f.activo = quiere
        f.actualizado_por = request.user
        f.save(update_fields=["activo", "actualizado", "actualizado_por"])
        notif.notificar(request.user, notif.Tipo.CONFIG,
                        f"{notif.nombre(request.user)} {'activó' if f.activo else 'apagó'} el flujo «{f.nombre}».",
                        reverse("crm:centro_ia"))
        if request.headers.get("x-requested-with") == "fetch":
            return JsonResponse({"ok": True, "activo": f.activo})
    return redirect(request.POST.get("next") or "crm:flujos")


@rol_requerido(*SUP)
def centro_ia(request):
    """Orden en que se revisan los flujos; al final responde EconoBot."""
    return render(request, "crm/centro_ia.html", {
        "flujos": Flujo.objects.all(),
        "cfg": Configuracion.actual(),
    })


@rol_requerido(*SUP)
@require_POST
def reordenar(request):
    ids = [int(i) for i in (_json(request).get("orden") or []) if str(i).isdigit()]
    for pos, pk in enumerate(ids, start=1):
        Flujo.objects.filter(pk=pk).update(orden=pos)
    return JsonResponse({"ok": True})


@rol_requerido(*SUP)
def editar(request, pk):
    f = get_object_or_404(Flujo, pk=pk)
    catalogo = {
        "tipos": flujos.TIPOS_NODO,
        "eventos": flujos.EVENTOS,
        "campos": flujos.CAMPOS_FICHA,
        "etapas": dict(Oportunidad.Etapa.choices),
        "sedes": dict(SEDES_CRM),
        "categorias": list(Categoria.objects.filter(activa=True).values_list("nombre", flat=True)),
        "etiquetas": list(Etiqueta.objects.values_list("nombre", flat=True)),
        "plantillas": [{"id": r.pk, "titulo": r.titulo} for r in Respuesta.objects.filter(activa=True, palabras_clave="")],
        "asesoras": [{"id": u.pk, "nombre": notif.nombre(u)} for u in usuarios_crm()],
        "dias": flujos.DIAS,
    }
    return render(request, "crm/flujo_editor.html", {
        "flujo": f,
        "datos": f.datos or _nuevo_grafo(),
        "catalogo": catalogo,
    })


@rol_requerido(*SUP)
@require_POST
def guardar(request, pk):
    f = get_object_or_404(Flujo, pk=pk)
    d = _json(request)
    datos = d.get("datos")
    if not isinstance(datos, dict) or not isinstance(datos.get("nodos"), dict):
        return JsonResponse({"ok": False, "error": "Datos del flujo no válidos"}, status=400)
    f.nombre = (d.get("nombre") or f.nombre).strip()[:120] or "Flujo sin nombre"
    f.descripcion = (d.get("descripcion") or "").strip()[:255]
    f.datos = datos
    errores = flujos.validar(datos)
    if f.activo and errores:
        f.activo = False  # un flujo con errores vuelve a borrador para no romper los chats
    f.actualizado_por = request.user
    f.save()
    return JsonResponse({"ok": True, "activo": f.activo, "errores": errores, "disparador": f.disparador_texto})


@rol_requerido(*SUP)
@require_POST
def probar(request, pk):
    """Simulador: corre el flujo del editor (aunque no esté guardado) sin enviar nada real."""
    f = get_object_or_404(Flujo, pk=pk)
    d = _json(request)
    datos = d.get("datos") if isinstance(d.get("datos"), dict) else f.datos
    texto = (d.get("texto") or "").strip()[:1000]
    if not texto:
        return JsonResponse({"ok": False, "error": "Escribe un mensaje"}, status=400)
    r = flujos.simular(datos, texto, d.get("estado") or None, nombre=d.get("nombre") or f.nombre)
    return JsonResponse({"ok": True, **r})
