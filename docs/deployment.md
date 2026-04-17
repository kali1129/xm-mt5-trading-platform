# Guía de Despliegue e Instalación Local en Windows

## Alcance

Esta guía es para una instalación local de Windows con estas suposiciones:

- Máquina Windows
- MetaTrader 5 instalado localmente
- Cuenta demo de XM disponible
- Python 3.11 o más reciente instalado
- repositorio ya clonado localmente
- el orden de ejecución previsto es backtest, luego modo paper, luego modo live contra la cuenta demo de XM

En este repositorio, "modo demo live" significa que la aplicación se ejecuta en modo `live` pero la cuenta XM conectada es una cuenta demo.

## 1. Configuración del Entorno Python

Abre PowerShell y muévete a la raíz del repositorio:

```powershell
Set-Location <repo-root>
```

Verifica Python:

```powershell
python --version
```

Resultado esperado:

- Python 3.11 o más reciente está disponible en `PATH`

Crea el entorno virtual si no existe todavía:

```powershell
python -m venv .venv
```

Actívalo cuando quieras ejecutar comandos manualmente:

```powershell
.\.venv\Scripts\Activate.ps1
```

## 2. Instalación de Dependencias

El repositorio incluye un script de bootstrap que realiza la configuración local estándar:

```powershell
.\scripts\bootstrap_windows.ps1
```

Lo que hace:

- crea `.venv` si es necesario
- actualiza `pip`
- instala el proyecto y las dependencias de desarrollo
- copia `.env.example` a `.env` si falta `.env`
- inicializa la base de datos SQLite local

Si prefieres instalar manualmente:

```powershell
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
```

## 3. Preparación del Terminal MT5

Prepara MetaTrader 5 antes de intentar cualquier flujo de trabajo con el puente en vivo:

1. Inicia MetaTrader 5 manualmente.
2. Inicia sesión en la cuenta demo de XM.
3. Confirma que el tipo de cuenta correcto se muestra en el terminal.
4. Abre el símbolo y el marco temporal que planeas usar, por ejemplo `EURUSD` en `M5`.
5. Habilita el trading algorítmico en MT5.
6. Mantén el terminal en ejecución mientras pruebas el lado de Python.

Verificaciones recomendadas dentro de MT5:

- `Herramientas -> Opciones -> Asesores Expertos`:
  - permitir trading algorítmico
  - permitir importaciones solo si tu configuración de EA lo requiere
- `Herramientas -> Opciones -> Comunidad / Servidor`:
  - confirma que el terminal está conectado y actualizando

## 4. Instalación del EA en MetaTrader 5

El EA de puente MT5 preferido en este repositorio es:

- `mql5/Experts/XMBridgeEA.mq5`

Instálalo de la siguiente manera:

1. Abre MetaEditor desde MetaTrader 5.
2. Abre `XMBridgeEA.mq5`.
3. Compila el EA.
4. Confirma que no hay errores de compilación.
5. Adjunta el EA al gráfico objetivo en MetaTrader 5.
6. Asegúrate de que el símbolo y el marco temporal del gráfico coincidan con tu configuración.

Después de adjuntar el EA:

- el EA debería comenzar a escribir payloads de estado en el área `MQL5\Files` de MT5
- el proceso de Python debería poder consumir esos archivos de estado más tarde

## 5. Permisos de Carpetas para el Puente Basado en Archivos

Este repositorio utiliza un puente local basado en archivos entre MT5 y Python.

Directorios del puente del repositorio:

- `mql5/Files/inbound`
- `mql5/Files/outbound`

Qué verificar:

1. El usuario de Windows que ejecuta MT5 y PowerShell puede leer y escribir en estos directorios.
2. El terminal MT5 puede acceder a su propia carpeta `MQL5\Files`.
3. El EA y el proceso de Python coinciden en las mismas ubicaciones de archivos locales.

Verificaciones recomendadas:

- crea y elimina un archivo de prueba en ambos directorios del puente desde PowerShell
- confirma que MT5 no está instalado en una ubicación con permisos restrictivos que bloqueen las escrituras de archivos
- evita colocar el repositorio en una carpeta sincronizada que pueda bloquear archivos JSON durante las escrituras

## 6. Configuración de Variables de Entorno

Copia `.env.example` a `.env` si el bootstrap no lo hizo ya:

```powershell
Copy-Item .env.example .env
```

Completa como mínimo:

