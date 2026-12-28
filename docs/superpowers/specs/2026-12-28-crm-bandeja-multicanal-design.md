# CRM multicanal — Etapa 1: Bandeja de entrada con Messenger e Instagram

Fecha: 28/12/2026 · Estado: **pendiente de aprobación** · Nada de esto está programado todavía.

## Para qué

Econotec atiende hoy por Whapify. El CRM propio va a reemplazarlo **por etapas**, sin cortar los mensajes de la
publicidad ni dañar lo que ya funciona. Al final, todo llega a una sola bandeja y se sabe qué anuncio trajo a cada cliente.

| Etapa | Qué entrega |
|---|---|
| **1 (este documento)** | Bandeja única. Messenger e Instagram conectados. |
| 2 | Publicidad: anuncio de origen en cada cliente y resultados por anuncio. |
| 3 | WhatsApp oficial: prueba con otro número y luego paso del número actual. |
| 4 | TikTok, cuando TikTok apruebe el acceso (se pide desde ya). |
| 5 | Difusiones con plantillas, analíticas por asesora, notas y archivos. Se apaga Whapify. |

Cada etapa tiene su propio diseño, se prueba y se publica por separado.

## Metas de la etapa 1

- Ver y responder WhatsApp, Messenger e Instagram desde la misma pantalla.
- Que un canal sin conectar o caído no afecte a los demás.
- Que WhatsApp por QR, EconoBot, los flujos, los pipelines y los permisos sigan igual.

## Fuera de esta etapa

- Mover el número de WhatsApp o cambiar algo en Whapify.
- Pantallas de publicidad, TikTok, difusiones, ver fotos o audios dentro del chat, y comentarios de publicaciones.
- Unir automáticamente a una persona que escribe por dos canales. Quedan como dos clientes.
- Ecommerce, Complementos y llamadas: descartados del proyecto.

## Lo que sería un fracaso

- Que un cliente reciba **dos respuestas**, una de Whapify y otra de EconoBot.
- Que se pierda o mezcle un chat o cliente existente.
- Que una asesora vea chats que hoy no puede ver.

## Formas de hacerlo

1. **Conexión directa con Meta, reemplazando a Whapify por etapas (elegida por el usuario el 28/12/2026).** Sin
   intermediario ni mensualidad. A cambio, hay que hacer los trámites de Meta y convivir un tiempo con dos bandejas.
2. **Seguir con los dos sistemas.** No se mueve el número, pero se sigue pagando Whapify y se depende de lo que comparta.

## Qué se ve

«Chats de WhatsApp» pasa a llamarse **«Bandeja de entrada»**. La dirección de la página no cambia.

```
 Todo            12 | [Todos][Humano][Bot]  Buscar… | Ana Pérez   ◉ Instagram      | Ana Pérez
 Mi bandeja       5 | Canal: [Todos      v]         | Asignada a [Melanie   v]     | @anaperez
 Sin asignar      0 | Asesora: [Todas    v]         |                              | Origen: Instagram
 Sin responder    3 | ----------------------------- |  Hola, ¿reparan iPhone?      | Etapa: [Nuevo v]
 Seguimiento      2 | (AP)◉ Ana Pérez        10:42  |        ¡Hola Ana! Sí…        | Etiquetas (1)
 No leído         1 |  Hola, ¿reparan iPhone?       |                              |
                    | (KB)✆ Kevin Bravo      09:15  | [Mensaje…]          [Enviar] |
```

- El ícono del canal aparece en la lista, el encabezado y el panel del cliente.
- El filtro de canal se combina con los filtros actuales y se conserva al cambiar de chat.
- El filtro «Asesora» solo lo ven administradores y supervisoras.
- El botón Enviar usa el color y nombre del canal. En Messenger e Instagram nunca abre `wa.me`.
- El aviso de conexión de arriba corresponde al canal del chat abierto.
- **Integraciones** suma dos tarjetas, Messenger e Instagram: «Conectado» o «Pendiente», con lo que falta.

## Reglas

**Clientes nuevos.** Quien escribe por primera vez crea cliente y oportunidad, y se asigna por rotación, igual que en
WhatsApp. Si vuelve a escribir, cae en el mismo cliente aunque su chat se haya eliminado. Si Meta no entrega el
nombre, aparece como «Cliente de Messenger» o «Cliente de Instagram» y se puede editar.

**Bot.** Hay un interruptor por canal, **apagado al inicio**, porque Whapify puede estar respondiendo los mismos
mensajes. Con el canal apagado:
- los chats nuevos nacen en «Humano», la asesora recibe los avisos y nadie puede activar el bot en ese chat;
- al encenderlo, los chats nuevos usan los flujos y EconoBot actuales; los anteriores siguen en «Humano» hasta que
  alguien los active.

Se enciende solo después de quitar esa página o cuenta de Whapify. La pantalla lo advierte antes de guardar.

**Respuestas hechas fuera del CRM** (Whapify, Business Suite o la app). Si Meta las informa, aparecen como «Enviado
desde otra aplicación» y pausan el bot en ese chat. Las que salieron del propio CRM no se duplican.

**Plazo de respuesta.** Meta permite responder hasta 24 horas después del último mensaje del cliente; el primer mensaje
que llega desde un anuncio puede tener hasta 7 días. Vencido el plazo, el cuadro se bloquea y explica el motivo.

**Fotos, audios y otros archivos.** Se registran como «[imagen recibida]», igual que hoy en WhatsApp.

**Errores.** Si un envío falla, el mensaje queda en el chat marcado como no enviado y con el motivo, como hoy.

