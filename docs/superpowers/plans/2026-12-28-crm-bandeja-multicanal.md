# Bandeja multicanal (etapa 1) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** WhatsApp, Messenger e Instagram en una sola bandeja del CRM, sin cambiar cómo funciona WhatsApp.

**Architecture:** `crm/meta_api.py` habla con Meta (firma, lectura de eventos, envío, perfil). `crm/meta_entrada.py`
registra cada evento usando `services.registrar_entrante`. `services.enviar_por_canal` es la única salida automática.

**Tech Stack:** Django 5.2, `urllib` (sin librerías nuevas), plantillas y JS actuales del CRM.

**Spec:** `docs/superpowers/specs/2026-12-28-crm-bandeja-multicanal-design.md`

## Global Constraints

- Migraciones solo agregan tablas y columnas. Sin dependencias ni servicios nuevos.
- Sin claves, los canales quedan apagados y todo lo demás funciona igual.
- `bot_messenger` y `bot_instagram` empiezan en `False`; `bot_activo` sigue mandando.
- Firma `X-Hub-Signature-256` obligatoria. Las claves nunca se muestran.
- Las 42 pruebas actuales siguen pasando (solo cambia el nombre del menú en una).
- Sin commits hasta que el usuario lo pida.

## Review Focus

- Texto largo (Messenger 2000 caracteres, Instagram 1000 bytes): se parte, no se rechaza (tarea 2).
- El aviso de Meta de un mensaje propio llega antes de guardar su identificador: no se duplica ni pausa el bot (tarea 2).
- Dos eventos en un envío y uno falla: el otro se registra (tarea 2).
- Se apaga el bot del canal con chats en curso: pasan a «Humano» y la asesora vuelve a recibir avisos (tarea 3).
- Cliente de Instagram sin teléfono: ficha y lista abren sin botón roto de WhatsApp (tarea 4).

---

### Task 1: Datos

**Files:** Modify `crm/models.py`, `crm/admin.py`, `crm/forms.py`; Create `crm/migrations/0008_*.py`; Test `crm/test_multicanal.py`

**Produces:** `Canal.MESSENGER`, `Canal.INSTAGRAM`; `CANALES_META`, `CANALES_BANDEJA` (tuplas);
`IdentidadCanal(contacto, canal, externo_id, usuario)`; `OrigenAnuncio(contacto, conversacion, oportunidad, canal, anuncio_id, titulo, ref, datos, fecha)`;
`Configuracion.bot_para(canal) -> bool`; `Conversacion.plazo_hasta -> datetime | None`, `Conversacion.plazo_vencido -> bool`.

- [ ] Pruebas: `bot_para` por canal; plazo 24 h; plazo 7 días con anuncio; WhatsApp sin plazo; «Registrar cliente» no ofrece los canales nuevos.
- [ ] Verlas fallar, implementar, `makemigrations crm -n multicanal`, verlas pasar.

### Task 2: Entrada y salida de Meta

**Files:** Create `crm/meta_api.py`, `crm/meta_entrada.py`; Modify `crm/services.py`, `crm/views_api.py`, `crm/urls.py`, `core/settings.py`, `.env.example`

**Produces:** `meta_api.activo(canal) -> bool`, `meta_api.estado(canal) -> {"activo", "faltan"}`, `meta_api.firma_valida(cuerpo, firma) -> bool`,
`meta_api.eventos(payload) -> list[dict]`, `meta_api.partes(canal, texto) -> list[str]`, `meta_api.enviar(canal, externo_id, texto) -> (ok, estado, mid)`,
`meta_api.perfil(canal, externo_id) -> {"nombre", "usuario"}`; `meta_entrada.registrar(evento) -> tarea | None`, `meta_entrada.despues(tareas)`;
`services.enviar_por_canal(conv, texto) -> (ok, estado, mid)`; ruta `crm:api_meta_webhook`.

- [ ] Pruebas: verificación GET; firma falsa 403; mensaje nuevo, repetido, archivo, anuncio en ambos canales; otra página se ignora;
      vuelve al mismo cliente con el chat eliminado; eco propio, eco ajeno; evento con error no frena al siguiente; texto largo; respuesta de la asesora sale por Meta.
- [ ] Verlas fallar, implementar, verlas pasar.

### Task 3: Bot y flujos por canal

**Files:** Modify `crm/bot.py`, `crm/flujos.py`, `crm/views_config.py`, `crm/forms.py`, `crm/templates/crm/whatsapp.html`

**Consumes:** `Configuracion.bot_para`, `services.enviar_por_canal`. **Produces:** `flujos.al_recibir(..., estado=...)`.

- [ ] Pruebas: canal apagado no responde y avisa a la asesora; encendido responde una vez por Meta; no se puede activar el bot en un chat con el canal apagado;
      apagar el canal pasa sus chats a «Humano»; una espera de flujo en Messenger se reanuda por Messenger y nunca por WhatsApp.
- [ ] Verlas fallar, implementar, verlas pasar.

### Task 4: Bandeja de entrada

**Files:** Modify `crm/views.py`, `crm/context_processors.py`, `crm/templatetags/crm_tags.py`, `crm/templates/crm/{bandeja,base}.html`, `crm/static/crm/css/app.css`, `crm/tests.py`

- [ ] Pruebas: los tres canales en la lista; filtro `canal` y `asesora` conservado en enlaces; la asesora no ve chats ajenos ni con `?asesora=`;
      plazo vencido bloquea el cuadro; Messenger nunca se registra como `wa.me`; ficha y lista de un cliente sin teléfono abren.
- [ ] Verlas fallar, implementar, verlas pasar.

### Task 5: Integraciones y guía

**Files:** Modify `crm/views_admin.py`; Create `docs/META_MESSENGER_INSTAGRAM.md`

- [ ] Prueba: sin claves «Pendiente» con los nombres que faltan; con claves «Conectado» y sin mostrar su valor.
- [ ] Implementar, escribir la guía, correr `manage.py test crm`, `manage.py test`, `makemigrations --check`.
- [ ] Revisar en pantalla (computadora, celular, claro y oscuro) con una base de datos de prueba, nunca con `db.sqlite3`.
