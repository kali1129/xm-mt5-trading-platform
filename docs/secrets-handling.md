# Manejo de Secretos

## Alcance

Este repositorio está diseñado para ser seguro para la publicación privada en GitHub y la operación supervisada local. Las credenciales del broker, las credenciales del plano de control y los artefactos de runtime deben permanecer locales.

## Material Sensible

Trata lo siguiente como sensible incluso en un flujo de trabajo de repositorio privado:

- valores de inicio de sesión, contraseña y servidor del broker XM
- archivos `.env` y cualquier archivo env local alternativo
- tokens de control local, tokens de bot de Telegram y cualquier material de autenticación del operador acotado
- bases de datos de auditoría locales, registros de runtime, payloads del puente, exportaciones de reconciliación y salidas de informes
- capturas de pantalla o registros copiados que incluyan identificadores de cuenta, rutas locales o metadatos operativos

## Ubicaciones de Almacenamiento Aprobadas

Almacena los valores sensibles solo en archivos de entorno locales o almacenes secretos locales.

- Usa [`.env.example`](../.env.example) como plantilla de marcadores de posición.
- Cópialo a `.env` localmente y completa los valores reales allí.
- Mantén los archivos YAML controlados por entorno. No pegues credenciales del broker ni tokens en `config/*.yaml`.

## Archivos que Deben Permanecer Locales

No publiques ni confirmes estas clases de archivos:

- `.env` y cualquier variante `.env.*` excepto `.env.example`
- `data/*.sqlite*`, `data/control_center/**`, `data/llm_context_queue/**`, `data/demo_validation/**`
- `logs/**`
- `reports/**`
- `mql5/Files/inbound/**` y `mql5/Files/outbound/**`
- metadatos generados como `*.egg-info/`

## Flujo de Trabajo del Operador

Antes de un respaldo en GitHub o archivo manual:

1. Revisa [`.env.example`](../.env.example) y confirma que contiene solo marcadores de posición.
2. Confirma que `.env` permanece local y no se copia en otro archivo.
3. Inspecciona `data/`, `logs/`, `reports/` y `mql5/Files/` en busca de artefactos de runtime que deben permanecer locales.
4. Elimina o redacta cualquier fragmento de documentación que contenga una ruta absoluta específica del usuario.
5. Si alguna vez se confirmó material sensible anteriormente, límpialo del historial de Git antes de la publicación.

## Rotación y Respuesta

Si se expone un secreto:

1. Rota la contraseña de XM u otra credencial relevante inmediatamente.
2. Reemplaza los tokens de control local, los tokens de bot de Telegram o cualquier otra credencial de operador filtrada.
3. Invalida cualquier sesión en caché vinculada al valor filtrado.
4. Vuelve a ejecutar la autoverificación de arranque y confirma que la configuración local todavía se resuelve correctamente.
5. Limpia el historial de Git si la exposición llegó a un commit, stash o archivo de respaldo.

## Notas

- GitHub privado no es un sustituto de la gestión de secretos.
- La autoverificación de arranque ahora emite una advertencia de `publication_hygiene` cuando hay secretos locales o artefactos de runtime presentes en el árbol del repositorio.
