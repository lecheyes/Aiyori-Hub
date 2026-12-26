//! Sidecar lifecycle, configuration loading, port resolution, and loopback probes.

use std::collections::VecDeque;
use std::io::{BufRead, BufReader, Read, Write};
use std::net::{TcpListener, TcpStream, UdpSocket};
use std::path::{Path, PathBuf};
use std::process::{Child, ChildStdin, Command, Stdio};
use std::sync::{mpsc, Arc, Mutex};
use std::thread;
use std::time::{Duration, Instant};

use serde::Deserialize;
use serde_json::Value;

use crate::win_job::WinJobObject;

pub const DEFAULT_PORT: u16 = 18770;
pub const READY_PREFIX: &str = "AIYORI_SIDECAR_READY";
pub const SHUTDOWN_COMMAND: &str = "AIYORI_SIDECAR_SHUTDOWN";
pub const READY_TIMEOUT_SECS: u64 = 20;
pub const SHUTDOWN_GRACE_MS: u64 = 3000;
const MAX_STDERR_LINES: usize = 16;
const MAX_REPORT_CHARS: usize = 200;
/// Trechos que costumam preceder um segredo: a linha é cortada ali.
const SECRET_MARKERS: [&str; 14] = [
    "api_key", "apikey", "api-key", "api key", "authorization", "bearer", "token", "password",
    "passwd", "secret", "cookie", "?key=", "&key=", "aiyori_lan",
];
const SHUTTING_DOWN: &str = "Sidecar startup aborted: the app is shutting down.";

#[cfg(windows)]
const CREATE_NO_WINDOW: u32 = 0x0800_0000;

#[cfg(windows)]
const BUNDLED_SIDECAR_NAME: &str = "aiyori-sidecar.exe";
#[cfg(not(windows))]
const BUNDLED_SIDECAR_NAME: &str = "aiyori-sidecar";

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct AppConfig {
    pub port: u16,
    pub ui_language: String,
    pub lan_enabled: bool,
    pub lan_https_url: String,
}

impl Default for AppConfig {
    fn default() -> Self {
        Self {
            port: DEFAULT_PORT,
            ui_language: "pt-BR".to_string(),
            lan_enabled: false,
            lan_https_url: String::new(),
        }
    }
}

