//! Aiyori Hub Tauri v2 desktop shell entry point.

mod audio_identity;
mod shell;
mod sidecar;
mod tray;
mod updater;
mod win_job;

use std::path::PathBuf;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex};
use std::thread;
use std::time::Duration;

use tauri::webview::{NewWindowResponse, WebviewWindowBuilder};
use tauri::{AppHandle, Manager, RunEvent, WindowEvent};
use tauri_plugin_opener::OpenerExt;
use url::Url;

use crate::audio_identity::AudioIdentityGuard;
use crate::sidecar::SidecarManager;

pub struct AppState {
    pub sidecar: Arc<SidecarManager>,
    pub quitting: Arc<AtomicBool>,
    pub updating: Arc<AtomicBool>,
    pub audio_identity: Mutex<Option<AudioIdentityGuard>>,
}

fn collect_search_dirs() -> Vec<PathBuf> {
    let mut dirs = Vec::new();
    if let Ok(cwd) = std::env::current_dir() {
        dirs.push(cwd);
    }
    if let Ok(exe) = std::env::current_exe() {
        if let Some(parent) = exe.parent() {
            dirs.push(parent.to_path_buf());
        }
    }
    dirs
}

/// Página local empacotada: é ela que sabe mostrar erro quando o Hub não responde.
fn splash_url(current: Option<Url>) -> Option<Url> {
    current
        .filter(|u| u.scheme() == "tauri" || u.host_str() == Some("tauri.localhost"))
        .or_else(|| {
            Url::parse(if cfg!(windows) {
                "http://tauri.localhost/index.html"
            } else {
                "tauri://localhost/index.html"
            })
            .ok()
        })
}

/// Depois do reinício: recarrega na mesma origem (mantém a rota) ou vai para a porta nova.
fn reopen_hub(app: &AppHandle, port: u16) {
    let Some(win) = app.get_webview_window("main") else {
        return;
    };
    if win.url().ok().and_then(|u| u.port()) == Some(port) {
        let _ = win.eval("location.reload()");
    } else if let Ok(url) = Url::parse(&sidecar::local_hub_url(port)) {
        let _ = win.navigate(url);
    }
}

fn show_crash(app: &AppHandle, splash: Option<Url>, title: &str, detail: &str) {
    let (Some(win), Ok(title_js), Ok(detail_js)) = (
        app.get_webview_window("main"),
        serde_json::to_string(title),
        serde_json::to_string(detail),
    ) else {
        return;
    };
    if let Some(url) = splash {
        let _ = win.navigate(url);
    }
    tray::focus_main_window(app);
    let script = format!("window.__aiyoriShowError && window.__aiyoriShowError({title_js}, {detail_js});");
    // a página ainda está carregando; repetir é inofensivo
    for _ in 0..15 {
        thread::sleep(Duration::from_millis(200));
        let _ = win.eval(&script);
    }
}

fn smoke_exit_secs() -> Option<u64> {
    std::env::var("AIYORI_SMOKE_EXIT_SECS")
        .ok()
        .and_then(|v| v.trim().parse::<u64>().ok())
}

