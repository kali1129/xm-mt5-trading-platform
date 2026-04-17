# Guía de Respaldo en GitHub

## Propósito

Usa GitHub como el respaldo principal de código para este repositorio. Mantén `main` como la rama protegida principal, crea etiquetas de respaldo con marca de tiempo para puntos de recuperación repetibles y crea una rama de respaldo opcional para hitos importantes.

## Estrategia de Respaldo

1. Mantén `main` como la rama de trabajo y recuperación principal.
2. Protege `main` en GitHub con al menos:
   - requisitos de revisión de pull request
   - comprobaciones de CI requeridas
   - fuerza de push deshabilitada
   - eliminación deshabilitada
3. Crea una etiqueta de respaldo anotada con marca de tiempo antes de hitos importantes, lanzamientos supervisados de demo o refactorizaciones arriesgadas.
4. Opcionalmente crea una rama de respaldo para hitos más grandes donde quieras un objetivo de restauración basado en ramas fácil.
5. Nunca confirmes `.env`, credenciales del broker, tokens, datos de sesión, bases de datos de runtime, registros o artefactos del puente MT5.

## Lista de Verificación Pre-Push

1. Confirma que [`.env.example`](../.env.example) contiene solo marcadores de posición.
2. Confirma que `.env` existe solo localmente y está excluido por `.gitignore`.
3. Confirma que no se agregaron credenciales del broker, tokens de API, URLs de webhook, archivos de sesión o identificadores de cuenta a `config/`, `docs/`, `scripts/` o `tests/`.
4. Confirma que las salidas de runtime bajo `data/`, `logs/`, `reports/` y `mql5/Files/` están excluidas.
5. Confirma que los metadatos generados como `*.egg-info/`, cachés y entornos virtuales locales están excluidos.
6. Revisa los docs para rutas genéricas solamente. Reemplaza cualquier ejemplo específico del usuario `C:\Users\...` antes de la publicación.
7. Ejecuta la autoverificación de demo y confirma que no hay errores.
8. Ejecuta la suite de pruebas y confirma que pasa.
9. Confirma que el árbol de trabajo está limpio antes de etiquetar o empujar.
10. Si el repositorio ya tenía historial de Git, verifica que no se confirmaron archivos sensibles previamente. Si lo fueron, limpia el historial antes de empujar.

## Comandos de Validación Recomendados

```powershell
python .\scripts\run_self_check.py --mode demo --json
python -m pytest -q
git status --short --ignored
git check-ignore -v .env data\xm_bot.sqlite3 logs\demo\audit_events.jsonl reports\backtests\eurusd_m5\summary.json mql5\Files\inbound\control_flags.txt
```

## Crear una Instantánea de Respaldo

Python:

```powershell
python .\scripts\create_backup_tag.py --label pre-demo
python .\scripts\create_backup_tag.py --label milestone-a --create-branch
python .\scripts\create_backup_tag.py --label release-candidate --create-branch --push --run-tests
```

PowerShell:

```powershell
.\scripts\create_backup_tag.ps1 -Label pre-demo
.\scripts\create_backup_tag.ps1 -Label milestone-a -CreateBranch
.\scripts\create_backup_tag.ps1 -Label release-candidate -CreateBranch -Push -RunTests
```

Vista previa de ejecución en seco:

```powershell
python .\scripts\create_backup_tag.py --label smoke --dry-run
python .\scripts\create_backup_tag.py --label smoke --dry-run --allow-dirty
```

Formato de etiqueta:

- `backup-YYYYMMDDTHHMMSSZ`
- `backup-YYYYMMDDTHHMMSSZ-label`

Formato de rama opcional:

- `backup/YYYYMMDDTHHMMSSZ`
- `backup/YYYYMMDDTHHMMSSZ-label`

## Publicación Privada en GitHub

Usa exactamente los marcadores de posición que se muestran a continuación:

