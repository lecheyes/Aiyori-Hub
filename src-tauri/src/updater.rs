//! Safe auto-updater wrapper for GitHub Releases (`tauri-plugin-updater`).

use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::Arc;
use std::time::Duration;

use serde::Serialize;
use tauri::{AppHandle, Emitter, Manager, State, Webview};
use tauri_plugin_updater::UpdaterExt;
use url::Url;

use crate::sidecar::SidecarManager;
use crate::AppState;

pub const UPDATE_PROGRESS_EVENT: &str = "aiyori-update-progress";
pub const MANUAL_RELEASES_URL: &str = "https://github.com/lecheyes/Aiyori-Hub/releases/latest";
const INDETERMINATE_EMIT_STEP_BYTES: u64 = 262_144;

#[derive(Debug, Clone, Serialize, PartialEq, Eq)]
#[serde(rename_all = "camelCase")]
pub struct UpdateCheckResult {
    pub available: bool,
    pub current_version: String,
    pub version: Option<String>,
    pub notes: Option<String>,
    pub pub_date: Option<String>,
    pub url: String,
}

#[derive(Debug, Clone, Serialize, PartialEq, Eq)]
#[serde(rename_all = "camelCase")]
pub struct UpdateProgress {
    pub stage: String,
    pub downloaded: u64,
    pub total: Option<u64>,
    pub percent: Option<u8>,
    pub message: Option<String>,
}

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

/// Defense-in-depth check: only allow updater IPC from the local Tauri shell or loopback HTTP.
pub fn is_loopback_origin(url: &Url) -> bool {
    let scheme = url.scheme();
    if scheme == "tauri" {
        return true;
    }
    if (scheme == "http" || scheme == "https") && url.host_str() == Some("tauri.localhost") {
        return true;
    }
    if scheme == "http" {
        return matches!(
            url.host_str(),
            Some("127.0.0.1") | Some("localhost") | Some("[::1]") | Some("::1")
        );
    }
    false
}

/// Computes integer download percentage clamped to `0..=100`, or `None` when total is unknown/zero.
pub fn compute_download_percent(downloaded: u64, total: Option<u64>) -> Option<u8> {
    let total = total?;
    if total == 0 {
        return None;
    }
    let pct = downloaded.saturating_mul(100) / total;
    Some(pct.min(100) as u8)
}

/// Marks the shell as quitting and stops the managed Python sidecar before installer handoff.
pub fn prepare_for_installer_exit(quitting: &AtomicBool, sidecar: &SidecarManager) {
    quitting.store(true, Ordering::SeqCst);
    sidecar.shutdown();
}

struct UpdateLockGuard {
    flag: Arc<AtomicBool>,
    disarm: bool,
}

impl UpdateLockGuard {
    fn try_acquire(flag: &Arc<AtomicBool>) -> Option<Self> {
        flag.compare_exchange(false, true, Ordering::SeqCst, Ordering::SeqCst)
            .ok()
            .map(|_| Self {
                flag: Arc::clone(flag),
                disarm: false,
            })
    }

    #[cfg(not(windows))]
    fn disarm(&mut self) {
        self.disarm = true;
    }
}

impl Drop for UpdateLockGuard {
    fn drop(&mut self) {
        if !self.disarm {
            self.flag.store(false, Ordering::SeqCst);
        }
    }
}

pub(crate) fn ensure_loopback_caller(webview: &Webview) -> Result<(), String> {
    let url = webview
        .url()
        .map_err(|err| format!("Unable to verify caller origin: {err}"))?;
    if !is_loopback_origin(&url) {
        return Err("Updater IPC is restricted to localhost.".to_string());
    }
    Ok(())
}