#[derive(Debug, Clone, PartialEq, Eq, Deserialize)]
pub struct ReadyInfo {
    pub host: String,
    pub port: u16,
    pub version: String,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum SidecarMode {
    Bundled,
    DevPython,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct SidecarCommand {
    pub mode: SidecarMode,
    pub program: PathBuf,
    pub args_prefix: Vec<String>,
    pub work_dir: Option<PathBuf>,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum PortDecision {
    SpawnOnPort(u16),
    ReuseExisting(u16),
    SpawnEphemeral,
}

fn strip_ansi(line: &str) -> String {
    let mut out = String::with_capacity(line.len());
    let mut chars = line.chars();
    while let Some(c) = chars.next() {
        if c != '\u{1b}' {
            out.push(c);
            continue;
        }
        for next in chars.by_ref() {
            if next.is_ascii_alphabetic() {
                break;
            }
        }
    }
    out
}

/// Sequências longas sem separador (chaves, JWTs, hashes) viram `[redacted]`.
fn redact_opaque(line: &str) -> String {
    let is_opaque = |c: char| c.is_ascii_alphanumeric() || c == '_' || c == '-';
    let mut out = String::with_capacity(line.len());
    let mut run = String::new();
    for c in line.chars().chain(std::iter::once('\n')) {
        if is_opaque(c) {
            run.push(c);
            continue;
        }
        out.push_str(if run.len() >= 32 { "[redacted]" } else { &run });
        run.clear();
        if c != '\n' {
            out.push(c);
        }
    }
    out
}

/// Prepara o final do stderr para ser mostrado ao usuário: sem cores, segredos ou pasta pessoal.
pub fn sanitize_stderr(lines: &[String], home: Option<&str>) -> String {
    let home = home.filter(|h| h.len() > 3);
    lines
        .iter()
        .filter_map(|raw| {
            let mut line = strip_ansi(raw);
            if let Some(home) = home {
                line = line
                    .replace(home, "~")
                    .replace(&home.replace('\\', "/"), "~");
            }
            // to_ascii_lowercase preserva os índices de bytes da linha original
            let lower = line.to_ascii_lowercase();
            let cut = SECRET_MARKERS
                .iter()
                .filter_map(|m| lower.find(m).map(|at| at + m.len()))
                .min();
            if let Some(end) = cut {
                line.truncate(end);
                line.push_str(" [redacted]");
            }
            let line = redact_opaque(line.trim_end());
            if line.is_empty() {
                None
            } else if line.chars().count() > MAX_REPORT_CHARS {
                Some(line.chars().take(MAX_REPORT_CHARS).chain(['…']).collect())
            } else {
                Some(line)
            }
        })
        .collect::<Vec<String>>()
        .join("\n")
}

fn tail_report(tail: &Mutex<VecDeque<String>>) -> String {
    let lines: Vec<String> = tail
        .lock()
        .map(|buf| buf.iter().cloned().collect())
        .unwrap_or_default();
    let home = std::env::var(if cfg!(windows) { "USERPROFILE" } else { "HOME" }).ok();
    sanitize_stderr(&lines, home.as_deref())
}

/// Parses an `AIYORI_SIDECAR_READY {...}` line emitted by `hub.sidecar`.
pub fn parse_ready_line(line: &str) -> Option<ReadyInfo> {
    let trimmed = line.trim();
    let rest = trimmed.strip_prefix(READY_PREFIX)?;
    if rest.is_empty() || !rest.starts_with(|c: char| c.is_ascii_whitespace()) {
        return None;
    }
    let json_part = rest.trim();
    let info: ReadyInfo = serde_json::from_str(json_part).ok()?;
    if info.port == 0 || info.host.trim().is_empty() {
        return None;
    }
    Some(info)
}

/// Parses `data/config.json` defensively with safe defaults matching `hub/config.py`.
pub fn parse_app_config(raw: &str) -> AppConfig {
    let mut cfg = AppConfig::default();
    let Ok(Value::Object(map)) = serde_json::from_str::<Value>(raw) else {
        return cfg;
    };

    if let Some(p) = map.get("port").and_then(Value::as_u64) {
        if (1..=65535).contains(&p) {
            cfg.port = p as u16;
        }
    }

    if let Some(lang) = map.get("ui_language").and_then(Value::as_str) {
        let s = lang.trim();
        if !s.is_empty() {
            cfg.ui_language = s.to_string();
        }
    }

    if let Some(lan) = map.get("lan_enabled").and_then(Value::as_bool) {
        cfg.lan_enabled = lan;
    }

    if let Some(https_url) = map.get("lan_https_url").and_then(Value::as_str) {
        cfg.lan_https_url = https_url.trim().trim_end_matches('/').to_string();
    }

    cfg
}

pub fn load_app_config(data_dir: &Path) -> AppConfig {
    match std::fs::read_to_string(data_dir.join("config.json")) {
        Ok(raw) => parse_app_config(&raw),
        Err(_) => AppConfig::default(),
    }
}

/// Walks start directories and their ancestors looking for the repo marker `hub/sidecar.py`.
pub fn find_repo_root(start_dirs: &[PathBuf]) -> Option<PathBuf> {
    for start in start_dirs {
        for ancestor in start.ancestors() {
            if ancestor.join("hub").join("sidecar.py").is_file() {
                return Some(ancestor.to_path_buf());
            }
        }
    }
    None
}

/// Resolves the writable data directory mirroring `hub/paths.py::user_data_dir()`.
pub fn resolve_data_dir(repo_root: Option<&Path>) -> PathBuf {
    if let Ok(env) = std::env::var("AIYORI_HUB_DATA") {
        let trimmed = env.trim();
        if !trimmed.is_empty() {
            return PathBuf::from(trimmed);
        }
    }

    if let Some(root) = repo_root {
        return root.join("data");
    }

    #[cfg(windows)]
    {
        if let Ok(local) = std::env::var("LOCALAPPDATA") {
            let trimmed = local.trim();
            if !trimmed.is_empty() {
                return PathBuf::from(trimmed).join("AiyoriHub").join("data");
            }
        }
        if let Ok(profile) = std::env::var("USERPROFILE") {
            let trimmed = profile.trim();
            if !trimmed.is_empty() {
                return PathBuf::from(trimmed).join("AiyoriHub").join("data");
            }
        }
    }

    #[cfg(target_os = "macos")]
    {
        if let Ok(home) = std::env::var("HOME") {
            let trimmed = home.trim();
            if !trimmed.is_empty() {
                return PathBuf::from(trimmed)
                    .join("Library")
                    .join("Application Support")
                    .join("AiyoriHub")
                    .join("data");
            }
        }
    }

    #[cfg(all(not(windows), not(target_os = "macos")))]
    {
        if let Ok(xdg) = std::env::var("XDG_DATA_HOME") {
            let trimmed = xdg.trim();
            if !trimmed.is_empty() {
                return PathBuf::from(trimmed).join("aiyori-hub");
            }
        }
        if let Ok(home) = std::env::var("HOME") {
            let trimmed = home.trim();
            if !trimmed.is_empty() {
                return PathBuf::from(trimmed)
                    .join(".local")
                    .join("share")
                    .join("aiyori-hub");
            }
        }
    }

    PathBuf::from("data")
}

/// Selects bundled sidecar executable (Part 2 ready) or dev Python sidecar invocation.
pub fn resolve_sidecar_command(
    exe_dir: Option<&Path>,
    resource_dir: Option<&Path>,
    repo_root: Option<&Path>,
    env_override: Option<&Path>,
) -> Result<SidecarCommand, String> {
    if let Some(override_path) = env_override {
        if override_path.is_file() {
            return Ok(SidecarCommand {
                mode: SidecarMode::Bundled,
                program: override_path.to_path_buf(),
                args_prefix: Vec::new(),
                work_dir: override_path.parent().map(Path::to_path_buf),
            });
        }
    }

    let mut bundled_candidates: Vec<PathBuf> = Vec::new();
    if let Some(res) = resource_dir {
        // Preferred --onedir layout (bundle.resources map: "resources/sidecar" -> "sidecar")
        bundled_candidates.push(res.join("sidecar").join(BUNDLED_SIDECAR_NAME));
        bundled_candidates.push(res.join("resources").join("sidecar").join(BUNDLED_SIDECAR_NAME));
        // Legacy flat layout fallback
        bundled_candidates.push(res.join(BUNDLED_SIDECAR_NAME));
        bundled_candidates.push(res.join("resources").join(BUNDLED_SIDECAR_NAME));
    }
    if let Some(exe) = exe_dir {
        bundled_candidates.push(exe.join("sidecar").join(BUNDLED_SIDECAR_NAME));
        bundled_candidates.push(exe.join("resources").join("sidecar").join(BUNDLED_SIDECAR_NAME));
        bundled_candidates.push(exe.join("resources").join(BUNDLED_SIDECAR_NAME));
        bundled_candidates.push(exe.join(BUNDLED_SIDECAR_NAME));
    }

    for candidate in bundled_candidates {
        if candidate.is_file() {
            return Ok(SidecarCommand {
                mode: SidecarMode::Bundled,
                program: candidate.clone(),
                args_prefix: Vec::new(),
                work_dir: candidate.parent().map(Path::to_path_buf),
            });
        }
    }

    if let Some(root) = repo_root {
        let program = if cfg!(windows) {
            let v1 = root.join("venv").join("Scripts").join("python.exe");
            let v2 = root.join(".venv").join("Scripts").join("python.exe");
            if v1.is_file() {
                v1
            } else if v2.is_file() {
                v2
            } else {
                PathBuf::from("python")
            }
        } else {
            let v1 = root.join("venv").join("bin").join("python");
            let v2 = root.join(".venv").join("bin").join("python");
            if v1.is_file() {
                v1
            } else if v2.is_file() {
                v2
            } else {
                PathBuf::from("python3")
            }
        };

        return Ok(SidecarCommand {
            mode: SidecarMode::DevPython,
            program,
            args_prefix: vec!["-m".to_string(), "hub.sidecar".to_string()],
            work_dir: Some(root.to_path_buf()),
        });
    }

    Err(format!(
        "Sidecar executable ({BUNDLED_SIDECAR_NAME}) not found and repository root is unavailable."
    ))
}

/// Decides whether to bind the preferred port, reuse an active Aiyori Hub, or use an ephemeral port.
pub fn decide_port(
    preferred_port: u16,
    is_free: impl FnOnce(u16) -> bool,
    is_aiyori_running: impl FnOnce(u16) -> bool,
) -> PortDecision {
    if preferred_port == 0 {
        return PortDecision::SpawnEphemeral;
    }
    if is_free(preferred_port) {
        return PortDecision::SpawnOnPort(preferred_port);
    }
    if is_aiyori_running(preferred_port) {
        return PortDecision::ReuseExisting(preferred_port);
    }
    PortDecision::SpawnEphemeral
}

pub fn local_hub_url(port: u16) -> String {
    format!("http://127.0.0.1:{port}/")
}

pub fn is_port_free(port: u16) -> bool {
    TcpListener::bind(("127.0.0.1", port)).is_ok()
}

fn http_get_loopback(port: u16, path: &str, timeout_ms: u64) -> Option<(u16, String)> {
    let addr = format!("127.0.0.1:{port}").parse().ok()?;
    let timeout = Duration::from_millis(timeout_ms);
    let mut stream = TcpStream::connect_timeout(&addr, timeout).ok()?;
    let _ = stream.set_read_timeout(Some(timeout));
    let _ = stream.set_write_timeout(Some(timeout));

    let req = format!(
        "GET {path} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nConnection: close\r\nAccept: application/json\r\n\r\n"
    );
    stream.write_all(req.as_bytes()).ok()?;

    let mut raw = Vec::new();
    stream.read_to_end(&mut raw).ok()?;
    if raw.is_empty() {
        return None;
    }

    let text = String::from_utf8_lossy(&raw);
    let (head, body) = text.split_once("\r\n\r\n")?;
    let status_line = head.lines().next()?;
    let status: u16 = status_line.split_whitespace().nth(1)?.parse().ok()?;

    let body_out = if head
        .lines()
        .any(|l| l.to_ascii_lowercase().starts_with("transfer-encoding:") && l.to_ascii_lowercase().contains("chunked"))
    {
        decode_chunked_body(body)
    } else {
        body.to_string()
    };

    Some((status, body_out))
}

fn decode_chunked_body(raw: &str) -> String {
    let mut out = String::new();
    let mut rest = raw;
    loop {
        let Some((size_line, after_size)) = rest.split_once("\r\n") else {
            break;
        };
        let size_hex = size_line.split(';').next().unwrap_or("").trim();
        let Ok(len) = usize::from_str_radix(size_hex, 16) else {
            break;
        };
        if len == 0 {
            break;
        }
        if after_size.len() < len {
            out.push_str(after_size);
            break;
        }
        // `get`: um tamanho inválido no meio de um caractere UTF-8 não pode derrubar a thread.
        let (Some(chunk), Some(tail)) = (after_size.get(..len), after_size.get(len..)) else {
            break;
        };
        out.push_str(chunk);
        rest = tail.strip_prefix("\r\n").unwrap_or(tail);
    }
    out
}

pub fn is_aiyori_status_ok(port: u16) -> bool {
    let Some((status, body)) = http_get_loopback(port, "/api/status", 800) else {
        return false;
    };
    status == 200 && is_aiyori_status_body(&body)
}

/// Só reaproveita a porta se o serviço se identificar: um 200 genérico (ex.: servidor de
/// desenvolvimento com fallback de SPA) não pode receber a janela do Hub.
fn is_aiyori_status_body(body: &str) -> bool {
    serde_json::from_str::<Value>(body)
        .ok()
        .and_then(|v| v.get("app").and_then(Value::as_str).map(str::to_ascii_lowercase))
        .is_some_and(|app| app.contains("aiyori"))
}

fn detect_local_lan_ip() -> Option<String> {
    let sock = UdpSocket::bind("0.0.0.0:0").ok()?;
    sock.connect("8.8.8.8:80").ok()?;
    let ip = sock.local_addr().ok()?.ip();
    if ip.is_loopback() || ip.is_unspecified() {
        return None;
    }
    Some(ip.to_string())
}

/// Resolves the LAN/HTTPS link for mobile sharing matching `hub/tray.py::resolve_lan_url`.
pub fn resolve_lan_url(port: u16, data_dir: &Path) -> String {
    if port > 0 {
        if let Some((200, body)) = http_get_loopback(port, "/api/network/info", 800) {
            if let Ok(Value::Object(map)) = serde_json::from_str::<Value>(&body) {
                if let Some(https) = map.get("https_url").and_then(Value::as_str) {
                    let s = https.trim().trim_end_matches('/');
                    if !s.is_empty() {
                        return s.to_string();
                    }
                }
                if let Some(base) = map.get("base_url").and_then(Value::as_str) {
                    let s = base.trim();
                    if !s.is_empty() {
                        return s.to_string();
                    }
                }
                if let Some(ip) = map
                    .get("ips")
                    .and_then(Value::as_array)
                    .and_then(|arr| arr.first())
                    .and_then(Value::as_str)
                {
                    let s = ip.trim();
                    if !s.is_empty() {
                        return format!("http://{s}:{port}/");
                    }
                }
            }
        }
    }

    let cfg = load_app_config(data_dir);
    if !cfg.lan_https_url.is_empty() {
        return cfg.lan_https_url;
    }
    let effective_port = if port > 0 { port } else { cfg.port };
    if let Some(ip) = detect_local_lan_ip() {
        return format!("http://{ip}:{effective_port}/");
    }
    format!("http://127.0.0.1:{effective_port}/")
}

struct SidecarInner {
    child: Option<Child>,
    stdin: Option<ChildStdin>,
    job: Option<WinJobObject>,
    port: u16,
    data_dir: PathBuf,
    attached_external: bool,
    shutdown_done: bool,
    stderr_tail: Arc<Mutex<VecDeque<String>>>,
}

pub struct SidecarManager {
    inner: Mutex<SidecarInner>,
}

impl SidecarManager {
    pub fn new(initial_port: u16, data_dir: PathBuf) -> Self {
        Self {
            inner: Mutex::new(SidecarInner {
                child: None,
                stdin: None,
                job: None,
                port: initial_port,
                data_dir,
                attached_external: false,
                shutdown_done: false,
                stderr_tail: Arc::default(),
            }),
        }
    }

    pub fn current_port(&self) -> u16 {
        self.inner.lock().map(|g| g.port).unwrap_or(DEFAULT_PORT)
    }

    pub fn data_dir(&self) -> PathBuf {
        self.inner
            .lock()
            .map(|g| g.data_dir.clone())
            .unwrap_or_else(|_| PathBuf::from("data"))
    }

    pub fn logs_dir(&self) -> PathBuf {
        self.data_dir().join("logs")
    }

    pub fn is_shutdown_done(&self) -> bool {
        self.inner.lock().map(|g| g.shutdown_done).unwrap_or(false)
    }

    pub fn start(
        &self,
        cmd_spec: &SidecarCommand,
        config: &AppConfig,
        parent_pid: u32,
    ) -> Result<ReadyInfo, String> {
        let decision = decide_port(config.port, is_port_free, is_aiyori_status_ok);
        let arg_port = match decision {
            PortDecision::ReuseExisting(existing_port) => {
                if let Ok(mut guard) = self.inner.lock() {
                    guard.port = existing_port;
                    guard.attached_external = true;
                }
                return Ok(ReadyInfo {
                    host: "127.0.0.1".to_string(),
                    port: existing_port,
                    version: "existing".to_string(),
                });
            }
            PortDecision::SpawnOnPort(p) => p,
            PortDecision::SpawnEphemeral => 0,
        };

        let host = if config.lan_enabled {
            "0.0.0.0"
        } else {
            "127.0.0.1"
        };

        let logs_dir = self.logs_dir();
        let _ = std::fs::create_dir_all(&logs_dir);
        let log_file = logs_dir.join("hub.log");

        let mut command = Command::new(&cmd_spec.program);
        for arg in &cmd_spec.args_prefix {
            command.arg(arg);
        }
        command
            .arg("--host")
            .arg(host)
            .arg("--port")
            .arg(arg_port.to_string())
            .arg("--parent-pid")
            .arg(parent_pid.to_string())
            .arg("--log-file")
            .arg(&log_file)
            .env("PYTHONUNBUFFERED", "1")
            .env("PYTHONIOENCODING", "utf-8")
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped());

        if let Some(dir) = &cmd_spec.work_dir {
            command.current_dir(dir);
        }

        #[cfg(windows)]
        {
            use std::os::windows::process::CommandExt;
            command.creation_flags(CREATE_NO_WINDOW);
        }

        // O filho é registrado sob o mesmo lock que `shutdown` usa: não há instante em que ele exista
        // sem que um fechamento do app (durante o boot) consiga encerrá-lo.
        let mut guard = self
            .inner
            .lock()
            .map_err(|_| "Sidecar state unavailable".to_string())?;
        if guard.shutdown_done {
            return Err(SHUTTING_DOWN.to_string());
        }

        let mut child = command.spawn().map_err(|err| {
            format!(
                "Failed to spawn sidecar ({}): {err}",
                cmd_spec.program.display()
            )
        })?;

        let job = match WinJobObject::new() {
            Ok(job_obj) => {
                if let Err(err) = job_obj.assign_child(&child) {
                    eprintln!("AIYORI_JOB_WARN {err}");
                }
                Some(job_obj)
            }
            Err(err) => {
                eprintln!("AIYORI_JOB_WARN {err}");
                None
            }
        };

        let stdout = child.stdout.take();
        let stderr = child.stderr.take();
        guard.stdin = child.stdin.take();
        guard.child = Some(child);
        guard.job = job;
        guard.attached_external = false;
        let stderr_tail = Arc::new(Mutex::new(VecDeque::<String>::with_capacity(MAX_STDERR_LINES)));
        guard.stderr_tail = Arc::clone(&stderr_tail);
        drop(guard);
        let Some(stdout) = stdout else {
            self.kill_child();
            return Err("Sidecar stdout pipe unavailable".to_string());
        };

        if let Some(err_stream) = stderr {
            let tail_clone = Arc::clone(&stderr_tail);
            thread::Builder::new()
                .name("aiyori-sidecar-stderr".to_string())
                .spawn(move || {
                    for line in BufReader::new(err_stream).lines().map_while(Result::ok) {
                        if let Ok(mut buf) = tail_clone.lock() {
                            if buf.len() >= MAX_STDERR_LINES {
                                buf.pop_front();
                            }
                            buf.push_back(line);
                        }
                    }
                })
                .ok();
        }

        let (tx, rx) = mpsc::sync_channel::<ReadyInfo>(1);
        thread::Builder::new()
            .name("aiyori-sidecar-stdout".to_string())
            .spawn(move || {
                let mut sent = false;
                for line in BufReader::new(stdout).lines().map_while(Result::ok) {
                    if !sent {
                        if let Some(info) = parse_ready_line(&line) {
                            let _ = tx.send(info);
                            sent = true;
                        }
                    }
                }
            })
            .map_err(|err| format!("Failed to spawn stdout reader thread: {err}"))?;

        match rx.recv_timeout(Duration::from_secs(READY_TIMEOUT_SECS)) {
            Ok(ready) => {
                if let Ok(mut guard) = self.inner.lock() {
                    if guard.shutdown_done {
                        return Err(SHUTTING_DOWN.to_string());
                    }
                    guard.port = ready.port;
                }
                Ok(ready)
            }
            Err(recv_err) => {
                self.kill_child();

                let tail_text = tail_report(&stderr_tail);

                let reason = match recv_err {
                    mpsc::RecvTimeoutError::Timeout => {
                        format!("Timed out after {READY_TIMEOUT_SECS}s waiting for {READY_PREFIX}.")
                    }
                    mpsc::RecvTimeoutError::Disconnected => {
                        format!("Sidecar exited before emitting {READY_PREFIX}.")
                    }
                };
                if tail_text.trim().is_empty() {
                    Err(reason)
                } else {
                    Err(format!("{reason}\n\n{tail_text}"))
                }
            }
        }
    }

    /// Bloqueia até o filho gerenciado morrer sem ninguém ter pedido e devolve o relatório.
    /// `None`: o app está fechando/atualizando ou o serviço na porta não é filho nosso.
    pub fn wait_unexpected_exit(&self, poll: Duration) -> Option<String> {
        loop {
            thread::sleep(poll);
            let (status, job, tail) = {
                let mut guard = self.inner.lock().ok()?;
                if guard.shutdown_done || guard.attached_external {
                    return None;
                }
                let Ok(Some(status)) = guard.child.as_mut()?.try_wait() else {
                    continue;
                };
                guard.child = None;
                guard.stdin = None;
                (status, guard.job.take(), Arc::clone(&guard.stderr_tail))
            };
            drop(job); // encerra o que o sidecar deixou vivo (aria2, ffmpeg)
            thread::sleep(Duration::from_millis(200)); // o leitor do stderr esvazia o pipe
            return Some(format!("Sidecar {status}\n\n{}", tail_report(&tail)));
        }
    }

    /// Vigia o sidecar pelo resto da sessão: reinicia uma única vez; na segunda queda, desiste e avisa.
    pub fn supervise(
        &self,
        cmd_spec: &SidecarCommand,
        config: &AppConfig,
        parent_pid: u32,
        poll: Duration,
        mut on_restart: impl FnMut(&ReadyInfo),
        on_give_up: impl FnOnce(String),
    ) {
        if self.wait_unexpected_exit(poll).is_none() {
            return;
        }
        // mesma porta de antes, para a webview (e o localStorage dela) continuar na mesma origem
        let config = AppConfig {
            port: self.current_port(),
            ..config.clone()
        };
        match self.start(cmd_spec, &config, parent_pid) {
            Ok(ready) => on_restart(&ready),
            Err(err) => {
                if !self.is_shutdown_done() {
                    on_give_up(err);
                }
                return;
            }
        }
        if let Some(report) = self.wait_unexpected_exit(poll) {
            on_give_up(report);
        }
    }

    /// Mata na hora o sidecar registrado (falha de boot).
    fn kill_child(&self) {
        let (child, stdin, job) = {
            let Ok(mut guard) = self.inner.lock() else {
                return;
            };
            (guard.child.take(), guard.stdin.take(), guard.job.take())
        };
        drop(stdin);
        if let Some(j) = job.as_ref() {
            j.terminate(1);
        }
        if let Some(mut child) = child {
            let _ = child.kill();
            let _ = child.wait();
        }
    }

    pub fn shutdown(&self) {
        let (mut child_opt, stdin_opt, job_opt, attached) = {
            let Ok(mut guard) = self.inner.lock() else {
                return;
            };
            if guard.shutdown_done {
                return;
            }
            guard.shutdown_done = true;
            (
                guard.child.take(),
                guard.stdin.take(),
                guard.job.take(),
                guard.attached_external,
            )
        };

        if attached {
            return;
        }

        if let Some(mut stdin) = stdin_opt {
            let _ = stdin.write_all(format!("{SHUTDOWN_COMMAND}\n").as_bytes());
            let _ = stdin.flush();
            drop(stdin);
        }

        if let Some(mut child) = child_opt.take() {
            let deadline = Instant::now() + Duration::from_millis(SHUTDOWN_GRACE_MS);
            let mut exited = false;
            while Instant::now() < deadline {
                match child.try_wait() {
                    Ok(Some(_)) => {
                        exited = true;
                        break;
                    }
                    Ok(None) => thread::sleep(Duration::from_millis(50)),
                    Err(_) => break,
                }
            }
            if !exited {
                if let Some(job) = job_opt.as_ref() {
                    job.terminate(0);
                }
                let _ = child.kill();
                let _ = child.wait();
            }
        }

        // Dropping `job_opt` closes the Job Object handle and kills any lingering child tree.
        drop(job_opt);
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::time::{SystemTime, UNIX_EPOCH};

    fn unique_temp_dir(label: &str) -> PathBuf {
        let stamp = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap_or_default()
            .as_nanos();
        let dir = std::env::temp_dir().join(format!("aiyori_sidecar_test_{label}_{stamp}"));
        std::fs::create_dir_all(&dir).expect("create temp dir");
        dir
    }

    /// Processo que vive 30 s e nunca emite READY, ignorando os argumentos que `start` acrescenta.
    fn silent_sidecar() -> SidecarCommand {
        let (program, args): (&str, &[&str]) = if cfg!(windows) {
            ("powershell", &["-NoProfile", "-Command", "Start-Sleep -Seconds 30 #"])
        } else {
            ("sh", &["-c", "exec sleep 30", "sidecar"])
        };
        SidecarCommand {
            mode: SidecarMode::DevPython,
            program: PathBuf::from(program),
            args_prefix: args.iter().map(|a| a.to_string()).collect(),
            work_dir: None,
        }
    }

    #[test]
    fn shutdown_during_startup_kills_the_booting_sidecar() {
        let dir = unique_temp_dir("boot_shutdown");
        let manager = Arc::new(SidecarManager::new(0, dir.clone()));
        let config = AppConfig { port: 0, ..AppConfig::default() };
        let (starter, cfg) = (Arc::clone(&manager), config.clone());
        let started = Instant::now();
        let boot = thread::spawn(move || starter.start(&silent_sidecar(), &cfg, std::process::id()));
        thread::sleep(Duration::from_millis(800));
        manager.shutdown();
        // o `start` só destrava quando o stdout do filho fecha, ou seja, quando ele morre
        assert!(boot.join().expect("thread de boot").is_err());
        assert!(started.elapsed() < Duration::from_secs(12), "filho sobreviveu ao shutdown");

        let after = manager.start(&silent_sidecar(), &config, std::process::id());
        assert!(after.unwrap_err().contains("shutting down"), "não pode subir depois do shutdown");
        let _ = std::fs::remove_dir_all(dir);
    }

    #[test]
    fn parses_valid_and_invalid_ready_lines() {
        let line = r#"AIYORI_SIDECAR_READY {"host": "127.0.0.1", "port": 18770, "version": "1.0.0"}"#;
        let parsed = parse_ready_line(line).expect("should parse valid ready line");
        assert_eq!(parsed.host, "127.0.0.1");
        assert_eq!(parsed.port, 18770);
        assert_eq!(parsed.version, "1.0.0");

        let padded = r#"  AIYORI_SIDECAR_READY   {"host":"0.0.0.0","port":49152,"version":"2.1.0"}  "#;
        let parsed2 = parse_ready_line(padded).expect("should parse padded ready line");
        assert_eq!(parsed2.host, "0.0.0.0");
        assert_eq!(parsed2.port, 49152);

        assert!(parse_ready_line("INFO server started").is_none());
        assert!(parse_ready_line(r#"AIYORI_SIDECAR_READY{"host":"127.0.0.1","port":18770,"version":"1.0.0"}"#).is_none());
        assert!(parse_ready_line(r#"AIYORI_SIDECAR_READY {not json}"#).is_none());
        assert!(parse_ready_line(r#"AIYORI_SIDECAR_READY {"host":"127.0.0.1","port":0,"version":"1.0.0"}"#).is_none());
        assert!(parse_ready_line(r#"AIYORI_SIDECAR_READY {"host":"   ","port":18770,"version":"1.0.0"}"#).is_none());
    }

    #[test]
    fn only_reuses_port_when_service_identifies_as_aiyori() {
        assert!(is_aiyori_status_body(r#"{"app":"Aiyori Hub","version":"4.0.0"}"#));
        for body in ["", "<!doctype html>", "[]", "{}", r#"{"app":1}"#, r#"{"app":"Outro"}"#] {
            assert!(!is_aiyori_status_body(body), "aceitou {body:?}");
        }
    }

    #[test]
    fn chunked_body_survives_split_inside_utf8_char() {
        assert_eq!(decode_chunked_body("3\r\nabc\r\n0\r\n\r\n"), "abc");
        assert_eq!(decode_chunked_body("1\r\né\r\n0\r\n\r\n"), "");
    }

    #[test]
    fn parses_app_config_with_safe_fallbacks() {
        let valid = r#"{
            "port": 19999,
            "ui_language": "ja",
            "lan_enabled": true,
            "lan_https_url": "https://pc.tailnet.ts.net/"
        }"#;
        let cfg = parse_app_config(valid);
        assert_eq!(cfg.port, 19999);
        assert_eq!(cfg.ui_language, "ja");
        assert!(cfg.lan_enabled);
        assert_eq!(cfg.lan_https_url, "https://pc.tailnet.ts.net");

        let bad_fields = r#"{"port": 0, "ui_language": "  ", "lan_enabled": "yes"}"#;
        assert_eq!(parse_app_config(bad_fields), AppConfig::default());
        assert_eq!(parse_app_config("not json"), AppConfig::default());

        let dir = unique_temp_dir("cfg");
        assert_eq!(load_app_config(&dir), AppConfig::default());
        std::fs::write(dir.join("config.json"), r#"{"port": 18888, "ui_language": "en"}"#).unwrap();
        let loaded = load_app_config(&dir);
        assert_eq!(loaded.port, 18888);
        assert_eq!(loaded.ui_language, "en");
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn decides_port_strategy_correctly() {
        assert_eq!(
            decide_port(18770, |_| true, |_| false),
            PortDecision::SpawnOnPort(18770)
        );
        assert_eq!(
            decide_port(18770, |_| false, |_| true),
            PortDecision::ReuseExisting(18770)
        );
        assert_eq!(
            decide_port(18770, |_| false, |_| false),
            PortDecision::SpawnEphemeral
        );
        assert_eq!(
            decide_port(0, |_| true, |_| true),
            PortDecision::SpawnEphemeral
        );
    }

    #[test]
    fn resolves_dev_bundled_and_override_sidecar_commands() {
        let root = unique_temp_dir("resolve");
        let repo = root.join("repo");
        let exe_dir = root.join("exe");
        let res_dir = root.join("res");
        std::fs::create_dir_all(repo.join("hub")).unwrap();
        std::fs::write(repo.join("hub").join("sidecar.py"), "# sidecar").unwrap();

        let py_rel = if cfg!(windows) {
            Path::new("venv").join("Scripts").join("python.exe")
        } else {
            Path::new("venv").join("bin").join("python")
        };
        let py_path = repo.join(&py_rel);
        std::fs::create_dir_all(py_path.parent().unwrap()).unwrap();
        std::fs::write(&py_path, b"").unwrap();

        let dev_cmd = resolve_sidecar_command(Some(&exe_dir), Some(&res_dir), Some(&repo), None)
            .expect("should resolve dev python");
        assert_eq!(dev_cmd.mode, SidecarMode::DevPython);
        assert_eq!(dev_cmd.program, py_path);
        assert_eq!(dev_cmd.args_prefix, vec!["-m", "hub.sidecar"]);
        assert_eq!(dev_cmd.work_dir, Some(repo.clone()));

        let bundled_path = res_dir.join("resources").join(BUNDLED_SIDECAR_NAME);
        std::fs::create_dir_all(bundled_path.parent().unwrap()).unwrap();
        std::fs::write(&bundled_path, b"").unwrap();
        let bundled_cmd = resolve_sidecar_command(Some(&exe_dir), Some(&res_dir), Some(&repo), None)
            .expect("should prefer bundled binary when present");
        assert_eq!(bundled_cmd.mode, SidecarMode::Bundled);
        assert_eq!(bundled_cmd.program, bundled_path);
        assert!(bundled_cmd.args_prefix.is_empty());

        // Preferred --onedir layout (resources/sidecar/aiyori-sidecar.exe) takes priority over flat layout
        let onedir_path = res_dir.join("sidecar").join(BUNDLED_SIDECAR_NAME);
        std::fs::create_dir_all(onedir_path.parent().unwrap()).unwrap();
        std::fs::write(&onedir_path, b"").unwrap();
        let onedir_cmd = resolve_sidecar_command(Some(&exe_dir), Some(&res_dir), Some(&repo), None)
            .expect("should prefer --onedir sidecar layout");
        assert_eq!(onedir_cmd.mode, SidecarMode::Bundled);
        assert_eq!(onedir_cmd.program, onedir_path);
        assert_eq!(onedir_cmd.work_dir, onedir_path.parent().map(Path::to_path_buf));
        assert!(onedir_cmd.args_prefix.is_empty());

        let override_path = root.join(BUNDLED_SIDECAR_NAME);
        std::fs::write(&override_path, b"").unwrap();
        let override_cmd = resolve_sidecar_command(
            Some(&exe_dir),
            Some(&res_dir),
            Some(&repo),
            Some(&override_path),
        )
        .expect("env override should win");
        assert_eq!(override_cmd.mode, SidecarMode::Bundled);
        assert_eq!(override_cmd.program, override_path);

        assert!(resolve_sidecar_command(Some(&exe_dir), None, None, None).is_err());

        let _ = std::fs::remove_dir_all(&root);
    }

    #[test]
    fn shutdown_marks_manager_done_and_is_idempotent() {
        let mgr = SidecarManager::new(18770, PathBuf::from("data"));
        assert!(!mgr.is_shutdown_done());
        mgr.shutdown();
        assert!(mgr.is_shutdown_done());
        mgr.shutdown();
        assert!(mgr.is_shutdown_done());
    }

    /// Emite READY, vive `secs`, escreve um segredo no stderr e morre com código 3.
    fn crashing_sidecar(secs: u32) -> SidecarCommand {
        let (program, args): (&str, Vec<String>) = if cfg!(windows) {
            let script = format!(
                "$q=[char]34; Write-Output ('{READY_PREFIX} {{'+$q+'host'+$q+':'+$q+'127.0.0.1'+$q+','+$q+'port'+$q+':45999,'+$q+'version'+$q+':'+$q+'t'+$q+'}}'); Start-Sleep -Seconds {secs}; [Console]::Error.WriteLine('boom api_key=SEGREDO123'); exit 3 #"
            );
            ("powershell", vec!["-NoProfile".into(), "-Command".into(), script])
        } else {
            let script = format!(
                "echo '{READY_PREFIX} {{\"host\":\"127.0.0.1\",\"port\":45999,\"version\":\"t\"}}'; sleep {secs}; echo 'boom api_key=SEGREDO123' >&2; exit 3"
            );
            ("sh", vec!["-c".into(), script, "sidecar".into()])
        };
        SidecarCommand {
            mode: SidecarMode::DevPython,
            program: PathBuf::from(program),
            args_prefix: args,
            work_dir: None,
        }
    }

    #[test]
    fn supervise_restarts_once_then_gives_up_with_sanitized_stderr() {
        let dir = unique_temp_dir("supervise_crash");
        let manager = SidecarManager::new(0, dir.clone());
        let config = AppConfig { port: 0, ..AppConfig::default() };
        let cmd = crashing_sidecar(1);
        manager.start(&cmd, &config, std::process::id()).expect("primeiro boot");

        let mut restarts = 0;
        let mut report = None;
        manager.supervise(
            &cmd,
            &config,
            std::process::id(),
            Duration::from_millis(50),
            |_| restarts += 1,
            |detail| report = Some(detail),
        );

        assert_eq!(restarts, 1, "uma única tentativa de reinício");
        let report = report.expect("segunda queda avisa o usuário");
        assert!(report.contains("boom"), "{report}");
        assert!(!report.contains("SEGREDO123"), "{report}");
        manager.shutdown();
        let _ = std::fs::remove_dir_all(dir);
    }

    #[test]
    fn supervise_stays_quiet_on_intentional_shutdown() {
        let dir = unique_temp_dir("supervise_quit");
        let manager = Arc::new(SidecarManager::new(0, dir.clone()));
        let config = AppConfig { port: 0, ..AppConfig::default() };
        let cmd = crashing_sidecar(30);
        manager.start(&cmd, &config, std::process::id()).expect("boot");

        let watched = Arc::clone(&manager);
        let watcher = thread::spawn(move || {
            let mut events = 0;
            let mut failed = false;
            watched.supervise(
                &cmd,
                &config,
                std::process::id(),
                Duration::from_millis(50),
                |_| events += 1,
                |_| failed = true,
            );
            (events, failed)
        });
        thread::sleep(Duration::from_millis(400));
        manager.shutdown();
        assert_eq!(watcher.join().expect("vigia"), (0, false));
        let _ = std::fs::remove_dir_all(dir);
    }

    #[test]
    fn sanitize_stderr_redacts_secrets_paths_and_noise() {
        let lines: Vec<String> = [
            "\u{1b}[31mERROR\u{1b}[0m Authorization: Bearer abc.def.ghi",
            "GET https://indexer.example/api?apikey=123456&q=x failed",
            r#"  File "C:\Users\Fulano\app\hub\server.py", line 3"#,
            "opaque AbCdEfGhIjKlMnOpQrStUvWxYz0123456789 end",
            "",
            "KeyError: 'media'",
        ]
        .iter()
        .map(|s| s.to_string())
        .collect();
        let out = sanitize_stderr(&lines, Some(r"C:\Users\Fulano"));
        for secret in ["abc.def.ghi", "123456", "Fulano", "AbCdEfGhIjKlMnOpQrStUvWxYz0123456789", "\u{1b}"] {
            assert!(!out.contains(secret), "vazou {secret}: {out}");
        }
        assert!(out.contains("server.py") && out.contains("KeyError: 'media'"), "{out}");
        assert_eq!(out.lines().count(), 5, "linha vazia sai: {out}");
        let long = vec!["é ".repeat(400)];
        assert!(sanitize_stderr(&long, None).chars().count() <= 201);
    }
}