**Origen del anuncio.** Si el mensaje trae datos del anuncio, se guardan desde esta etapa aunque se muestren en la 2.
Si no se guardan al llegar, ese dato se pierde.

## Cómo se construye

- **Canales:** `Canal` suma `messenger` e `instagram`; `Actividad.Tipo` suma los mismos dos. `Canal.REDES` queda para
  los registros a mano y los antiguos; los dos nuevos no se ofrecen en «Registrar cliente», porque sin un mensaje del
  cliente no hay a dónde responder.
- **Identidad:** tabla nueva `IdentidadCanal` (`contacto`, `canal`, `externo_id`, `usuario`), única por
  `canal + externo_id`. Va unida al contacto y no al chat, porque eliminar un chat no debe perder a la persona.
- **Anuncio:** tabla nueva `OrigenAnuncio` (`conversacion` y `oportunidad` opcionales, `contacto`, `canal`, `anuncio_id`,
  `titulo`, `ref`, `datos` JSON, `fecha`).
- **Interruptores:** `Configuracion.bot_messenger` y `bot_instagram`, ambos `False`. El general `bot_activo` sigue mandando.
- **Migraciones:** solo agregan tablas y columnas. No se modifica ni borra ninguna fila.
- **Entrada:** módulo `crm/meta_api.py` y una sola dirección, `/crm/api/meta/webhook/`, para Messenger e Instagram. La de
  WhatsApp no se toca. `registrar_entrante` acepta la identidad externa como dato opcional; sin ella funciona igual que hoy.
- **Salida:** una función única, `services.enviar_por_canal(conv, texto)`, elige el canal. La usan la respuesta de la
  asesora, el bot y `_enviar_ahora` de los flujos, que hoy envía siempre por WhatsApp y fallaría en otro canal.
- **Flujos:** «Cambio de etapa» y «Cliente sin responder» siguen solo en WhatsApp en esta etapa.
- **Claves en `.env`:** `META_APP_SECRET`, `META_VERIFY_TOKEN`, `META_PAGE_ID`, `META_PAGE_TOKEN`, `META_IG_ID` y
  `META_GRAPH_VERSION`. Sin ellas el canal está apagado. Nunca se muestran en pantalla ni se guardan en el repositorio.

**Seguridad y entregas repetidas**
- La firma `X-Hub-Signature-256` es obligatoria: sin `META_APP_SECRET` no se acepta ningún mensaje.
- Solo se aceptan eventos de la página y cuenta configuradas.
- Meta pide respuesta en 5 segundos y repite entregas. Se guarda el mensaje, se contesta 200 y lo lento (pedir el nombre
  y enviar la respuesta del bot) va después, fuera de esa petición. El identificador del mensaje evita duplicados.
- Un evento con error se registra y no impide procesar los demás del mismo envío.

## Lo que depende de Meta

La documentación de Meta **no es consistente**: una página dice que no hace falta revisión para la propia página de
Facebook, y otra dice que sin acceso avanzado solo llegan mensajes de personas con un rol en la app. El plan supone
que **sí habrá revisión de la app y verificación del negocio** para ambos canales. Mientras tanto se prueba con cuentas
que tengan un rol en la app.

Por confirmar durante la conexión:
- cómo se obtiene el usuario de Instagram y qué permiso exige;
- si Whapify y el CRM reciben los mensajes a la vez, o hay que elegir una app principal en la página;
- la versión vigente de la API (los ejemplos actuales usan v27.0);
- la dirección de la política de privacidad que Meta suele pedir para publicar la app: Econotec no tiene esa página en
  este sistema, así que hay que usar la de su sitio web o crear una.

**Pasos que hace Econotec, con guía:** crear la app en Meta, unir la página y la cuenta profesional de Instagram, verificar el
negocio, enviar la revisión, y poner las claves en el servidor.

## Cómo se comprueba

Pruebas automáticas, además de las 42 actuales del CRM, que deben seguir pasando:
- mensaje nuevo, repetido, con archivo, con anuncio y con firma falsa, en ambos canales;
- la misma persona vuelve al mismo cliente, incluso con el chat eliminado;
- respuesta enviada por el canal correcto y nunca por WhatsApp;
- bot apagado por canal no responde; encendido, responde una sola vez;
- respuesta hecha en otra aplicación se registra una vez y pausa el bot;
- plazo de 24 horas y de 7 días;
- una asesora no ve chats ajenos con ningún filtro;
- sin claves, toda la bandeja y WhatsApp funcionan igual.

Después: revisión en pantalla de computadora y celular, y una prueba real con una cuenta autorizada en la app.

**Terminada cuando** un mensaje real de cada canal llega a la bandeja y su respuesta llega al cliente. Si Meta aún no
aprueba, el código puede publicarse con los canales en «Pendiente», pero la etapa no se da por terminada.

**Si algo sale mal:** se quitan las claves y Messenger e Instagram quedan apagados; WhatsApp no se ve afectado.

## Decisiones tomadas por Claude, para revisar

1. Bot apagado por canal al inicio.
2. Dos clientes separados si la misma persona escribe por dos canales.
3. Guardar el origen del anuncio desde la etapa 1.
4. Bloquear el cuadro de respuesta al vencer el plazo de Meta.
5. Filtro por asesora solo para administradores y supervisoras.

Quedan a criterio de quien construya: nombres internos, estilos exactos dentro del diseño actual y el mecanismo para el
trabajo posterior a la respuesta, siempre que no exija instalar otro servicio en el servidor.
