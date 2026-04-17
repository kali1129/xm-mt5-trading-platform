# Secrets Handling

## Scope

This repository is intended to be safe for private GitHub publication and local supervised operation. Broker credentials, control-plane credentials, and runtime artifacts must stay local.

## Sensitive Material

Treat the following as sensitive even in a private repository workflow:

- XM broker login, password, and server values
- `.env` files and any alternate local env files
- local control tokens, Telegram bot tokens, and any bounded operator auth material
- local audit databases, runtime logs, bridge payloads, reconciliation exports, and report outputs
- screenshots or copied logs that include account identifiers, local paths, or operational metadata

## Approved Storage Locations

Store sensitive values only in local environment files or local secret stores.

- Use [`.env.example`](../.env.example) as the placeholder template.
- Copy it to `.env` locally and populate the real values there.
- Keep YAML files environment-driven. Do not paste broker credentials or tokens into `config/*.yaml`.

## Files That Must Stay Local

Do not publish or commit these classes of files:

- `.env` and any `.env.*` variant except `.env.example`
- `data/*.sqlite*`, `data/control_center/**`, `data/llm_context_queue/**`, `data/demo_validation/**`
- `logs/**`
- `reports/**`
- `mql5/Files/inbound/**` and `mql5/Files/outbound/**`
- generated metadata such as `*.egg-info/`

## Operator Workflow

Before a GitHub backup or manual archive:

1. Review [`.env.example`](../.env.example) and confirm it contains placeholders only.
2. Confirm `.env` remains local and is not copied into another file.
3. Inspect `data/`, `logs/`, `reports/`, and `mql5/Files/` for runtime artifacts that should stay local.
4. Remove or redact any documentation snippet that contains a user-specific absolute path.
5. If sensitive material was ever committed previously, clean it from Git history before publication.

## Rotation And Response

If a secret is exposed:

1. Rotate the XM password or relevant credential immediately.
2. Replace local control tokens, Telegram bot tokens, or any other leaked operator credentials.
3. Invalidate any cached session tied to the leaked value.
4. Re-run the startup self-check and confirm the local configuration still resolves correctly.
5. Clean Git history if the exposure reached a commit, stash, or backup archive.

## Notes

- Private GitHub is not a substitute for secret management.
- The startup self-check now emits a `publication_hygiene` warning when local secret or runtime artifacts are present in the repository tree.
