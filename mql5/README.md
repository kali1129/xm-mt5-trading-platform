# Puente MQL5

Esta carpeta contiene Expert Advisors de MetaTrader 5 y archivos de inclusión para el puente local de Python.

`XMBridgeEA.mq5` es el puente en vivo preferido. Publica instantáneas de estado, consume JSON de decisión acotado, valida restricciones de ejecución relacionadas con el contrato y el riesgo, y luego envía órdenes a través del terminal.

## Archivos

- `Experts/XMBridgeEA.mq5`: EA de puente de estado y decisión JSON
- `Experts/XMTerminalBridge.mq5`: EA watchdog legacy del andamiaje inicial
- `Include/bridge_common.mqh`: ayudantes de contrato de puente, ayudantes JSON y ayudantes de validación de ejecución
- `Include/BridgeTypes.mqh`: archivo de ayudantes legacy utilizado por el andamiaje watchdog
- `Files/inbound/control_flags.txt`: escrito por Python
- `Files/outbound/terminal_status.txt`: escrito por MT5
