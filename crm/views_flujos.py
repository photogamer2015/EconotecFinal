"""Flujos automáticos: lista, Centro de IA (orden), editor visual y simulador «Probar flujo»."""
import json

from django.contrib import messages
from django.db.models import Max
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_POST

from . import flujos, ia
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
        "ia_activa": ia.activo(),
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


# ------------------------------------------------------------------ Estadísticas
PERIODOS = [(7, "Últimos 7 días"), (30, "Últimos 30 días"), (90, "Últimos 90 días"), (0, "Todo")]


def _titulo_nodo(nodo):
    cfg = nodo.get("config") or {}
    tipo = nodo.get("tipo")
    base = flujos.TIPOS_NODO.get(tipo, tipo)
    if tipo == "disparador":
        det = flujos.EVENTOS.get(cfg.get("evento", "mensaje"), "")
    elif tipo == "mensaje":
        det = cfg.get("texto") or ""
    elif tipo == "esperar":
        det = cfg.get("pregunta") or flujos.CAMPOS_FICHA.get(cfg.get("campo"), cfg.get("variable") or "")
    elif tipo == "ia":
        det = cfg.get("prompt") or ""
    elif tipo == "accion":
        det = ", ".join(a.get("tipo", "") for a in cfg.get("acciones") or [])
    else:
        det = ""
    det = " ".join(str(det).split())
    return base, (det[:70] + "…") if len(det) > 70 else det


def _nombres_salidas(nodo):
    cfg = nodo.get("config") or {}
    if nodo.get("tipo") == "mensaje" and cfg.get("modo") == "opciones":
        d = {f"op{i}": f"{i + 1}. {o}" for i, o in enumerate(cfg.get("opciones") or [])}
        d["otro"] = "Otra respuesta"
        return d
    if nodo.get("tipo") == "condicion":
        d = {f"r{i}": r.get("nombre") or r.get("tipo", "Rama") for i, r in enumerate(cfg.get("ramas") or [])}
        d["no"] = "Si no"
        return d
    if nodo.get("tipo") == "ia":
        return {"asesora": "Pasar a asesora", "fin": "Terminó", "error": "Sin IA"}
    return {}


def calcular_estadisticas(flujo, dias):
    from datetime import timedelta

    from django.db.models import Count
    from django.db.models.functions import TruncDate
    from django.utils import timezone

    from .models import EjecucionFlujo, PasoFlujo

    ejecs = flujo.ejecuciones.all()
    if dias:
        ejecs = ejecs.filter(inicio__gte=timezone.now() - timedelta(days=dias))
    total = ejecs.count()
    por_estado = dict(ejecs.values_list("estado").annotate(n=Count("id")))
    viejo = timezone.now() - flujos.ESPERA_MAXIMA
    en_curso_viejos = ejecs.filter(estado=EjecucionFlujo.Estado.EN_CURSO, inicio__lt=viejo).count()
    resumen = {
        "total": total,
        "terminado": por_estado.get("terminado", 0),
        "asesora": por_estado.get("asesora", 0),
        "en_curso": por_estado.get("en_curso", 0) - en_curso_viejos,
        "abandonado": por_estado.get("abandonado", 0) + en_curso_viejos,
        "chats": ejecs.exclude(conversacion=None).values("conversacion").distinct().count(),
    }
    resumen["pct_terminado"] = round((resumen["terminado"] + resumen["asesora"]) / total * 100) if total else 0

    pasos = PasoFlujo.objects.filter(ejecucion__in=ejecs)
    visitas = dict(pasos.filter(visita=True).values_list("nodo").annotate(n=Count("ejecucion", distinct=True)))
    salidas = {}
    for nodo, salida, n in pasos.exclude(salida="").values_list("nodo", "salida").annotate(n=Count("id")):
        salidas.setdefault(nodo, {})[salida] = n

    grafo = flujos.Grafo(flujo.datos)
    filas = []
    for nid, nodo in grafo.nodos.items():
        tipo_txt, detalle = _titulo_nodo(nodo)
        nombres = _nombres_salidas(nodo)
        reparto = []
        tot_sal = sum(salidas.get(nid, {}).get(k, 0) for k in nombres) if nombres else 0
        for clave, etiqueta in nombres.items():
            n = salidas.get(nid, {}).get(clave, 0)
            reparto.append({"clave": clave, "nombre": etiqueta, "n": n, "pct": round(n / tot_sal * 100) if tot_sal else 0})
        v = visitas.get(nid, 0)
        filas.append({"id": nid, "tipo": nodo.get("tipo"), "tipo_txt": tipo_txt, "detalle": detalle, "visitas": v,
                      "pct": round(v / total * 100) if total else 0, "reparto": reparto,
                      "y": nodo.get("y", 0), "x": nodo.get("x", 0)})
    filas.sort(key=lambda f: (-f["visitas"], f["x"], f["y"]))

    serie = []
    if dias:
        conteo = dict(ejecs.annotate(d=TruncDate("inicio")).values_list("d").annotate(n=Count("id")))
        hoy = timezone.localdate()
        for i in range(min(dias, 30) - 1, -1, -1):
            d = hoy - timedelta(days=i)
            serie.append({"dia": d, "n": conteo.get(d, 0)})
        maximo = max([s["n"] for s in serie] + [1])
        for s in serie:
            s["alto"] = round(s["n"] / maximo * 100)
    return {"resumen": resumen, "filas": filas, "visitas": visitas, "salidas": salidas, "serie": serie}


@rol_requerido(*SUP)
def estadisticas(request, pk):
    from .models import EjecucionFlujo

    f = get_object_or_404(Flujo, pk=pk)
    try:
        dias = int(request.GET.get("dias", 30))
    except ValueError:
        dias = 30
    dias = dias if dias in dict(PERIODOS) else 30
    est = calcular_estadisticas(f, dias)
    if request.GET.get("formato") == "json":
        return JsonResponse({"ok": True, "total": est["resumen"]["total"], "visitas": est["visitas"],
                             "salidas": est["salidas"]})
    nodo = request.GET.get("nodo", "")
    chats = []
    if nodo and nodo in (f.datos or {}).get("nodos", {}):
        qs = EjecucionFlujo.objects.filter(flujo=f, pasos__nodo=nodo).select_related("conversacion__contacto").distinct()
        if dias:
            from datetime import timedelta

            from django.utils import timezone

            qs = qs.filter(inicio__gte=timezone.now() - timedelta(days=dias))
        chats = list(qs[:60])
        for e in chats:
            e.salida_nodo = e.pasos.filter(nodo=nodo).exclude(salida="").values_list("salida", flat=True).last() or ""
        nombres = _nombres_salidas(f.datos["nodos"][nodo])
        for e in chats:
            e.salida_txt = nombres.get(e.salida_nodo, "")
    fila_nodo = next((x for x in est["filas"] if x["id"] == nodo), None)
    return render(request, "crm/flujo_estadisticas.html", {
        "flujo": f, "est": est, "dias": dias, "periodos": PERIODOS, "nodo": nodo, "fila_nodo": fila_nodo, "chats": chats,
    })