```text
XM_MT5_LOGIN=<your-xm-demo-login>
XM_MT5_PASSWORD=<your-xm-demo-password>
XM_MT5_SERVER=<your-xm-demo-server>
XM_MT5_PATH=C:\Path\To\MetaTrader 5\terminal64.exe
BOT_AUDIT_DB_PATH=data\xm_bot.sqlite3
BOT_LOG_LEVEL=INFO
CODEX_MAINTENANCE_ENABLED=true
LOCAL_CONTROL_ENABLED=true
```

Notas:

- usa la ruta real del ejecutable MT5 instalado en tu máquina
- mantén `.env` fuera del control de código fuente
- `LOCAL_CONTROL_TOKEN` solo es necesario cuando `config/control-center.yaml` establece `auth.required: true`
- `config/control-center.yaml` por defecto usa control local independiente, por lo que no se requiere un latido de gateway para el arranque local normal
- revisa `docs/secrets-handling.md` antes de publicar el repositorio o compartir capturas de pantalla
- una cuenta demo de XM todavía se usa con el modo `live` del repositorio si se pretende ejecución real del broker contra la cuenta demo
- `data/news/rss_primary.json` y `data/news/manual_ops.json` pueden permanecer como `[]` hasta que tengas una fuente de titulares aprobada local; la autoverificación informará entonces una fuente saludable-vacía en lugar de una fuente faltante

## 7. Configuración YAML

Revisa estos archivos antes de ejecutar:

- `config/base.yaml`
- `config/backtest.yaml`
- `config/paper.yaml`
- `config/live.yaml`
- `config/news.yaml`
- `config/failover.yaml`

Como mínimo, confirma:

- `broker.symbol`
- `broker.timeframe`
- límites de `risk.*`
- `execution.bridge_inbound_dir`
- `execution.bridge_outbound_dir`
- `monitoring.logs_dir`
- `integrations.failover_policy_file`
- `config/control-center.yaml` si el control local del operador está habilitado
- deja `connectivity.gateway_enabled: false` a menos que intencionales ejecutar un gateway externo local

Para una primera ejecución local, mantén configuraciones conservadoras:

- solo un símbolo
- valores de riesgo predeterminados
- sin expansión manual de límites de spread o exposición

## 8. Ejecución de Backtest

Ejecuta primero las comprobaciones de arranque:

```powershell
.\scripts\run_self_check.ps1 --mode backtest
```

Luego ejecuta el backtest:

```powershell
.\scripts\run_backtest.ps1
```

Qué revisar después de la ejecución:

