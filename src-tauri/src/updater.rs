//! Safe auto-updater wrapper for GitHub Releases (`tauri-plugin-updater`).

use tauri::AppHandle;
use tauri_plugin_updater::UpdaterExt;

/// Returns `true` only when a real Ed25519/minisign public key is configured.
pub fn is_pubkey_configured(raw: &str) -> bool {
    let trimmed = raw.trim();
    if trimmed.is_empty() {
        return false;
    }
    let upper = trimmed.to_ascii_uppercase();
    if upper.starts_with("REPLACE_") || upper.starts_with("YOUR_") || upper.contains("PLACEHOLDER") {
        return false;
    }
    true
}

fn configured_pubkey(app: &AppHandle) -> Option<String> {
    let cfg = app.config().plugins.0.get("updater")?;
    let key = cfg.get("pubkey")?.as_str()?.trim();
    if is_pubkey_configured(key) {
        Some(key.to_string())
    } else {
        None
    }
}

/// Checks for updates asynchronously, failing cleanly/silently if unconfigured or offline.
pub fn check_for_updates_async(app: AppHandle) {
    if configured_pubkey(&app).is_none() {
        eprintln!("AIYORI_UPDATER_SKIPPED pubkey not configured (dev/unsigned build).");
        return;
    }

    tauri::async_runtime::spawn(async move {
        let updater = match app.updater_builder().build() {
            Ok(u) => u,
            Err(err) => {
                eprintln!("AIYORI_UPDATER_INIT_ERROR {err}");
                return;
            }
        };

        match updater.check().await {
            Ok(Some(update)) => {
                eprintln!(
                    "AIYORI_UPDATER_AVAILABLE version={} current={}",
                    update.version, update.current_version
                );
            }
            Ok(None) => {
                eprintln!("AIYORI_UPDATER_UP_TO_DATE");
            }
            Err(err) => {
                eprintln!("AIYORI_UPDATER_CHECK_ERROR {err}");
            }
        }
    });
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn validates_updater_pubkey_placeholder_safely() {
        assert!(!is_pubkey_configured(""));
        assert!(!is_pubkey_configured("   "));
        assert!(!is_pubkey_configured("REPLACE_WITH_PUBKEY"));
        assert!(!is_pubkey_configured("YOUR_PUBLIC_KEY_HERE"));
        assert!(!is_pubkey_configured("placeholder-key"));
        assert!(is_pubkey_configured("dW50cnVzdGVkIGNvbW1lbnQ6IG1pbmlzaWduIHB1YmxpYyBrZXkK"));
    }
}
