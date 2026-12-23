//! Desktop shell helpers: strict external URL validation, default browser opener, and WebView2 hardening.

use tauri::{AppHandle, Webview};
use tauri_plugin_opener::OpenerExt;
use url::Url;

const MAX_EXTERNAL_URL_LEN: usize = 2048;

/// Validates that `raw` is strictly an external `http://` or `https://` URL.
/// Rejects empty strings, oversized URLs, non-HTTP(S) schemes, and local/loopback hosts.
pub fn validate_external_url(raw: &str) -> Result<Url, String> {
    let trimmed = raw.trim();
    if trimmed.is_empty() {
        return Err("External URL cannot be empty.".to_string());
    }
    if trimmed.len() > MAX_EXTERNAL_URL_LEN {
        return Err("External URL is too long.".to_string());
    }

    let url = Url::parse(trimmed).map_err(|err| format!("Invalid external URL: {err}"))?;
    if !matches!(url.scheme(), "http" | "https") {
        return Err("Only http:// and https:// external URLs are allowed.".to_string());
    }

    let Some(host) = url.host_str() else {
        return Err("External URL must include a host.".to_string());
    };
    let host_lower = host.to_ascii_lowercase();
    if matches!(
        host_lower.as_str(),
        "127.0.0.1" | "localhost" | "[::1]" | "::1" | "0.0.0.0" | "tauri.localhost"
    ) || crate::updater::is_loopback_origin(&url)
    {
        return Err("Local and loopback URLs are not treated as external.".to_string());
    }

    Ok(url)
}

/// Opens a validated external `http://`/`https://` URL in the OS default browser.
#[tauri::command]
pub fn open_external_url(
    app: AppHandle,
    webview: Webview,
    url: String,
) -> Result<(), String> {
    crate::updater::ensure_loopback_caller(&webview)?;
    let parsed = validate_external_url(&url)?;
    app.opener()
        .open_url(parsed.as_str(), None::<&str>)
        .map_err(|err| format!("Failed to open external URL: {err}"))
}

/// Configures native desktop WebView2 flags without disabling editable-field context menus.
pub fn configure_desktop_webview(window: &tauri::WebviewWindow) {
    #[cfg(windows)]
    {
        let _ = window.with_webview(|wv| unsafe {
            if let Ok(core) = wv.controller().CoreWebView2() {
                if let Ok(settings) = core.Settings() {
                    let _ = settings.SetIsStatusBarEnabled(false);
                    #[cfg(not(debug_assertions))]
                    {
                        let _ = settings.SetAreDevToolsEnabled(false);
                    }
                }
            }
        });
    }
    #[cfg(not(windows))]
    {
        let _ = window;
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn accepts_valid_external_http_and_https_urls() {
        let allowed = [
            "https://github.com/lecheyes/Aiyori-Hub/releases/latest",
            "https://anilist.co/anime/1",
            "http://example.com/docs",
            "  https://www.themoviedb.org/movie/550  ",
        ];
        for raw in allowed {
            assert!(validate_external_url(raw).is_ok(), "expected valid URL: {raw}");
        }
    }

    #[test]
    fn rejects_non_http_empty_oversized_and_local_urls() {
        let long_url = format!("https://example.com/{}", "a".repeat(MAX_EXTERNAL_URL_LEN + 1));
        let denied = [
            "",
            "   ",
            "file:///C:/Windows/win.ini",
            "javascript:alert(1)",
            "cmd://calc",
            "mailto:a@b.com",
            "data:text/html,hi",
            "http://127.0.0.1:18770/",
            "http://localhost:18770/",
            "http://[::1]:18770/",
            "http://0.0.0.0:18770/",
            "https://tauri.localhost/",
            "tauri://localhost",
            "https://localhost:8443/path",
            "http://LOCALHOST/path",
            long_url.as_str(),
        ];
        for raw in denied {
            assert!(validate_external_url(raw).is_err(), "expected rejection for URL: {raw}");
        }
    }
}