- `<GITHUB_OWNER>`
- `<REPO_NAME>`
- `<LOCAL_REPO_PATH>`

Flujo preferido con GitHub CLI:

```powershell
gh repo create <GITHUB_OWNER>/<REPO_NAME> --private --source <LOCAL_REPO_PATH> --remote origin --push
```

Importante:

- No inicialices el repositorio remoto con un README, licencia o `.gitignore` al empujar un repositorio local existente.
- Mantén el repositorio de destino privado.
- Ejecuta el comando desde la raíz del repositorio local o pasa la ruta local completa.

## Flujo de Publicación Idempotente

Si `origin` aún no existe:

```powershell
cd <LOCAL_REPO_PATH>
git status
git remote -v
gh auth login
gh repo create <GITHUB_OWNER>/<REPO_NAME> --private --source <LOCAL_REPO_PATH> --remote origin --push
```

Si `origin` ya existe y solo está pendiente el push:

```powershell
cd <LOCAL_REPO_PATH>
git remote -v
git push -u origin main
git push --tags
```

Si `origin` existe pero apunta al repositorio equivocado:

```powershell
cd <LOCAL_REPO_PATH>
git remote set-url origin https://github.com/<GITHUB_OWNER>/<REPO_NAME>.git
git push -u origin main
git push --tags
```

Si GitHub CLI no está instalado:

```powershell
winget install --id GitHub.cli -e
gh auth login
```

## Pasos de Verificación

```powershell
cd <LOCAL_REPO_PATH>
git status
git remote -v
git branch -vv
git ls-remote origin
git tag --sort=-creatordate | Select-Object -First 10
```

Resultado esperado:

- `git status` muestra un árbol de trabajo limpio
- `git remote -v` muestra `origin`
- `git branch -vv` muestra `main`
- `git ls-remote origin` devuelve referencias remotas sin errores de autenticación o URL
- las etiquetas de respaldo recientes son visibles localmente y remotamente después del push

## Guía de Restauración

Restaurar la rama `main` más reciente:

```powershell
git clone https://github.com/<GITHUB_OWNER>/<REPO_NAME>.git
cd <REPO_NAME>
git checkout main
```

Restaurar una etiqueta de respaldo:

```powershell
git fetch --tags
git checkout tags/<BACKUP_TAG>
```

Restaurar desde una etiqueta de respaldo en una nueva rama:

```powershell
git fetch --tags
git checkout -b restore/<BACKUP_TAG> tags/<BACKUP_TAG>
```

Restaurar una rama de respaldo:

```powershell
git fetch origin
git checkout -b restore/<BACKUP_BRANCH> origin/<BACKUP_BRANCH>
```

## Lista de Verificación de Lanzamiento Seguro

1. `main` está limpio y actualizado.
2. CI está pasando o la última validación local está en verde.
3. No hay `.env`, secretos, credenciales del broker ni artefactos de runtime en el staging.
4. La etiqueta de respaldo está creada y opcionalmente empujada.
5. El operador puede restaurar desde `main`, una etiqueta o una rama de respaldo.
6. El repositorio de GitHub de destino es privado.

## Si Se Rastrearon Archivos Sensibles Previamente

Eliminar un archivo del árbol de trabajo no es suficiente. Elimínalo del índice de Git y limpia el historial antes de la publicación.

Pasos sugeridos para el operador:

1. Deja de rastrear el archivo o directorio desde Git.
2. Rota la credencial de XM u otra credencial relevante inmediatamente.
3. Reescribe el historial si el secreto llegó a un commit.
4. Fuerza el push solo después de confirmar que el historial limpiado es correcto.

## Áreas de Enfoque de Revisión

- [README.md](../README.md)
- [docs/deployment.md](deployment.md)
- [docs/secrets-handling.md](secrets-handling.md)
- [config/base.yaml](../config/base.yaml)
- [config/control-center.yaml](../config/control-center.yaml)