- archivos de informe generados bajo `reports\backtests\`
- exportación del registro de operaciones
- salida de la curva de equity
- cualquier resumen de razones de fallo

Esta es la ruta de ejecución inicial más segura porque no requiere interacción en vivo con MT5.

## 9. Ejecución de Paper Trading

Ejecuta la autoverificación:

```powershell
.\scripts\run_self_check.ps1 --mode paper
```

Luego inicia el modo paper:

```powershell
.\scripts\run_paper.ps1
```

El modo paper reutiliza el pipeline de decisiones en vivo pero no coloca órdenes de broker. Úsalo para confirmar:

- la salida de la estrategia parece razonable
- el comportamiento de la puerta de noticias es coherente
- los bloqueos de riesgo ocurren cuando se esperan
- los rellenos simulados y los registros se escriben correctamente

## 10. Ejecución del Modo Demo Live

Usa esto solo después de que el backtest y el modo paper se comporten según lo esperado.

Primero, confirma la conectividad de MT5:

```powershell
.\scripts\run_self_check.ps1 --mode live
```

La autoverificación de arranque ahora reporta directamente estos elementos orientados al operador:

- conectividad MT5
- estado de notificación de Telegram
- estado de control de Telegram
- disponibilidad de Codex
- estado del colector de noticias
- modo de failover
- detección de proceso de runtime duplicado
- salud de reconciliación
- salud del control local

Luego inicia el modo live:

```powershell
.\scripts\run_live.ps1
```

Aclaración importante:

- el modo `live` de este repositorio significa que el proceso de Python espera conectividad con MT5 y puede publicar decisiones de ejecución en vivo
- si tu cuenta de XM es una cuenta demo, todavía estás probando de forma segura en un entorno demo del broker aunque el modo del repositorio sea `live`

Antes de iniciar el modo live:

- MT5 ya debe estar abierto
- la cuenta demo de XM ya debe estar conectada
- el EA ya debe estar adjunto al gráfico correcto
- los directorios del puente ya deben ser escribibles

## 10A. Lanzamiento Supervisado de XM Demo

Para la primera sesión supervisada de XM demo, usa esta secuencia en lugar de lanzar el modo `live` y alejarte.

1. Ejecuta la autoverificación live:

```powershell
.\scripts\run_self_check.ps1 --mode live
```

2. Ejecuta el validador supervisado antes del lanzamiento:

```powershell
.\scripts\run_live_validation.ps1 -OperatorSummary
```

3. Inicia el coordinador live:

```powershell
.\scripts\run_live.ps1
```

4. Después de la primera barra live procesada, captura una línea base de reinicio:

```powershell
.\scripts\validate_restart_dedupe.ps1 -Action capture -OperatorSummary
```

5. Detén y reinicia el coordinador live antes de que cierre la siguiente barra.
6. Compara la línea base de reinicio:

```powershell
.\scripts\validate_restart_dedupe.ps1 -Action compare -OperatorSummary
```

7. Continúa la operación supervisada solo si `restart_dedupe_check` pasa.

## 11. Verificaciones de Registros y Dashboard

Después de cada ejecución, inspecciona:

- `logs\<mode>\audit_events.jsonl`
- `logs\<mode>\alerts.jsonl`
- `logs\<mode>\news_gate_audit.jsonl`
- `logs\<mode>\daily_summaries\`
- `logs\<mode>\dashboards\`
- `data\xm_bot.sqlite3`

Qué buscar:

- finalización de la autoverificación de arranque
- entrada de auditoría de carga de configuración
- creación de señal
- decisiones de riesgo
- razones de operaciones bloqueadas
- registros de intento y resultado de ejecución
- alertas de failover o puerta de noticias

Para el modo live específicamente, también confirma:

- archivos `state_*.json` frescos aparecen en la ubicación de salida del puente
- archivos `decision_*.json` aparecen en la ubicación de entrada del puente cuando se aprueban operaciones
- archivos `execution_*.json` son producidos por el EA después del manejo de decisiones

## 11A. Guía de Verificación de Registros

Durante la operación supervisada de XM demo, verifica lo siguiente:

- Continuidad del ID de decisión:
  - inspecciona la última marca de agua en `data\xm_bot.sqlite3`
  - confirma que el mismo `decision_id` aparece en el registro de decisión del puente cuando se enrutó una orden
  - confirma que el mismo `decision_id` aparece en `execution_*.json`, el almacenamiento de resultados de ejecución y el almacenamiento de reconciliación
- Supresión de duplicados:
  - después de un reinicio controlado en la misma barra, ejecuta `.\scripts\validate_demo_operation.ps1 --mode live --compare-baseline ...`
  - confirma que `restart_dedupe_check` pasa y no se registró ningún `execution_attempt` adicional para el mismo `decision_id`
- Bloqueos de noticias o decisiones de riesgo reducido:
  - inspecciona `logs\live\news_gate_audit.jsonl`
  - inspecciona `logs\live\audit_events.jsonl` para `news_gate`, `risk_decision` y `blocked_trade`
  - confirma que las razones de riesgo reducido o revisión requerida son explícitas y acotadas en el tiempo
  - confirma que la última cadena de análisis acotado es visible en `/status` o la exportación de estado de control local
- Comportamiento de failover:
  - inspecciona `logs\live\audit_events.jsonl` para `failover_event`
  - inspecciona `logs\live\alerts.jsonl` para la alerta de failover correspondiente
  - confirma que el modo de respaldo activo coincide con el comportamiento esperado de sin-nuevas-operaciones o revisión-requerida
- Resultados de reconciliación:
  - inspecciona las últimas filas de reconciliación de ejecución en `data\xm_bot.sqlite3`
  - confirma que el estado es `confirmed`, `mismatch` o `deferred`
  - trata resultados repetidos de `deferred` o `pending` como un incidente operativo

## 12. Solución de Problemas Comunes

### Conectividad MT5 no detectada

Verifica:

- MT5 está abierto
- la cuenta demo de XM está conectada
- `XM_MT5_PATH` coincide con el terminal instalado
- `.\scripts\run_self_check.ps1 --mode live` tiene éxito

### El EA está adjunto pero no aparecen archivos de estado

Verifica:

- el trading algorítmico está habilitado
- el EA compiló con éxito
- el símbolo y marco temporal del gráfico coinciden con la configuración
- el EA tiene permiso para escribir archivos
- el terminal fue reiniciado después de cambios en el EA si es necesario

### El modo live de Python se ejecuta pero reporta estado obsoleto o faltante

Verifica:

- `mql5/Files/outbound` está recibiendo archivos frescos
- Windows Defender u otra herramienta no está bloqueando archivos JSON
- el repositorio y los directorios del puente MT5 coinciden con las rutas configuradas
- el reloj del sistema es correcto

### Las órdenes se bloquean inmediatamente

Verifica:

- salida de la puerta de noticias
- límites de spread
- filtro de sesión
- guardas de drawdown y pérdida diaria
- presencia de archivo kill switch
- condiciones de `decision_id` duplicado de ejecuciones anteriores

### Las escrituras en SQLite o en el registro fallan

Verifica:

- permisos de carpeta
- espacio en disco
- si el repositorio está dentro de una carpeta restringida o bloqueada por sincronización

## Problemas Conocidos en Rutas de Windows

- Las rutas con espacios son compatibles, pero cítalas al ejecutar comandos manuales.
- `XM_MT5_PATH` debe apuntar al `terminal64.exe` real en la ubicación MT5 instalada.
- Evita mezclar barras inclinadas hacia adelante y hacia atrás en `.env` a menos que seas consistente.
- Evita rutas anidadas muy largas cuando sea posible.
- Si el repositorio está bajo `OneDrive`, Dropbox u otra carpeta sincronizada, los bloqueos de archivos pueden interferir con el puente.

## Notas de Reinicio del Terminal

Reinicia MT5 cuando ocurra cualquiera de los siguientes cambios:

- el código fuente del EA fue recompilado
- los directorios del puente cambiaron
- el inicio de sesión de la cuenta cambió
- el terminal dejó de actualizar cotizaciones
- se cambiaron los permisos de expertos

Después del reinicio:

1. vuelve a iniciar sesión en la cuenta demo de XM
2. vuelve a abrir el gráfico objetivo
3. vuelve a adjuntar el EA si es necesario
4. verifica que los archivos de estado se estén produciendo de nuevo

## Notas de Permisos de Archivos

Usa la misma cuenta de usuario de Windows para MT5 y PowerShell cuando sea posible. Esto evita problemas comunes donde:

- Python puede leer un directorio que MT5 no puede escribir
- MT5 escribe en una carpeta local del terminal que el repositorio no monitorea
- el antivirus o las características de seguridad de Windows bloquean la creación rápida de archivos JSON

Si es necesario, prueba el acceso al puente manualmente escribiendo un archivo pequeño en ambos directorios del puente desde PowerShell.

## Cómo Verificar la Conectividad MT5

Usa todo lo siguiente:

1. En MT5, confirma que las cotizaciones se están actualizando.
2. En MT5, confirma que la cuenta demo de XM está conectada.
3. Ejecuta:

```powershell
.\scripts\run_self_check.ps1 --mode live
```

4. Confirma que la autoverificación no reporta errores de sondeo del terminal MT5.
5. Confirma que archivos `state_*.json` frescos aparecen en el directorio de salida del puente.

## Lista de Verificación para la Primera Ejecución Segura

Usa este orden exacto:

1. ejecuta bootstrap
2. completa `.env`
3. revisa `config/base.yaml`, `config/news.yaml` y `config/failover.yaml`
4. verifica el inicio de sesión de MT5 en la cuenta demo de XM
5. compila y adjunta `XMBridgeEA.mq5`
6. confirma los permisos del directorio del puente
7. ejecuta `.\scripts\run_self_check.ps1 --mode backtest`
8. ejecuta `.\scripts\run_backtest.ps1`
9. ejecuta `.\scripts\run_self_check.ps1 --mode paper`
10. ejecuta `.\scripts\run_paper.ps1`
11. revisa registros e informes
12. ejecuta `.\scripts\run_self_check.ps1 --mode live`
13. solo entonces ejecuta `.\scripts\run_live.ps1`
14. para la primera sesión supervisada de XM demo, ejecuta el validador y la secuencia de deduplicación de reinicio de `docs/supervised-demo-checklist.md`

## Documentos Relacionados

- `docs/architecture.md`
- `docs/execution-rules.md`
- `docs/risk-policy.md`
- `docs/runbook.md`
- `docs/mt5_bridge.md`
- `docs/secrets-handling.md`
- `docs/github-backup.md`
- `docs/supervised-demo-checklist.md`
- `docs/local-command-center.md`
