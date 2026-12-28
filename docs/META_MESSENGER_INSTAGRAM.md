# Conectar Messenger e Instagram al CRM

El sistema ya está preparado: falta crear la app en Meta y poner las claves en el servidor. Mientras no estén, ambos
canales aparecen como pendientes en **CRM → Integraciones** y no afectan a WhatsApp.

Los nombres de los menús de Meta cambian seguido; si algo no coincide, guíate por la idea de cada paso.

## Antes de empezar

- Ser administrador de la página de Facebook de Econotec.
- Instagram en cuenta **profesional**, vinculada a esa página, con los mensajes habilitados para otras aplicaciones.
- Una dirección pública con la política de privacidad de Econotec: Meta suele pedirla para publicar la app.
- **No desconectes Whapify todavía.** El bot del CRM empieza apagado en estos canales para que nadie reciba dos respuestas.

## 1. Crear la app

1. En <https://developers.facebook.com> crea una app de tipo negocio, dentro del portafolio comercial de Econotec.
2. Agrega Messenger e Instagram, y conecta la página y la cuenta de Instagram.
3. Genera un token de la página. Usa uno de larga duración (por ejemplo, de un usuario del sistema), no uno de prueba.

Permisos: `pages_show_list`, `pages_manage_metadata`, `pages_messaging`, `pages_read_engagement`, `business_management`,
`instagram_basic` e `instagram_manage_messages`.

## 2. Poner las claves en el servidor

En el archivo `.env` del servidor. No las envíes por chat ni correo.

| Clave | Qué es |
|---|---|
| `META_APP_SECRET` | Clave secreta de la app |
| `META_VERIFY_TOKEN` | Una clave larga que inventas tú |
| `META_PAGE_ID` | Identificador de la página de Facebook |
| `META_PAGE_TOKEN` | Token de la página |
| `META_IG_ID` | Identificador de la cuenta profesional de Instagram |
| `META_GRAPH_VERSION` | Versión de la API. Déjala en `v27.0` salvo que Meta indique otra |

Luego reinicia Econotec: `sudo systemctl restart econotec`.

## 3. Registrar el webhook

- Dirección: `https://econosystem.cc/crm/api/meta/webhook/`
- Token de verificación: el mismo `META_VERIFY_TOKEN`
- Página: `messages`, `messaging_postbacks`, `messaging_referrals` y `message_echoes`
- Instagram: `messages`, `messaging_postbacks` y `messaging_referral`

La página también debe quedar suscrita a la app.

## 4. Probar

1. Escribe a la página y a Instagram con una cuenta que tenga un rol en la app.
2. El mensaje debe aparecer en **Bandeja de entrada**. Respóndelo y confirma que llega.

Si no aparece: revisa Integraciones, el registro `sudo journalctl -u econotec -f` y si la página tiene otra aplicación
elegida como principal para los mensajes. En ese caso no la cambies sin planearlo: Whapify podría dejar de responder.

## 5. Abrirlo a todos los clientes

La documentación de Meta no es uniforme sobre cuándo hace falta. Cuenta con enviar la app a **revisión** y **verificar el
negocio**. Sin eso, puede que solo lleguen mensajes de personas con un rol en la app, y que falte el nombre del cliente.

## 6. Encender el bot

1. Quita la página o la cuenta de Instagram de Whapify.
2. En **CRM → Ajustes de WhatsApp**, activa «Bot también en Messenger» o «Bot también en Instagram».

Los chats anteriores siguen en «Humano»; los nuevos los atiende el bot.

## Apagarlo

Borra las claves `META_*` del `.env` y reinicia Econotec. Los chats guardados se conservan.
