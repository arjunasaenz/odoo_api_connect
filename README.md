# API Connect V2 — addon de Odoo

Versión candidata `18.0.5.0.0` — Odoo 18 (Community/Enterprise, self-hosted u Odoo.sh).
La compatibilidad Odoo 17/19 y los dispositivos físicos requieren certificación.
No se instala en Odoo Online.

## Configuración

1. Instale o actualice el addon `api_connect`, con `hr` y `hr_attendance`.
2. En la empresa de Odoo correspondiente, abra API Connect → Configuración. Use
   `https://api-connect.cloud`, el UUID del tenant y un API Token (preferido)
   con los permisos mínimos precisos. Como alternativa se admite JWT con
   usuario y contraseña; no se retiene la sesión entre operaciones.
3. El PAT requiere al menos una terminal visible con `terminals:read` para
   comprobar el tenant antes de operaciones adicionales. Para un tenant vacío
   registre su primera terminal en el portal o use JWT con identidad validada.
4. Pruebe conexión, sincronice terminales y grupos. Asigne PIN y terminales
   a cada empleado dentro de su empresa. No recicle PIN durante un periodo de
   recuperación de eventos.
5. Configure el modo de asistencia de cada terminal: entrada, salida, automático,
   o no genera asistencia (predeterminado seguro). Configure ventana anti-repetición
   y emparejamiento por grupo.
6. Configure la URL pública HTTPS de Odoo (parámetro opcional
   `api_connect.web_base_url`), registre webhook. API Connect genera el secret
   HMAC y Odoo lo conserva de forma restringida. Solo recibe `ATTENDANCE`.
7. Opcionalmente habilite recuperación de eventos (cada cinco minutos, inicio
   predeterminado una hora atrás, ventanas acotadas de 24 horas con solape).
   No se garantiza recuperar eventos ya purgados por retención de API Connect.

Credenciales e imágenes se consideran sensibles. Los secretos no se incluyen en
logs de comandos; los administradores de base de datos siguen siendo de confianza.
La foto facial usa un enlace HTTPS firmado por empleado y de 10 minutos, distinto
del secret del webhook. No habilitar URLs públicas de prueba en producción.

## Operaciones y estados

- Inventario, CRUD de terminal/grupos, estado, información y capacidades.
- Alta, edición, baja de empleados; tarjeta, rostro, huella y foto según soporte
  del dispositivo. PIN se conserva como texto. La expiración se envía al crear,
  pero su modificación independiente no está cubierta por el contrato revisado.
- Apertura de puertas, sincronización de hora, reinicio, limpieza de asistencia
  y datos (administrador); configuración de puertas, horarios, feriados y visitantes.
- Alta masiva con Idempotency-Key por solicitud y seguimiento de bulk UUID.
  La baja masiva envía bajas individuales porque el contrato público PAT
  revisado no admite el bulk delete.
- Registro y rotación del webhook; listado de entregas y recuperación local.
- La aceptación HTTP 202 no da evidencia de ejecución física. Consulte los
  identificadores de comando y el estado remoto; no repita automáticamente
  escrituras con resultado incierto. Los eventos tardíos que quedarían dentro
  de una asistencia histórica requieren revisión.
- Las operaciones salientes están limitadas a Administrador API Connect.
  Usuarios del conector conservan lectura. Las empresas tienen configuraciones
  y registros separados.

### Funciones V1 sin equivalencia pública verificada

No se invocan rutas privadas o antiguas. Quedan desactivados explícitamente:
Wiegand, mensajes/publicidad, comandos directos sin contrato público, restauración
genérica de fábrica, reset de acceso antiguo, invitación selfie, biodata genérica,
renovación independiente, definición/grupo legado de acceso y salud interna Redis.
La autorización individual y masiva usa el formulario de empleados basado en
horario y puertas V2, sin recrear usuarios; no se traducen números de grupo V1
automáticamente. El registro de usuario por sí solo no concede puertas explícitas;
los controladores que requieren puertas al registrar deben usar la opción de
alta con puertas explícitas del mismo formulario. El borrado de tarjeta en ZKTeco
ACC o tipo desconocido se bloquea desde Odoo porque requiere confirmar cuáles
tarjetas conservar en API Connect.
No hay reintento manual de entrega expuesto en el contrato público revisado:
usar recuperación por eventos, sin fabricar payloads.

## Migración segura

En instalaciones V1 haga un respaldo y pruebe sobre copia de la base. El upgrade
mantiene los registros locales e históricos, empleados y asistencia; invalida
identificadores remotos y credenciales V1 e impide generar nuevas asistencias
hasta configurar V2. Debe sincronizar nuevamente, revisar coincidencias por
serial/nombre, asignar terminales y modos, y registrar el nuevo webhook.
Instalaciones con datos V1 y múltiples empresas o múltiples configuraciones
requieren una asignación explícita previa: se detiene la migración para no
reasignar historiales arbitrariamente. El webhook V1 y sus URLs de fotos
ya no se aceptan. Revise/desactive la suscripción V1 en origen al realizar el corte.

## Verificación

```sh
python -m unittest discover -s tests -v
python -m compileall -q api_connect
```

CI ejecuta pruebas offline y una instalación aislada con Odoo 18/PostgreSQL.
Los dispositivos físicos y la API desplegada se certifican aparte. Esta rama
no está aprobada para producción hasta completar los gates. No se usa un
SDK privado ni se copia su código al repositorio público.