fn emit_progress(
    app: &AppHandle,
    stage: &str,
    downloaded: u64,
    total: Option<u64>,
    percent: Option<u8>,
    message: Option<String>,
) {
    let _ = app.emit(
        UPDATE_PROGRESS_EVENT,
        UpdateProgress {
            stage: stage.to_string(),
            downloaded,
            total,
            percent,
            message,
        },
    );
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

/// Checks GitHub Releases metadata via `tauri-plugin-updater` from the Settings UI.
#[tauri::command]
pub async fn check_app_update(
    app: AppHandle,
    webview: Webview,
) -> Result<UpdateCheckResult, String> {
    ensure_loopback_caller(&webview)?;
    let current_version = app.package_info().version.to_string();
    if configured_pubkey(&app).is_none() {
        return Err("Updater public key is not configured.".to_string());
    }

    let updater = app
        .updater_builder()
        .build()
        .map_err(|err| format!("Failed to initialize updater: {err}"))?;

    match updater.check().await {
        Ok(Some(update)) => Ok(UpdateCheckResult {
            available: true,
            current_version,
            version: Some(update.version.clone()),
            notes: update.body.clone(),
            pub_date: update.date.map(|d| d.to_string()),
            url: MANUAL_RELEASES_URL.to_string(),
        }),
        Ok(None) => Ok(UpdateCheckResult {
            available: false,
            current_version,
            version: None,
            notes: None,
            pub_date: None,
            url: MANUAL_RELEASES_URL.to_string(),
        }),
        Err(err) => Err(err.to_string()),
    }
}

/// Downloads, verifies signature, shuts down the Python sidecar only when ready to install,
/// and invokes the Windows NSIS updater installer.
#[tauri::command]
pub async fn install_app_update(
    app: AppHandle,
    webview: Webview,
    state: State<'_, AppState>,
) -> Result<(), String> {
    ensure_loopback_caller(&webview)?;
    if configured_pubkey(&app).is_none() {
        let msg = "Updater public key is not configured.".to_string();
        emit_progress(&app, "error", 0, None, None, Some(msg.clone()));
        return Err(msg);
    }

    let mut _guard = UpdateLockGuard::try_acquire(&state.updating)
        .ok_or_else(|| "An update is already in progress.".to_string())?;

    let hook_quitting = Arc::clone(&state.quitting);
    let hook_sidecar = Arc::clone(&state.sidecar);
    let updater = app
        .updater_builder()
        .on_before_exit(move || {
            prepare_for_installer_exit(&hook_quitting, &hook_sidecar);
        })
        .build()
        .map_err(|err| {
            let msg = format!("Failed to initialize updater: {err}");
            emit_progress(&app, "error", 0, None, None, Some(msg.clone()));
            msg
        })?;

    emit_progress(&app, "checking", 0, None, None, None);

    let update = match updater.check().await {
        Ok(Some(u)) => u,
        Ok(None) => {
            let msg = "No update available.".to_string();
            emit_progress(&app, "error", 0, None, None, Some(msg.clone()));
            return Err(msg);
        }
        Err(err) => {
            let msg = err.to_string();
            emit_progress(&app, "error", 0, None, None, Some(msg.clone()));
            return Err(msg);
        }
    };

    emit_progress(&app, "downloading", 0, None, Some(0), None);

    let app_for_chunk = app.clone();
    let app_for_finish = app.clone();
    let downloaded_shared = Arc::new(AtomicU64::new(0));
    let total_shared = Arc::new(AtomicU64::new(0));
    let chunk_downloaded = Arc::clone(&downloaded_shared);
    let chunk_total = Arc::clone(&total_shared);
    let finish_downloaded = Arc::clone(&downloaded_shared);
    let finish_total = Arc::clone(&total_shared);
    let mut last_pct: Option<u8> = Some(0);
    let mut last_bytes: u64 = 0;

    let downloaded_bytes = match update
        .download(
            move |chunk_length, content_length| {
                let downloaded = chunk_downloaded
                    .fetch_add(chunk_length as u64, Ordering::SeqCst)
                    .saturating_add(chunk_length as u64);
                if let Some(len) = content_length {
                    chunk_total.store(len, Ordering::SeqCst);
                }
                let pct = compute_download_percent(downloaded, content_length);
                let should_emit = match pct {
                    Some(_) => pct != last_pct,
                    None => downloaded.saturating_sub(last_bytes) >= INDETERMINATE_EMIT_STEP_BYTES,
                };
                if should_emit {
                    last_pct = pct;
                    last_bytes = downloaded;
                    emit_progress(
                        &app_for_chunk,
                        "downloading",
                        downloaded,
                        content_length,
                        pct,
                        None,
                    );
                }
            },
            move || {
                let dl = finish_downloaded.load(Ordering::SeqCst);
                let tot = finish_total.load(Ordering::SeqCst);
                let total_opt = if tot > 0 { Some(tot) } else { None };
                emit_progress(&app_for_finish, "verifying", dl, total_opt, Some(100), None);
            },
        )
        .await
    {
        Ok(bytes) => bytes,
        Err(err) => {
            let msg = err.to_string();
            let dl = downloaded_shared.load(Ordering::SeqCst);
            let tot = total_shared.load(Ordering::SeqCst);
            let total_opt = if tot > 0 { Some(tot) } else { None };
            emit_progress(&app, "error", dl, total_opt, None, Some(msg.clone()));
            return Err(msg);
        }
    };

    let total_bytes = downloaded_bytes.len() as u64;
    emit_progress(
        &app,
        "installing",
        total_bytes,
        Some(total_bytes),
        Some(100),
        None,
    );

    // Give WebView2 a brief beat to render the "Installing & restarting" state before NSIS takes over.
    let _ = tauri::async_runtime::spawn_blocking(|| {
        std::thread::sleep(Duration::from_millis(180));
    })
    .await;

    let install_result = tauri::async_runtime::spawn_blocking(move || update.install(&downloaded_bytes))
        .await
        .map_err(|err| format!("Installer task failed: {err}"))?;

    if let Err(err) = install_result {
        let msg = err.to_string();
        emit_progress(&app, "error", total_bytes, Some(total_bytes), None, Some(msg.clone()));
        return Err(msg);
    }

    #[cfg(not(windows))]
    {
        _guard.disarm();
        prepare_for_installer_exit(&state.quitting, &state.sidecar);
        app.restart();
    }

    #[cfg(windows)]
    Ok(())
}

/// Script que mostra `message` na janela: o toast do Hub, ou `alert` fora dele (splash).
pub fn notice_script(message: &str) -> String {
    let text = serde_json::to_string(message).unwrap_or_else(|_| "\"\"".to_string());
    format!(
        "(function(m){{var h=window.AiyoriHub;if(h&&h.toast){{h.toast(m,'bad');}}else{{window.alert(m);}}}})({text});"
    )
}

/// Traz a janela à frente e avisa; `eval` só enfileira o script, sem travar a thread principal.
fn notify_failure(app: &AppHandle, message: &str) {
    crate::tray::focus_main_window(app);
    if let Some(window) = app.get_webview_window("main") {
        let _ = window.eval(&notice_script(message));
    }
}

/// Checagem pedida pelo menu da bandeja: falhas aparecem para o usuário, além do log.
pub fn check_for_updates_async(app: AppHandle, error_message: &'static str) {
    if configured_pubkey(&app).is_none() {
        eprintln!("AIYORI_UPDATER_SKIPPED pubkey not configured (dev/unsigned build).");
        notify_failure(&app, error_message);
        return;
    }

    tauri::async_runtime::spawn(async move {
        let updater = match app.updater_builder().build() {
            Ok(u) => u,
            Err(err) => {
                eprintln!("AIYORI_UPDATER_INIT_ERROR {err}");
                notify_failure(&app, error_message);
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
                notify_failure(&app, error_message);
            }
        }
    });
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::path::PathBuf;

    #[test]
    fn update_failure_notice_escapes_the_message() {
        let script = notice_script("linha \"um\"\n'); alert(1); ('");
        assert!(script.contains(r#"("linha \"um\"\n'); alert(1); ('");"#), "{script}");
        assert!(script.contains("h.toast(m,'bad')"));
    }

    #[test]
    fn validates_updater_pubkey_placeholder_safely() {
        assert!(!is_pubkey_configured(""));
        assert!(!is_pubkey_configured("   "));
        assert!(!is_pubkey_configured("REPLACE_WITH_PUBKEY"));
        assert!(!is_pubkey_configured("YOUR_PUBLIC_KEY_HERE"));
        assert!(!is_pubkey_configured("placeholder-key"));
        assert!(is_pubkey_configured("dW50cnVzdGVkIGNvbW1lbnQ6IG1pbmlzaWduIHB1YmxpYyBrZXkK"));
    }

    #[test]
    fn restricts_updater_ipc_to_loopback_and_tauri_origins() {
        let allowed = [
            "http://127.0.0.1:18770/",
            "http://127.0.0.1:54321/#/settings",
            "http://localhost:18770/",
            "http://[::1]:18770/",
            "tauri://localhost",
            "http://tauri.localhost/",
        ];
        for raw in allowed {
            let url = Url::parse(raw).expect("valid allowed url");
            assert!(is_loopback_origin(&url), "expected loopback origin for {raw}");
        }

        let denied = [
            "http://192.168.1.50:18770/",
            "http://10.0.0.2:18770/",
            "https://evil.example/",
            "http://127.0.0.1.evil.com/",
            "https://127.0.0.1:18770/",
        ];
        for raw in denied {
            let url = Url::parse(raw).expect("valid denied url");
            assert!(!is_loopback_origin(&url), "expected rejection for {raw}");
        }
    }

    #[test]
    fn computes_download_percentage_safely() {
        assert_eq!(compute_download_percent(0, None), None);
        assert_eq!(compute_download_percent(1024, Some(0)), None);
        assert_eq!(compute_download_percent(0, Some(100)), Some(0));
        assert_eq!(compute_download_percent(42, Some(100)), Some(42));
        assert_eq!(compute_download_percent(100, Some(100)), Some(100));
        assert_eq!(compute_download_percent(250, Some(100)), Some(100));
    }

    #[test]
    fn prepare_for_installer_exit_sets_quitting_and_shuts_down_sidecar() {
        let quitting = AtomicBool::new(false);
        let sidecar = SidecarManager::new(18770, PathBuf::from("data"));
        assert!(!quitting.load(Ordering::SeqCst));
        assert!(!sidecar.is_shutdown_done());

        prepare_for_installer_exit(&quitting, &sidecar);

        assert!(quitting.load(Ordering::SeqCst));
        assert!(sidecar.is_shutdown_done());
    }

    #[test]
    fn update_lock_guard_prevents_concurrent_updates_and_releases_on_drop() {
        let flag = Arc::new(AtomicBool::new(false));
        {
            let first = UpdateLockGuard::try_acquire(&flag);
            assert!(first.is_some());
            assert!(UpdateLockGuard::try_acquire(&flag).is_none());
        }
        assert!(!flag.load(Ordering::SeqCst));
        assert!(UpdateLockGuard::try_acquire(&flag).is_some());
    }
}
