# Release Desktop (Tauri v2 + NSIS + Auto-Updater)

## 1. Gerar o par de chaves do Auto-Updater (Ed25519 / minisign)

Execute uma única vez na sua máquina:

```powershell
npx --yes @tauri-apps/cli@^2 signer generate -w "$HOME\.tauri\aiyori-hub.key"
```

Isso gera:
- **Chave privada:** `%USERPROFILE%\.tauri\aiyori-hub.key` (nunca commitar!)
- **Chave pública:** exibida no terminal (e salva em `aiyori-hub.key.pub`).

## 2. Configurar Secrets no GitHub

Em **Settings → Secrets and variables → Actions → New repository secret**, cadastre:

| Secret | Valor |
| --- | --- |
| `TAURI_SIGNING_PRIVATE_KEY` | Conteúdo completo de `aiyori-hub.key` |
| `TAURI_SIGNING_PRIVATE_KEY_PASSWORD` | Senha definida ao gerar a chave (vazio se sem senha) |
| `TAURI_UPDATER_PUBKEY` | *(opcional)* Conteúdo de `aiyori-hub.key.pub` para injetar em `plugins.updater.pubkey` no CI |

Também é recomendado colar a chave pública definitiva em `src-tauri/tauri.conf.json` em `plugins.updater.pubkey`. Enquanto estiver vazia (builds locais de desenvolvimento), o instalador NSIS compila normalmente e o verificador de atualizações falha de forma silenciosa/segura sem travar o app.

## 3. Build local (sem assinatura)

```powershell
venv\Scripts\python.exe tools\build_sidecar.py
npx --yes @tauri-apps/cli@^2 build --bundles nsis
```

O instalador sem necessidade de administrador (`installMode: "currentUser"`) será gerado em:
`src-tauri\target\release\bundle\nsis\`

## 4. Publicar uma release pelo GitHub Actions

1. Atualize a versão em `hub/__init__.py`, `src-tauri/Cargo.toml` e `src-tauri/tauri.conf.json`.
2. Crie e envie a tag:
   ```powershell
   git tag v1.0.1
   git push origin v1.0.1
   ```
3. O workflow `.github/workflows/release.yml` executará os testes, gerará o sidecar `--onedir`, compilará o instalador NSIS, assinará o updater (se `TAURI_SIGNING_PRIVATE_KEY` estiver configurado), criará `latest.json` + `SHA256SUMS.txt` e abrirá um **Draft Release** para revisão antes de publicar.
