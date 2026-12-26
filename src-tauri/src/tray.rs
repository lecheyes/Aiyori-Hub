//! Native Tauri v2 system tray icon and 4-language localized menu matching `hub/tray.py`.

use std::sync::Arc;
use std::thread;

use tauri::menu::{MenuBuilder, MenuItemBuilder, PredefinedMenuItem};
use tauri::tray::{MouseButton, MouseButtonState, TrayIconBuilder, TrayIconEvent};
use tauri::{App, AppHandle, Manager};
use tauri_plugin_clipboard_manager::ClipboardExt;
use tauri_plugin_opener::OpenerExt;

use crate::sidecar::{self, SidecarManager};
use crate::updater;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct TrayStrings {
    pub tooltip: &'static str,
    pub open_app: &'static str,
    pub open_browser: &'static str,
    pub copy_lan: &'static str,
    pub open_logs: &'static str,
    pub check_updates: &'static str,
    pub quit: &'static str,
    pub starting_label: &'static str,
    pub error_title: &'static str,
    pub error_hint: &'static str,
    pub crash_title: &'static str,
    pub update_error: &'static str,
}

pub fn normalize_lang(raw: &str) -> &'static str {
    let code = raw.trim().to_ascii_lowercase().replace('_', "-");
    if code.starts_with("en") {
        "en"
    } else if code.starts_with("es") {
        "es"
    } else if code.starts_with("ja") {
        "ja"
    } else {
        "pt-BR"
    }
}

pub fn tray_strings(lang: &str) -> TrayStrings {
    match normalize_lang(lang) {
        "en" => TrayStrings {
            tooltip: "Aiyori Hub",
            open_app: "Open Aiyori Hub",
            open_browser: "Open in browser",
            copy_lan: "Copy LAN link (Mobile)",
            open_logs: "Open logs folder",
            check_updates: "Check for updates",
            quit: "Quit",
            starting_label: "Starting local server…",
            error_title: "Could not start Aiyori Hub",
            error_hint: "Check the logs folder via the tray icon for details.",
            crash_title: "Aiyori Hub's local server stopped",
            update_error: "Could not check for updates. Check your connection and try again.",
        },
        "es" => TrayStrings {
            tooltip: "Aiyori Hub",
            open_app: "Abrir Aiyori Hub",
            open_browser: "Abrir en el navegador",
            copy_lan: "Copiar enlace LAN (Móvil)",
            open_logs: "Abrir carpeta de registros",
            check_updates: "Buscar actualizaciones",
            quit: "Salir",
            starting_label: "Iniciando servidor local…",
            error_title: "No se pudo iniciar Aiyori Hub",
            error_hint: "Consulta la carpeta de registros desde el icono de la bandeja.",
            crash_title: "El servidor local de Aiyori Hub se detuvo",
            update_error: "No se pudo buscar actualizaciones. Revisa tu conexión e inténtalo de nuevo.",
        },
        "ja" => TrayStrings {
            tooltip: "Aiyori Hub",
            open_app: "Aiyori Hub を開く",
            open_browser: "ブラウザーで開く",
            copy_lan: "LANリンクをコピー（スマホ）",
            open_logs: "ログフォルダーを開く",
            check_updates: "アップデートを確認",
            quit: "終了",
            starting_label: "ローカルサーバーを起動しています…",
            error_title: "Aiyori Hub を起動できませんでした",
            error_hint: "トレイアイコンからログフォルダーを確認してください。",
            crash_title: "Aiyori Hub のローカルサーバーが停止しました",
            update_error: "アップデートを確認できませんでした。接続を確認してもう一度お試しください。",
        },
        _ => TrayStrings {
            tooltip: "Aiyori Hub",
            open_app: "Abrir Aiyori Hub",
            open_browser: "Abrir no navegador",
            copy_lan: "Copiar link LAN (Celular)",
            open_logs: "Abrir pasta de logs",
            check_updates: "Verificar atualizações",
            quit: "Sair",
            starting_label: "Iniciando servidor local…",
            error_title: "Não foi possível iniciar o Aiyori Hub",
            error_hint: "Verifique a pasta de logs pelo ícone na bandeja.",
            crash_title: "O servidor local do Aiyori Hub parou",
            update_error: "Não foi possível verificar atualizações. Confira a conexão e tente de novo.",
        },
    }
}

pub fn focus_main_window(app: &AppHandle) {
    if let Some(window) = app.get_webview_window("main") {
        let _ = window.unminimize();
        let _ = window.show();
        let _ = window.set_focus();
    }
}

