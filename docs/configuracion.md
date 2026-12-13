# Configuración

Recorrido para dejar el agente listo en un equipo Windows, desde cero y con tus
propias cuentas. Se sigue una vez; después solo se vuelve a él para cambiar algo.
Todos los comandos se ejecutan desde la raíz del proyecto en PowerShell.

Cada persona crea **su propia** app de Azure (Outlook) y/o **su propio** cliente
OAuth de Google (Gmail). Nunca uses ni compartas los de otra persona: el
identificador y el archivo de cliente son de quien los creó y llevan su cuenta
como usuario de prueba.

- [1. Requisitos e instalación](#1-requisitos-e-instalación)
- [2. Ollama](#2-ollama)
- [3. Elegir buzones](#3-elegir-buzones)
- [4. App de Microsoft (Outlook)](#4-app-de-microsoft-outlook)
- [5. Cliente de Google (Gmail)](#5-cliente-de-google-gmail)
- [6. Cierre mensual: monthly_close y paso 0](#6-cierre-mensual-monthly_close-y-paso-0)
- [7. Extractos, créditos e informes de Invesbot (opcional)](#7-extractos-créditos-e-informes-de-invesbot-opcional)
- [8. Facturas: invoices](#8-facturas-invoices)
- [9. OCR para PDF escaneados (opcional)](#9-ocr-para-pdf-escaneados-opcional)
- [10. Tarea programada del cierre (opcional)](#10-tarea-programada-del-cierre-opcional)
- [11. Carpeta de datos](#11-carpeta-de-datos)
- [12. Paneles desde otros dispositivos (opcional)](#12-paneles-desde-otros-dispositivos-opcional)

## 1. Requisitos e instalación

1. Instala Git, Python 3.12 o posterior y Ollama.
2. Clona el repositorio y ejecuta el script de preparación. Comprueba que hay
   Python 3.12 o posterior (con `py -3` o `python`; si falta, se detiene con la
   dirección de descarga),
   crea `.venv`, instala las dependencias de `requirements.lock` (versiones exactas,
   comprobadas con su hash) y el proyecto, y descarga
   Chromium para las pruebas del panel. Después crea `configuracion.yaml` en la
   carpeta de datos a partir de la plantilla, solo si no existe: nunca sobrescribe
   lo que ya tienes.
   Al final informa, sin fallar, si falta Ollama, el modelo de la plantilla
   (`ollama pull qwen2.5:7b`) o Tesseract:

   ```powershell
   git clone <URL_DEL_REPOSITORIO>
   Set-Location agente-local
   .\scripts\bootstrap.ps1
   ```

3. Comprueba que todo funciona, sin credenciales, correos ni libros personales:

   ```powershell
   .\.venv\Scripts\python.exe -m pytest
   ```

   La configuración de pytest usa captura `sys`; no la cambies a `fd`, porque
   las pruebas gráficas de Windows fallan.

El script solo comprueba Ollama cuando `ollama.url` de `configuracion.yaml` apunta a esta misma
computadora (`127.0.0.1`, `localhost` o `::1`); con otra dirección avisa y no la consulta.

Al terminar, el script indica el siguiente paso: [elegir buzones](#3-elegir-buzones).

Si `requirements.lock` cambia en una versión nueva, cierra los paneles abiertos (Windows no
deja actualizar `.venv` mientras se usa) y vuelve a ejecutar
`.\scripts\bootstrap.ps1`: instala las versiones nuevas sin tocar tu configuración. Para
cambiar las versiones fijadas, consulta [Dependencias](desarrollo.md#dependencias).

### Archivos de configuración

Toda la configuración está en la carpeta de datos (`.local`, o la de
`AGENTE_LOCAL_DATA`; ver [11. Carpeta de datos](#11-carpeta-de-datos)), fuera de
Git, en dos archivos YAML que editas a mano:

| Archivo | Qué guarda | Plantilla |
|---|---|---|
| `configuracion.yaml` | Todo lo que configuras, en cuatro secciones: `ollama` y `microsoft` (las comparten las dos funcionalidades: un solo Ollama y una sola app de Azure), `monthly_close` (cierre mensual) e `invoices` (facturas). Admite comentarios con `#` | `config\configuracion.example.yaml` |
| `secretos.yaml` | Solo las contraseñas de los PDF de extractos (`statement_passwords`). Está aparte para que el archivo que abres para editar ajustes nunca las muestre. Créalo solo si el cierre lee extractos | `config\secretos.example.yaml` |

```yaml
ollama:
  url: http://127.0.0.1:11434
  model: qwen2.5:7b
microsoft:
  client_id: "<Application (client) ID>"
  authority: consumers
monthly_close:
  # ver la sección 6
invoices:
  # ver la sección 8
```

Una sección desconocida o una clave que no corresponde (por ejemplo
`graph_client_id` dentro de `invoices`) detiene el comando y dice cuál es. El
paso 0 del cierre no está aquí: se responde en el panel y se guarda en su base,
con quién lo cambió y cuándo.

## 2. Ollama

Las dos funcionalidades comparten **una sola instancia** de Ollama en
`http://127.0.0.1:11434` y el mismo modelo, `qwen2.5:7b`. Descárgalo una vez:

```powershell
ollama pull qwen2.5:7b
```

Un modelo sin etiqueta en `ollama.model` (por ejemplo `qwen2.5`) equivale a
`qwen2.5:latest`, como lo nombra Ollama.

No hace falta iniciar Ollama a mano. El lanzador reutiliza la instancia activa o,
si no hay ninguna, la inicia y al terminar cierra solo la que abrió. Nunca
descarga modelos. Usa el almacén de modelos predeterminado de Ollama; si defines
`OLLAMA_MODELS`, se respeta (ver la
[guía de Ollama](https://docs.ollama.com/faq#how-do-i-configure-ollama-server)).

El endpoint y el modelo se configuran una sola vez, en la sección `ollama` de
`configuracion.yaml` (`url` y `model`), y valen para las dos funcionalidades. Sin
esa sección se usan `http://127.0.0.1:11434` y `qwen2.5:7b`. Solo se aceptan
direcciones locales (`127.0.0.1`, `localhost` o `::1`).

Se evaluó `qwen3.5:9b` para facturas y se descartó: dio las mismas respuestas,
pero tardó 76,7 s en completar campos y 104,2 s en clasificar, frente a 7,4 s y
2,8 s con `qwen2.5:7b`, por su razonamiento previo a la respuesta.

Para comprobarlo: `.\scripts\agente-local.ps1 check-config` (cierre) o
`.\scripts\agente-local.ps1 invoices-check-config` (facturas) dicen si Ollama
responde y tiene el modelo.

## 3. Elegir buzones

Decide de qué correo lee cada funcionalidad. Las dos son independientes: pueden
usar el mismo proveedor o distintos.

| Funcionalidad | Proveedor | Qué necesitas | Sección |
|---|---|---|---|
| Cierre mensual | Outlook (Microsoft Graph, permiso `Mail.Read`) | Tu app de Azure | [4](#4-app-de-microsoft-outlook) |
| Cierre mensual | Gmail (permiso `gmail.readonly`) | Tu cliente OAuth de Google | [5](#5-cliente-de-google-gmail) |
| Facturas | Outlook o Hotmail (`provider: graph`, por defecto; permiso `Mail.ReadWrite`) | Tu app de Azure | [4](#4-app-de-microsoft-outlook) |
| Facturas | Gmail (`provider: gmail`; permiso `gmail.modify`) | Tu cliente OAuth de Google | [5](#5-cliente-de-google-gmail) |

- El cierre puede leer **varios buzones a la vez** (Outlook y Gmail de uno o más
  titulares). El buzón principal es el Outlook del primer titular o, si no tiene,
  el primer buzón de ese titular. Con solo Gmail no hace falta la app de Azure.
- Las facturas usan **un solo buzón**, de Outlook o de Gmail.
- Si usas Outlook en las dos funcionalidades, **una sola app de Azure** sirve para
  ambas.

Después de la sección 4 y/o la 5, sigue con la
[6](#6-cierre-mensual-monthly_close-y-paso-0) (cierre) y/o la
[8](#8-facturas-invoices) (facturas).

## 4. App de Microsoft (Outlook)

Registrarla y consultar correo no tiene costo. Hazlo una vez, con la cuenta de
Microsoft que usarás en el agente.

1. Si tu cuenta personal de Microsoft no tiene directorio de Microsoft Entra, el
   portal muestra el error `AADSTS16000`. Crea antes una cuenta gratuita de Azure,
   que crea ese directorio.
2. En [portal.azure.com](https://portal.azure.com): Microsoft Entra ID, App
   registrations, New registration.
   - Tipos de cuenta: debe admitir cuentas personales de Microsoft.
   - Redirect URI: plataforma «Aplicaciones móviles y de escritorio» con
     `http://localhost`.
3. En **API permissions**, agrega los permisos delegados de Microsoft Graph:
   - `Mail.Read`, para el cierre mensual.
   - `Mail.ReadWrite`, **solo si usas facturas con Outlook** (el agente mueve los
     correos aprobados).
4. No crees secretos de cliente. Copia el `Application (client) ID`: no es un
   secreto. Va una sola vez en `microsoft.client_id` de `configuracion.yaml`, y
   `microsoft.authority` es `consumers` (por defecto, cuentas personales) o
   `common`.

**Por qué es seguro usar una sola app para ambas.** Como la app puede tener
`Mail.ReadWrite`, los tokens de cualquiera de las dos funcionalidades pueden
llevar ese permiso. Por eso cada cliente limita en su código lo que hace: el del
cierre mensual solo envía `GET`, y el de facturas solo lee y mueve. Cada
funcionalidad guarda su propia sesión, y los tokens solo se envían a
`graph.microsoft.com/v1.0`.

## 5. Cliente de Google (Gmail)

Hazlo una vez, con la cuenta de Google que usarás (o una tuya, si el buzón es de
otra persona), en [console.cloud.google.com](https://console.cloud.google.com):

1. Crea un proyecto y habilita la **Gmail API**.
2. En la pantalla de consentimiento de OAuth elige tipo **Externo** y añade a cada
   cuenta de Gmail que usarás como **usuario de prueba**.
3. En Credenciales, crea un **ID de cliente de OAuth** de tipo **App de
   escritorio** y descarga el JSON. Guárdalo con el nombre y en la carpeta que
   corresponda; no lo subas a Git:
   - Cierre mensual (permiso `gmail.readonly`):
     `.local\MonthlyCloseAgent\gmail_client_secret.json`.
   - Facturas (permiso `gmail.modify`):
     `.local\MailInvoiceAgent\gmail_client_secret.json`, o la ruta que indiques en
     `invoices.gmail_client_secrets`.

   Puedes usar el mismo cliente en ambas rutas; el permiso se pide al iniciar
   sesión y cada funcionalidad solo pide el suyo. Conserva el archivo aunque ya
   hayas iniciado sesión: `check-config` lo exige, porque sin él no se puede
   volver a iniciar sesión cuando la sesión vence (por ejemplo, desde la tarea
   programada del cierre).

Con la app en estado **Testing**, Google emite sesiones que
[caducan a los 7 días](https://developers.google.com/identity/protocols/oauth2#expiration):
tendrás que volver a iniciar sesión casi en cada cierre. Pasarla a **In
production** sin verificar muestra la pantalla de app no verificada y limita la
app a 100 usuarios; no está comprobado si eso basta para uso personal. Una app
nueva queda en Testing.

El agente rechaza una sesión si Google concede cualquier permiso distinto del que
pide la funcionalidad (`gmail.readonly` en el cierre, `gmail.modify` en facturas).

## 6. Cierre mensual: monthly_close y paso 0

1. Comprueba que existe `configuracion.yaml` en la carpeta de datos (el script de
   la sección 1 lo crea desde la plantilla; no la copies encima de una
   configuración tuya):

   ```powershell
   if (-not (Test-Path ".local\configuracion.yaml")) {
     Copy-Item config\configuracion.example.yaml .local\configuracion.yaml
   }
   ```

2. Completa la sección `monthly_close` (y `microsoft` si algún buzón es de
   Outlook). Con **solo Outlook**:

   ```yaml
   microsoft:
     client_id: "<Application (client) ID>"
   monthly_close:
     max_messages: 200
     folder_scan_verified: false
   ```

   Con **solo Gmail** no hace falta `microsoft` ni `folder_scan_verified`; el buzón
   se declara en `mailboxes` (ver [Buzones](#buzones-en-monthly_close)):

   ```yaml
   monthly_close:
     max_messages: 200
     mailboxes:
       - {name: gmail, provider: gmail, owner: titular1, address: "<correo de Gmail>", verified: false}
   ```

   | Clave de `monthly_close` | Uso |
   |---|---|
   | `max_messages` | Máximo de avisos de remitentes aprobados que recorre una lectura, sumando todas las carpetas (hasta 10000); el resto del correo no cuenta. Si se supera, se detiene sin saltarse carpetas. Una primera sincronización grande puede necesitar más |
   | `folder_scan_verified` | Verificación del Outlook: `true` solo después de revisar el paso 5; mientras sea `false` no se importa nada de ese buzón |
   | `owners` | Titulares del hogar; ver [Titulares del hogar](#titulares-del-hogar). Sin ella hay un solo titular, «Titular 1» |
   | `mailboxes` | Lista de buzones; ver [Buzones](#buzones-en-monthly_close). Sin ella se lee solo el Outlook del primer titular |
   | `merchant_aliases` | Opcional. Nombres con que «Comercios frecuentes» agrupa un comercio escrito de varias formas, por ejemplo `Uber: [UBER]` o `La Tienda del Café: [LATIENDADELCAFE, LA TIENDA DEL CAFE]`. Un comercio cuyo texto contiene uno de los textos (sin distinguir mayúsculas) se muestra con ese nombre; gana el primero que coincida. Hasta 200 nombres, 20 textos por nombre y 80 caracteres. Solo cambia el panel, no lo guardado, y editarlo no reinicia un escaneo interrumpido. Vive aquí y no en el código porque revela dónde compras. Un valor inválido detiene `serve` |
   | `statement_senders`, `credit_ledgers` | Opcionales: extractos y registros de créditos; ver la [sección 7](#7-extractos-créditos-e-informes-de-invesbot-opcional) |

   Una clave que no está en esta tabla (por ejemplo, una mal escrita) detiene el
   cierre con un mensaje que lista las claves válidas, en lugar de ignorarse.

   El Outlook usa la app de `microsoft.client_id`, que solo se exige si algún
   buzón es de Outlook.

3. Abre el panel y completa el **paso 0**: ubicación y zona horaria, alias de tus
   cuentas, cuentas excluidas, etiqueta para transferencias, tratamiento de ahorros
   y de transferencias a personas, moneda, categorías, remitentes exactos de los
   avisos del banco y autorización para contenido confidencial. Usa alias: no
   escribas números de cuenta, contraseñas ni tokens. Sin este paso la lectura
   queda bloqueada. Las categorías no vienen precargadas; una lista inicial
   recomendada es `Domicilios y restaurantes`, `Compras`, `Salud y farmacia`,
   `Transporte`, `Suscripciones`, `Mercado y tiendas` y `Otros gastos`.

   ```powershell
   .\scripts\agente-local.ps1
   ```

4. Inicia sesión. Se abre la página del proveedor en el navegador del sistema; el
   agente no ve tu contraseña ni interviene en MFA o captcha. Sin `-Mailbox` es el
   Outlook del primer titular; con `-Mailbox <nombre>`, ese buzón:

   ```powershell
   .\scripts\agente-local.ps1 login
   .\scripts\agente-local.ps1 login -Mailbox gmail
   ```

5. **Valida el recorrido antes de importar.** Este comando lista solo metadatos
   (no abre mensajes ni usa Ollama) y comprueba por buzón que cada carpeta
   coincida con su total:

   ```powershell
   .\scripts\agente-local.ps1 scan -ReadOnly -Start 2026-10-01 -End 2026-11-01
   ```

   Si todo cuadra, marca el buzón como verificado: `folder_scan_verified` a `true`
   (Outlook) o `verified` a `true` en su entrada de `mailboxes` (Gmail).
   Luego sigue con [Primer uso](cierre-mensual.md#primer-uso) en la guía del cierre.

6. Comprueba la configuración:

   ```powershell
   .\scripts\agente-local.ps1 check-config
   ```

   Imprime el primer faltante, en el orden en que se configura, con su siguiente
   paso y la sección de esta guía; repite hasta que diga que está lista. No
   contacta ningún buzón.

### Buzones en monthly_close

`mailboxes` declara cada buzón que lee el cierre. Ejemplo con un Outlook y un
Gmail de dos titulares:

```yaml
monthly_close:
  folder_scan_verified: true
  owners:
    - name: "<nombre del primer titular>"
    - name: "<nombre del segundo titular>"
  mailboxes:
    - {name: outlook, provider: graph, owner: titular1}
    - {name: gmail, provider: gmail, owner: titular2, address: "<correo de Gmail del titular>", verified: false}
```

| Clave | Significado |
|---|---|
| `name` | Nombre del buzón (minúsculas, números y guiones). Se usa en `login -Mailbox`. `facturas` está reservado |
| `provider` | `graph` (Outlook) o `gmail` |
| `owner` | Clave del titular (`titular1`, `titular2`…; ver [Titulares del hogar](#titulares-del-hogar)): titular de todo lo que se importa desde ese buzón |
| `verified` | Solo Gmail. `true` tras revisar `scan -ReadOnly`; mientras sea `false` no se importa nada. Outlook usa `folder_scan_verified` |
| `address` | Solo Gmail. Correo exacto de la cuenta: se rechaza un inicio de sesión con otra. Necesario para que la tarea programada pueda pedir un nuevo inicio de sesión |
| `token_cache` | Opcional. Archivo de sesión (por defecto `graph_token_cache.bin` y `gmail_token_<name>.json`) |
| `client_secrets` | Opcional, solo Gmail. Por defecto `gmail_client_secret.json` |
| `origin` | Opcional. Forma parte de la identidad de cada mensaje (por defecto `outlook.live.com` y `mail.google.com`). No lo cambies después de importar: volvería a importar todo |
| `accounts`, `excluded_accounts` | Opcional. Alias de cuentas de ese titular para Ollama; si faltan, se usan los del paso 0 |

El buzón principal, que leen por defecto `pilot` y `login` sin `-Mailbox`, es el
Outlook del primer titular o, si ese titular no tiene Outlook, su primer buzón. Los
remitentes aprobados del paso 0 valen para todos los buzones. Cada buzón se
verifica por separado y el cierre no importa de uno hasta que lo esté.

El recorrido de solo lectura muestra, por buzón, cuántos mensajes listó y cuántos
son de remitentes aprobados. Revísalo antes de marcar el buzón como verificado.

### Titulares del hogar

Si en el hogar hay más de un titular, decláralos en `monthly_close.owners`, en el
orden que quieras ver en el panel:

```yaml
monthly_close:
  owners:
    - name: "<nombre del primer titular>"
    - name: "<nombre del segundo titular>"
```

- Cada titular recibe una **clave** por su posición en la lista: `titular1`,
  `titular2`… (hasta 20). Es la que se usa en `owner` de cada buzón, en
  `statement_passwords` de `secretos.yaml`, en `owner` de `credit_ledgers`, en las
  carpetas `invesbot` y en `-Owner` del lanzador. `name` es solo el nombre que muestra el panel; los
  nombres no se pueden repetir. Cada titular admite solo `name`: cualquier otro campo
  detiene el cierre con un mensaje que lo indica.
- **No cambies el orden después de importar**: la clave va con la posición, así
  que reordenar la lista cambiaría de dueño los movimientos. Un titular nuevo va
  al final.
- El **primer titular** es el dueño de lo que existía antes de que hubiera
  titulares, y su Outlook es el buzón principal (el del piloto y `login` sin
  `-Mailbox`).
- Si la base tiene datos de un titular que la lista no declara, el cierre se
  detiene sin cambiar nada.

## 7. Extractos, créditos e informes de Invesbot (opcional)

**Extractos del banco y de Protección.** Agrega los remitentes exactos en
`monthly_close.statement_senders` de `configuracion.yaml`:

```yaml
monthly_close:
  statement_senders: ["<remitente exacto del banco>", afp_proteccion@proteccion.com]
```

y las contraseñas de los PDF en `secretos.yaml` (plantilla
`config\secretos.example.yaml`), junto a `configuracion.yaml`:

```yaml
statement_passwords:
  titular1: "<contraseña de los PDF del primer titular>"
  titular2: "<contraseña de los PDF del segundo titular>"
```

Los extractos se leen cuando hay cualquiera de las dos; si falta la otra, la
lectura se detiene y dice qué falta. Se buscan en **todos los buzones**
configurados, y el banco cifra los PDF de cada titular con su propia contraseña.
`statement_passwords` asigna una a cada titular, y los PDF de un buzón se abren
**solo con la contraseña de su titular**. Si no la abre (por ejemplo, un extracto
de otra persona reenviado a ese buzón), ese extracto se omite entero, la lectura dice
cuál y de qué buzón, y queda en «Avisos sin extraer»: nunca se cuenta como del
titular equivocado. Un buzón con extractos y sin contraseña de su titular sí detiene
la conciliación. Escribe tú
las contraseñas en el archivo: el agente nunca las pide.

Las contraseñas quedan en texto plano en `secretos.yaml`, fuera de Git, por
decisión del usuario, y nunca se imprimen. Solo se leen adjuntos de esos
remitentes exactos. Uso en [Extractos](cierre-mensual.md#conciliar-extractos).

**Registro de pagos de un crédito.** Si llevas tus pagos de un crédito en Excel,
descríbelo en `monthly_close.credit_ledgers`:

```yaml
monthly_close:
  credit_ledgers:
    - owner: titular1
      suffix: "NNNN"
      name: Nombre del crédito
      path: "C:\\ruta\\al\\libro.xlsx"
      sheet: Hoja1
      bonus_months: [6, 12]
      category: Transporte
      payroll: true
      product: CREDITO
      contrast: capital
```

| Clave | Uso |
|---|---|
| `owner` | Clave del titular del crédito (`titular1`, `titular2`…); otro valor detiene la importación |
| `product` | `CREDITO` (consumo o vehículo) o `HIPOTECARIO` |
| `contrast` | `capital`: el capital del registro contra la baja del saldo de capital del extracto. `payments`: los pagos del registro contra los que lista el extracto en cada periodo (hipotecario, cuyo saldo incluye intereses) |
| `payroll` | `true` si las cuotas se descuentan de la nómina (por defecto `false`) |
| `bonus_months` | Meses de prima en que un abono a capital es descuento de nómina |
| `category` | Categoría de gasto configurada en el paso 0 |

Uso en [Créditos](cierre-mensual.md#créditos-y-nómina).

**Informes de Invesbot.** Descarga del banco el informe mensual de cada plan y guarda los
PDF en `.local\MonthlyCloseAgent\invesbot\<clave del titular>` (`invesbot\titular1`,
`invesbot\titular2`…), según de quién sea el plan: el titular es el de la carpeta. No hay archivo de configuración ni
contraseña. `scan`, `import` y el cierre programado (sin `-ReadOnly`) los leen en cada
ejecución. Las carpetas `invesbot` van dentro de la carpeta de datos
([11. Carpeta de datos](#11-carpeta-de-datos)). Uso en
[Informes de Invesbot](cierre-mensual.md#informes-de-invesbot).

## 8. Facturas: invoices

1. Comprueba que existe `configuracion.yaml` en la carpeta de datos (ver la
   [sección 6](#6-cierre-mensual-monthly_close-y-paso-0), paso 1).

2. Elige el proveedor con `invoices.provider` y completa la sección `invoices`.
   El Ollama y la app de Azure son los de las secciones `ollama` y `microsoft`,
   compartidas con el cierre. Con **Outlook** (`graph`, el valor por defecto; la
   app de la [sección 4](#4-app-de-microsoft-outlook) con `Mail.ReadWrite`):

   ```yaml
   microsoft:
     client_id: "<Application (client) ID>"
   invoices:
     provider: graph
     workbook: "C:\\Ruta\\Resumen_Facturas.xlsx"
     backup_dir: ".local\\MailInvoiceAgent\\Backups"
     sheet: Hoja1
     approver: "<tu nombre>"
   ```

   Con **Gmail** (el cliente de la [sección 5](#5-cliente-de-google-gmail)); no
   hace falta `microsoft`:

   ```yaml
   invoices:
     provider: gmail
     gmail_client_secrets: ".local\\MailInvoiceAgent\\gmail_client_secret.json"
     workbook: "C:\\Ruta\\Resumen_Facturas.xlsx"
     backup_dir: ".local\\MailInvoiceAgent\\Backups"
     sheet: Hoja1
     approver: "<tu nombre>"
   ```

   | Clave de `invoices` | Uso |
   |---|---|
   | `provider` | `graph` (por defecto) o `gmail` |
   | `gmail_client_secrets` | Solo con `gmail`: ruta del JSON del cliente de Google (por defecto `.local\MailInvoiceAgent\gmail_client_secret.json`) |
   | `workbook`, `sheet` | Libro de Excel y hoja (`Hoja1`) donde se registran las facturas |
   | `backup_dir` | Obligatoria. Carpeta de copias del libro; se conservan las 5 más recientes |
   | `approver` | Nombre que se precarga en «Aprobado por» |
   | `ocr` | Ruta de Tesseract, de `tessdata` e idiomas (`spa+eng`) |
   | `excluded_senders` | Direcciones exactas o `@dominio` cuyos correos nunca son facturas para registrar (por ejemplo, recibos en USD, porque el libro solo admite COP). Se archivan a mano |
   | `folder_rules` | Opcional. Carpeta por remitente exacto o `@dominio`; solo se usa cuando un correo no trae contenido que analizar |
   | `attachments_dir` | Opcional. Carpeta temporal de adjuntos (por defecto `MailInvoiceAgent\attachments` dentro de la carpeta de datos: `.local`, o `AGENTE_LOCAL_DATA` si la defines); cada ejecución borra lo suyo |

   `ollama`, `graph_client_id` y `graph_authority` dentro de `invoices` detienen
   el comando: van en las secciones compartidas. Las rutas relativas se resuelven
   desde la raíz del proyecto. Si tu configuración de versiones anteriores trae
   `invoices.attachments_dir: tmp`, quita esa clave para que los adjuntos vayan a la
   carpeta de datos (`.local` por defecto).

3. Con Gmail, crea en Gmail las **etiquetas** que usarás como carpetas (por
   ejemplo `Facturas/Luz`): el agente nunca crea etiquetas y se detiene si falta
   la del destino. Con Outlook usa las carpetas que ya tienes.

4. Inicia sesión en el buzón de facturas:

   ```powershell
   .\scripts\agente-local.ps1 login -Mailbox facturas
   ```

   La sesión queda en `.local\MailInvoiceAgent\graph_token_cache.bin` (Outlook) o
   `.local\MailInvoiceAgent\gmail_token.json` (Gmail). Los lotes nunca abren un
   navegador: si la sesión falta o venció, se detienen y piden iniciar sesión.

5. Comprueba la configuración:

   ```powershell
   .\scripts\agente-local.ps1 invoices-check-config
   ```

   Imprime el primer faltante (configuración, cliente de Google o app de Azure,
   sesión, libro, Ollama y, si configuraste `ocr`, Tesseract) con su siguiente
   paso y la sección de esta guía. No contacta el buzón.

## 9. OCR para PDF escaneados (opcional)

Solo hace falta para facturas en PDF sin texto. Sin Tesseract, esas facturas
quedan para revisión manual.

1. `winget install --id UB-Mannheim.TesseractOCR -e`
2. Descarga `spa.traineddata` de
   [tessdata_fast](https://github.com/tesseract-ocr/tessdata_fast) a
   `.local\MailInvoiceAgent\tessdata` y copia ahí `eng.traineddata` desde
   `C:\Program Files\Tesseract-OCR\tessdata`.
3. Ajusta `invoices.ocr` en `configuracion.yaml` si usas otras rutas.

## 10. Tarea programada del cierre (opcional)

Después de configurar y validar los buzones, instala la tarea en el Programador
de tareas de Windows (persiste aunque cierres VS Code):

```powershell
.\scripts\register-monthly-close.ps1 -WhatIf   # muestra lo que haría
.\scripts\register-monthly-close.ps1
Get-ScheduledTaskInfo -TaskName "AgenteLocal-MonthlyClose"
```

Para quitarla: `.\scripts\register-monthly-close.ps1 -Remove`. Qué hace y cuándo:
[Cierre y tarea programada](cierre-mensual.md#cierre-y-tarea-programada).

## 11. Carpeta de datos

Por defecto todo se guarda en `.local` dentro del proyecto, incluidos
`configuracion.yaml` y `secretos.yaml`. Para usar otra carpeta, define la variable
de entorno `AGENTE_LOCAL_DATA` con esa ruta y ajusta las rutas de la sección
`invoices` que apunten a `.local`. El lanzador y la tarea programada usan esa
carpeta; `-DataDir` cambia solo la carpeta de datos del cierre, y la configuración
se sigue leyendo de `configuracion.yaml` en la carpeta de datos. Definir la
variable no mueve los datos:

1. Cierra los paneles y copia el contenido de `.local` a la carpeta nueva.
2. Define la variable y abre una terminal nueva para que la tome.
3. Si instalaste la tarea programada, regístrala otra vez con
   `.\scripts\register-monthly-close.ps1`: guarda la ruta que había al instalarla.
4. Comprueba con `.\scripts\agente-local.ps1 check-config` y borra la copia anterior
   cuando todo funcione.

Si el proyecto está dentro de OneDrive (por ejemplo en `Documentos`) y OneDrive
está en ejecución, `.local` se copia a la nube de Microsoft con las sesiones de los
buzones, la clave de la autoridad local de la red y las bases de datos.
`check-config` de las dos funcionalidades avisa cuando la carpeta de datos queda
dentro de una carpeta de OneDrive y el proceso `OneDrive.exe` está en ejecución;
con OneDrive cerrado o desactivado no avisa, aunque Windows conserve la carpeta.
El aviso no detiene nada. Para evitarlo, mueve los datos a una carpeta fuera de
OneDrive con los pasos anteriores.

La carpeta de datos debe ser solo de tu cuenta: tiene las sesiones de los buzones, las
contraseñas de los extractos y las bases de datos. `.local` dentro de tu perfil de
Windows ya lo es. Una carpeta creada fuera del perfil, por ejemplo en `C:\`, hereda
permisos que dejan leerla a las demás cuentas del equipo. `check-config` de las dos
funcionalidades avisa cuando otra cuenta, aparte de la tuya, el sistema y los
administradores, puede entrar en la carpeta de datos (y en la de `-DataDir` del cierre),
o cuando no puede leer sus permisos. El aviso no detiene nada. Para dejarla solo para tu
cuenta:

```powershell
icacls "C:\ruta\de\datos" /inheritance:r /grant:r "${env:USERNAME}:(OI)(CI)F" "*S-1-5-18:(OI)(CI)F" "*S-1-5-32-544:(OI)(CI)F"
```

El comando quita los permisos heredados. Si el aviso sigue, `icacls "C:\ruta\de\datos"`
muestra la cuenta que queda; quítala con `icacls "C:\ruta\de\datos" /remove:g "<cuenta>"`.

Las pruebas usan siempre una carpeta temporal y nunca leen ni
escriben `.local`.

Los estados de lotes de facturas dependen de la app (`microsoft.client_id`), el libro
y la hoja. Si cambias alguno, los lotes guardados dejan de reconocerse; la
[limpieza de lotes](facturas.md#limpiar-lotes) los borra.

## 12. Paneles desde otros dispositivos (opcional)

Los paneles escuchan solo en tu equipo. Con `-Red` también puedes usarlos desde
otro computador o un celular de la misma red de casa: consultar y decidir, igual
que en el equipo. Solo entran los dispositivos que emparejas tú.

**Una vez**

1. Comprueba que la red de tu casa está marcada como **privada** en Windows
   (Configuración → Red e Internet → la conexión → Tipo de perfil de red). No lo
   hagas en redes públicas, como las de un café.
2. Crea la regla del firewall desde una PowerShell abierta **como administrador**:

   ```powershell
   .\scripts\agente-local.ps1 lan-firewall
   ```

   Permite la entrada solo a los puertos 8767 (cierre) y 8768 (facturas), solo
   en redes privadas y solo desde tu subred. Mientras ningún panel se abre con
   `-Red`, nada escucha en esos puertos. Para quitarla: `lan-firewall -Remove`.
   Cada vez que usas `-Red`, el lanzador avisa (sin detenerse) si falta esta regla
   o si alguna red del equipo no es privada, porque en ese caso los otros
   dispositivos solo verían que la página no carga.

**Cada vez**

1. Abre el panel con `-Red`:

   ```powershell
   .\scripts\agente-local.ps1 serve -Red      # cierre mensual
   .\scripts\agente-local.ps1 import -Red     # importa y luego abre el panel del cierre
   .\scripts\agente-local.ps1 invoices -Red   # lote de facturas
   ```

   La terminal muestra la dirección para los otros dispositivos (por ejemplo
   `https://192.168.1.20:8767/`) y la huella del certificado de la red de casa. Con
   `import -Red` el panel se abre en otra ventana de terminal, y es ahí donde
   aparecen la dirección y los códigos; el lanzador lo recuerda al terminar. Si
   el equipo no tiene una dirección de red privada, el comando se detiene sin
   abrir nada.
2. En el otro dispositivo abre esa dirección. La primera vez, el navegador avisa
   que no conoce el certificado (ver abajo).
3. Escribe un nombre para el dispositivo y pulsa **Pedir código**. El nombre no
   puede ser el de otro dispositivo con la sesión vigente en ese panel (sin
   distinguir mayúsculas): usa otro, o revoca el anterior con `devices -Revoke`.
   Tampoco puede empezar por guion ni llevar comillas dobles, `$`, `` ` `` o `\`.
   El código aparece **solo en la terminal del computador**, junto con el nombre y
   la dirección del dispositivo que lo pidió; no se guarda en el registro de la
   ejecución. Escríbelo en el dispositivo y pulsa **Entrar**.

El código sirve una vez, vence a los 5 minutos y solo vale para el dispositivo
que lo pidió. Solo cuenta como intento fallido un código equivocado del dispositivo
que lo pidió; los de otros equipos y los códigos vencidos piden uno nuevo sin
gastar intentos. Tras 5 fallos seguidos, ese dispositivo no puede emparejarse hasta
reiniciar el panel; un emparejamiento correcto vuelve a empezar su cuenta. Cada
dispositivo puede pedir como máximo 10 códigos por ejecución; después hay que reiniciar
el panel. Todos juntos pueden pedir como máximo 20 códigos cada 5 minutos: si alguien de
la red pide muchos, espera unos minutos y vuelve a intentarlo. Los intentos de un
dispositivo no afectan a los demás. Cada uno puede mantener abiertas como máximo 16
conexiones, y todos juntos, 64. Si la lista de dispositivos emparejados está dañada, el panel no
deja entrar a nadie, ni siquiera a emparejarse, y el detalle aparece solo en la
terminal. La
terminal avisa de cada código fallido, con los intentos que quedan, y de cada
dispositivo que queda emparejado. Si aparece en la terminal una solicitud que no
hiciste, no escribas el código y cierra el panel.

La sesión del dispositivo dura 12 horas; después el panel vuelve a la página de
emparejamiento y pide un código nuevo, y el nombre queda libre. El dispositivo
recuerda el nombre con el que se emparejó (solo en su navegador y para esa
dirección del equipo), así que basta con pulsar **Pedir código** y escribir el
código; el nombre no autoriza nada, solo el código. Cada
panel tiene sus propios dispositivos: emparejarse con el cierre no da acceso a
facturas.

**Certificado de la red de casa**

La conexión va cifrada con un certificado que el agente crea en tu equipo la
primera vez (`.local\red-local\ca.crt`) y que solo puede respaldar direcciones de
redes privadas, nunca un sitio de Internet. Instálalo una vez en cada dispositivo
para que el navegador deje de avisar:

1. En la página de emparejamiento, pulsa **Descargar el certificado**.
2. Comprueba que la huella que muestra el dispositivo al instalarlo coincide con
   la de la terminal.
3. Instálalo como certificado de autoridad (CA). Los menús cambian según la
   versión: en Android suele estar en Seguridad → Cifrado y credenciales →
   Instalar un certificado → Certificado de CA; en iPhone se instala como perfil y
   luego se activa en General → Información → Ajustes de confianza de
   certificados; en Windows, en «Entidades de certificación raíz de confianza» del
   usuario.

Sin instalarlo también puedes aceptar el aviso del navegador, pero entonces no hay
forma de saber si otro equipo de la red se interpone. La página de emparejamiento
no muestra la huella: la serviría el mismo equipo que quieres comprobar, así que
la única comparación válida es la del dispositivo al instalar el certificado.
No compartas `ca.key`: es la clave que firma ese certificado.

**Dispositivos emparejados**

```powershell
.\scripts\agente-local.ps1 devices                     # lista los de cada panel
.\scripts\agente-local.ps1 devices -Revoke "Celular"   # revoca uno en los dos paneles, sin distinguir mayúsculas
.\scripts\agente-local.ps1 devices -RevokeAll          # revoca todos
```

La revocación aplica de inmediato, aunque el panel esté abierto. Los cambios
hechos desde otro dispositivo quedan auditados con su nombre (ver la
[auditoría del cierre](cierre-mensual.md#auditoría) y el aprobador en
[facturas](facturas.md#el-panel-de-revisión)).