pub fn run() {
    let search_dirs = collect_search_dirs();
    let repo_root = sidecar::find_repo_root(&search_dirs);
    let data_dir = sidecar::resolve_data_dir(repo_root.as_deref());
    let config = sidecar::load_app_config(&data_dir);
    let strings = tray::tray_strings(&config.ui_language);

    let sidecar_mgr = Arc::new(SidecarManager::new(config.port, data_dir.clone()));
    let quitting = Arc::new(AtomicBool::new(false));
    let updating = Arc::new(AtomicBool::new(false));

    let state = AppState {
        sidecar: Arc::clone(&sidecar_mgr),
        quitting: Arc::clone(&quitting),
        updating: Arc::clone(&updating),
        audio_identity: Mutex::new(None),
    };

    let setup_sidecar = Arc::clone(&sidecar_mgr);
    let setup_quitting = Arc::clone(&quitting);
    let setup_config = config.clone();
    let setup_repo_root = repo_root.clone();

    let app = tauri::Builder::default()
        // Single-instance plugin MUST be registered first.
        .plugin(tauri_plugin_single_instance::init(|app, _argv, _cwd| {
            tray::focus_main_window(app);
        }))
        .plugin(tauri_plugin_opener::init())
        .plugin(tauri_plugin_clipboard_manager::init())
        .plugin(tauri_plugin_updater::Builder::new().build())
        .manage(state)
        .invoke_handler(tauri::generate_handler![
            updater::check_app_update,
            updater::install_app_update,
            shell::open_external_url
        ])
        .setup(move |app| {
            let quit_flag = Arc::clone(&setup_quitting);
            let quit_sidecar = Arc::clone(&setup_sidecar);
            let on_quit: Arc<dyn Fn(&AppHandle) + Send + Sync> = Arc::new(move |handle| {
                quit_flag.store(true, Ordering::SeqCst);
                if let Ok(mut guard) = handle.state::<AppState>().audio_identity.lock() {
                    if let Some(mut audio) = guard.take() {
                        audio.shutdown();
                    }
                }
                quit_sidecar.shutdown();
                handle.exit(0);
            });

            if let Ok(mut guard) = app.state::<AppState>().audio_identity.lock() {
                *guard = Some(AudioIdentityGuard::start());
            }

            let main_win = if let Some(existing) = app.get_webview_window("main") {
                Some(existing)
            } else if let Some(win_cfg) = app.config().app.windows.first() {
                let new_win_handle = app.handle().clone();
                WebviewWindowBuilder::from_config(app, win_cfg)?
                    .on_new_window(move |url, _features| {
                        if shell::validate_external_url(url.as_str()).is_ok() {
                            let _ = new_win_handle.opener().open_url(url.as_str(), None::<&str>);
                        }
                        NewWindowResponse::Deny
                    })
                    .build()
                    .ok()
            } else {
                None
            };

            if let Some(main_win) = main_win {
                win_job::apply_dark_titlebar(&main_win);
                shell::configure_desktop_webview(&main_win);

                if let Ok(label_js) = serde_json::to_string(strings.starting_label) {
                    let _ = main_win.eval(&format!(
                        "window.__aiyoriSetStatus && window.__aiyoriSetStatus({label_js});"
                    ));
                }

                let close_win = main_win.clone();
                let close_quitting = Arc::clone(&setup_quitting);
                main_win.on_window_event(move |event| {
                    if let WindowEvent::CloseRequested { api, .. } = event {
                        if !close_quitting.load(Ordering::SeqCst) {
                            api.prevent_close();
                            let _ = close_win.hide();
                        }
                    }
                });
            }

            tray::setup_tray(app, &strings, Arc::clone(&setup_sidecar), Arc::clone(&on_quit))?;

            let app_handle = app.handle().clone();
            let exe_dir = std::env::current_exe()
                .ok()
                .and_then(|p| p.parent().map(PathBuf::from));
            let resource_dir = app.path().resource_dir().ok();
            let env_override = std::env::var_os("AIYORI_SIDECAR_BIN").map(PathBuf::from);
            let bg_sidecar = Arc::clone(&setup_sidecar);
            let bg_quit = Arc::clone(&on_quit);
            let bg_config = setup_config.clone();
            let bg_repo = setup_repo_root.clone();

            thread::Builder::new()
                .name("aiyori-sidecar-startup".to_string())
                .spawn(move || {
                    let cmd_result = sidecar::resolve_sidecar_command(
                        exe_dir.as_deref(),
                        resource_dir.as_deref(),
                        bg_repo.as_deref(),
                        env_override.as_deref(),
                    );

                    let start_result = match cmd_result {
                        Ok(cmd) => bg_sidecar
                            .start(&cmd, &bg_config, std::process::id())
                            .map(|ready| (cmd, ready)),
                        Err(err) => Err(err),
                    };

                    match start_result {
                        Ok((cmd, ready)) => {
                            eprintln!(
                                "AIYORI_DESKTOP_READY port={} version={}",
                                ready.port, ready.version
                            );
                            let target_url = sidecar::local_hub_url(ready.port);
                            let splash = splash_url(
                                app_handle
                                    .get_webview_window("main")
                                    .and_then(|w| w.url().ok()),
                            );
                            if let (Some(win), Ok(parsed)) = (
                                app_handle.get_webview_window("main"),
                                Url::parse(&target_url),
                            ) {
                                let _ = win.navigate(parsed);
                                eprintln!("AIYORI_DESKTOP_NAVIGATED url={target_url}");
                            }

                            if let Some(secs) = smoke_exit_secs() {
                                thread::sleep(Duration::from_secs(secs));
                                bg_quit(&app_handle);
                            }

                            // esta thread passa a ser a vigia; retorna quando o app fecha ou atualiza
                            bg_sidecar.supervise(
                                &cmd,
                                &bg_config,
                                std::process::id(),
                                Duration::from_secs(1),
                                |restarted| {
                                    eprintln!("AIYORI_DESKTOP_RESTARTED port={}", restarted.port);
                                    reopen_hub(&app_handle, restarted.port);
                                },
                                |report| {
                                    eprintln!("AIYORI_DESKTOP_ERROR {report}");
                                    let detail = format!("{report}\n\n{}", strings.error_hint);
                                    show_crash(&app_handle, splash, strings.crash_title, &detail);
                                },
                            );
                        }
                        Err(err_msg) => {
                            eprintln!("AIYORI_DESKTOP_ERROR {err_msg}");
                            let detail = format!("{err_msg}\n\n{}", strings.error_hint);
                            if let Some(win) = app_handle.get_webview_window("main") {
                                if let (Ok(title_js), Ok(detail_js)) = (
                                    serde_json::to_string(strings.error_title),
                                    serde_json::to_string(&detail),
                                ) {
                                    let _ = win.eval(&format!(
                                        "window.__aiyoriShowError && window.__aiyoriShowError({title_js}, {detail_js});"
                                    ));
                                }
                            }

                            if smoke_exit_secs().is_some() {
                                thread::sleep(Duration::from_secs(1));
                                bg_sidecar.shutdown();
                                std::process::exit(1);
                            }
                        }
                    }
                })?;

            Ok(())
        })
        .build(tauri::generate_context!())
        .expect("error while building Aiyori Hub Tauri application");

    app.run(|app_handle, event| {
        let state = app_handle.state::<AppState>();
        match event {
            RunEvent::ExitRequested { api, .. } => {
                if !state.quitting.load(Ordering::SeqCst) {
                    api.prevent_exit();
                }
            }
            RunEvent::Exit => {
                if let Ok(mut guard) = state.audio_identity.lock() {
                    if let Some(mut audio) = guard.take() {
                        audio.shutdown();
                    }
                }
                state.sidecar.shutdown();
            }
            _ => {}
        }
    });
}