pub fn setup_tray(
    app: &App,
    strings: &TrayStrings,
    sidecar: Arc<SidecarManager>,
    on_quit: Arc<dyn Fn(&AppHandle) + Send + Sync>,
) -> tauri::Result<()> {
    let open_app = MenuItemBuilder::with_id("open_app", strings.open_app).build(app)?;
    let open_browser = MenuItemBuilder::with_id("open_browser", strings.open_browser).build(app)?;
    let sep1 = PredefinedMenuItem::separator(app)?;
    let copy_lan = MenuItemBuilder::with_id("copy_lan", strings.copy_lan).build(app)?;
    let open_logs = MenuItemBuilder::with_id("open_logs", strings.open_logs).build(app)?;
    let update_error = strings.update_error;
    let check_updates = MenuItemBuilder::with_id("check_updates", strings.check_updates).build(app)?;
    let sep2 = PredefinedMenuItem::separator(app)?;
    let quit = MenuItemBuilder::with_id("quit", strings.quit).build(app)?;

    let menu = MenuBuilder::new(app)
        .items(&[
            &open_app,
            &open_browser,
            &sep1,
            &copy_lan,
            &open_logs,
            &check_updates,
            &sep2,
            &quit,
        ])
        .build()?;

    let mut builder = TrayIconBuilder::with_id("aiyori-tray")
        .tooltip(strings.tooltip)
        .menu(&menu)
        .show_menu_on_left_click(false)
        .on_menu_event(move |app_handle, event| match event.id().as_ref() {
            "open_app" => {
                focus_main_window(app_handle);
            }
            "open_browser" => {
                let url = sidecar::local_hub_url(sidecar.current_port());
                let _ = app_handle.opener().open_url(url, None::<&str>);
            }
            "copy_lan" => {
                let port = sidecar.current_port();
                let data_dir = sidecar.data_dir();
                let handle = app_handle.clone();
                thread::spawn(move || {
                    let lan_url = sidecar::resolve_lan_url(port, &data_dir);
                    let _ = handle.clipboard().write_text(lan_url);
                });
            }
            "open_logs" => {
                let logs_dir = sidecar.logs_dir();
                let _ = std::fs::create_dir_all(&logs_dir);
                let _ = app_handle
                    .opener()
                    .open_path(logs_dir.to_string_lossy().to_string(), None::<&str>);
            }
            "check_updates" => {
                updater::check_for_updates_async(app_handle.clone(), update_error);
            }
            "quit" => {
                on_quit(app_handle);
            }
            _ => {}
        })
        .on_tray_icon_event(|tray, event| {
            if let TrayIconEvent::Click {
                button: MouseButton::Left,
                button_state: MouseButtonState::Up,
                ..
            } = event
            {
                focus_main_window(tray.app_handle());
            }
        });

    if let Some(icon) = app.default_window_icon() {
        builder = builder.icon(icon.clone());
    }

    let _tray = builder.build(app)?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn normalizes_supported_languages_with_pt_br_fallback() {
        assert_eq!(normalize_lang("pt-BR"), "pt-BR");
        assert_eq!(normalize_lang("pt_BR"), "pt-BR");
        assert_eq!(normalize_lang("en-US"), "en");
        assert_eq!(normalize_lang("es-ES"), "es");
        assert_eq!(normalize_lang("ja-JP"), "ja");
        assert_eq!(normalize_lang("fr"), "pt-BR");
        assert_eq!(normalize_lang(""), "pt-BR");
    }

    #[test]
    fn tray_strings_have_parity_across_all_four_languages() {
        let langs = ["pt-BR", "en", "es", "ja"];
        for lang in langs {
            let s = tray_strings(lang);
            assert!(!s.crash_title.is_empty());
            assert_eq!(s.tooltip, "Aiyori Hub");
            assert!(!s.open_app.trim().is_empty(), "open_app empty for {lang}");
            assert!(!s.open_browser.trim().is_empty(), "open_browser empty for {lang}");
            assert!(!s.copy_lan.trim().is_empty(), "copy_lan empty for {lang}");
            assert!(!s.open_logs.trim().is_empty(), "open_logs empty for {lang}");
            assert!(!s.check_updates.trim().is_empty(), "check_updates empty for {lang}");
            assert!(!s.quit.trim().is_empty(), "quit empty for {lang}");
            assert!(!s.starting_label.trim().is_empty(), "starting_label empty for {lang}");
            assert!(!s.error_title.trim().is_empty(), "error_title empty for {lang}");
            assert!(!s.error_hint.trim().is_empty(), "error_hint empty for {lang}");
            assert!(!s.update_error.trim().is_empty(), "update_error empty for {lang}");
        }

        // Exact parity with hub/tray.py TRAY_STRINGS
        assert_eq!(tray_strings("pt-BR").open_app, "Abrir Aiyori Hub");
        assert_eq!(tray_strings("pt-BR").copy_lan, "Copiar link LAN (Celular)");
        assert_eq!(tray_strings("pt-BR").check_updates, "Verificar atualizações");
        assert_eq!(tray_strings("pt-BR").quit, "Sair");

        assert_eq!(tray_strings("en").open_app, "Open Aiyori Hub");
        assert_eq!(tray_strings("en").copy_lan, "Copy LAN link (Mobile)");
        assert_eq!(tray_strings("en").check_updates, "Check for updates");
        assert_eq!(tray_strings("en").quit, "Quit");

        assert_eq!(tray_strings("es").open_app, "Abrir Aiyori Hub");
        assert_eq!(tray_strings("es").copy_lan, "Copiar enlace LAN (Móvil)");
        assert_eq!(tray_strings("es").check_updates, "Buscar actualizaciones");
        assert_eq!(tray_strings("es").quit, "Salir");

        assert_eq!(tray_strings("ja").open_app, "Aiyori Hub を開く");
        assert_eq!(tray_strings("ja").copy_lan, "LANリンクをコピー（スマホ）");
        assert_eq!(tray_strings("ja").check_updates, "アップデートを確認");
        assert_eq!(tray_strings("ja").quit, "終了");
    }
}
