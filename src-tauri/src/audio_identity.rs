//! Windows WASAPI audio session identity helper.
//!
//! Renames audio sessions belonging exclusively to `Aiyori Hub.exe` and its descendant
//! `msedgewebview2.exe` subprocesses to "Aiyori Hub" with the executable icon.

#[cfg(any(target_os = "windows", test))]
use std::collections::{HashMap, HashSet};
#[cfg(any(target_os = "windows", test))]
use std::path::Path;

#[cfg(any(target_os = "windows", test))]
pub const MIXER_DISPLAY_NAME: &str = "Aiyori Hub";
#[cfg(any(target_os = "windows", test))]
const MAX_PID_WALK_DEPTH: usize = 64;

/// Formats an executable path into a Win32 icon resource path (`"<exe_path>,0"`).
#[cfg(any(target_os = "windows", test))]
pub fn format_icon_path(exe_path: &Path) -> String {
    let raw = exe_path.to_string_lossy();
    let trimmed = raw.trim();
    if trimmed.is_empty() {
        String::new()
    } else {
        format!("{trimmed},0")
    }
}

/// Returns `true` when `target_pid` is `root_pid` or a descendant according to `parent_map`.
/// Safely terminates on PID cycles or abnormally deep process trees.
#[cfg(any(target_os = "windows", test))]
pub fn is_descendant_pid(
    target_pid: u32,
    root_pid: u32,
    parent_map: &HashMap<u32, u32>,
) -> bool {
    if target_pid == 0 || root_pid == 0 {
        return false;
    }
    if target_pid == root_pid {
        return true;
    }

    let mut cur = target_pid;
    let mut visited = HashSet::new();
    for _ in 0..MAX_PID_WALK_DEPTH {
        if !visited.insert(cur) {
            return false;
        }
        let Some(&parent) = parent_map.get(&cur) else {
            return false;
        };
        if parent == 0 {
            return false;
        }
        if parent == root_pid {
            return true;
        }
        cur = parent;
    }
    false
}

/// Returns `true` when `exe_name` is `msedgewebview2.exe` or this application's own executable.
#[cfg(any(target_os = "windows", test))]
pub fn is_allowed_process_name(exe_name: &str, self_exe_name: &str) -> bool {
    exe_name.eq_ignore_ascii_case("msedgewebview2.exe")
        || (!self_exe_name.is_empty() && exe_name.eq_ignore_ascii_case(self_exe_name))
}

/// Determines whether an audio session owned by `session_pid` should be renamed to `Aiyori Hub`.
#[cfg(any(target_os = "windows", test))]
pub fn should_rename_session(
    session_pid: u32,
    root_pid: u32,
    proc_table: &HashMap<u32, (u32, String)>,
    self_exe_name: &str,
) -> bool {
    if session_pid == 0 || root_pid == 0 {
        return false;
    }
    if session_pid == root_pid {
        return true;
    }
    let Some((_, exe_name)) = proc_table.get(&session_pid) else {
        return false;
    };
    if !is_allowed_process_name(exe_name, self_exe_name) {
        return false;
    }
    let parent_map: HashMap<u32, u32> = proc_table
        .iter()
        .map(|(&pid, &(ppid, _))| (pid, ppid))
        .collect();
    is_descendant_pid(session_pid, root_pid, &parent_map)
}

#[cfg(target_os = "windows")]
mod imp {
    use std::collections::HashMap;
    use std::mem::size_of;
    use std::sync::atomic::{AtomicBool, Ordering};
    use std::sync::Arc;
    use std::thread::{self, JoinHandle};
    use std::time::{Duration, Instant};

    use windows::core::{implement, Interface, HSTRING, PCWSTR};
    use windows::Win32::Foundation::{CloseHandle, HANDLE, PROPERTYKEY};
    use windows::Win32::Media::Audio::{
        eMultimedia, eRender, EDataFlow, ERole, IAudioSessionControl, IAudioSessionControl2,
        IAudioSessionManager2, IAudioSessionNotification, IAudioSessionNotification_Impl,
        IMMDeviceEnumerator, IMMNotificationClient, IMMNotificationClient_Impl, MMDeviceEnumerator,
        DEVICE_STATE,
    };
    use windows::Win32::System::Com::{
        CoCreateInstance, CoInitializeEx, CoUninitialize, CLSCTX_ALL, COINIT_MULTITHREADED,
    };
    use windows::Win32::System::Diagnostics::ToolHelp::{
        CreateToolhelp32Snapshot, Process32FirstW, Process32NextW, PROCESSENTRY32W,
        TH32CS_SNAPPROCESS,
    };

    use super::{format_icon_path, should_rename_session, MIXER_DISPLAY_NAME};

    const POLL_INTERVAL: Duration = Duration::from_millis(250);
    const INITIAL_RECHECK_OFFSETS: [Duration; 2] = [Duration::from_secs(1), Duration::from_secs(3)];

    struct ComGuard(bool);

    impl ComGuard {
        fn init_mta() -> Option<Self> {
            let hr = unsafe { CoInitializeEx(None, COINIT_MULTITHREADED) };
            // S_OK or S_FALSE both require a paired CoUninitialize.
            if hr.is_ok() {
                Some(Self(true))
            } else {
                None
            }
        }
    }

    impl Drop for ComGuard {
        fn drop(&mut self) {
            if self.0 {
                unsafe {
                    CoUninitialize();
                }
                self.0 = false;
            }
        }
    }

    struct HandleGuard(HANDLE);

    impl Drop for HandleGuard {
        fn drop(&mut self) {
            if !self.0.is_invalid() {
                unsafe {
                    let _ = CloseHandle(self.0);
                }
            }
        }
    }

    fn snapshot_process_table() -> HashMap<u32, (u32, String)> {
        let mut table = HashMap::new();
        let Ok(raw_snap) = (unsafe { CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0) }) else {
            return table;
        };
        if raw_snap.is_invalid() {
            return table;
        }
        let _guard = HandleGuard(raw_snap);

        let mut entry = PROCESSENTRY32W {
            dwSize: size_of::<PROCESSENTRY32W>() as u32,
            ..Default::default()
        };

        if unsafe { Process32FirstW(raw_snap, &mut entry) }.is_err() {
            return table;
        }

        loop {
            let len = entry
                .szExeFile
                .iter()
                .position(|&c| c == 0)
                .unwrap_or(entry.szExeFile.len());
            let name = String::from_utf16_lossy(&entry.szExeFile[..len]);
            table.insert(entry.th32ProcessID, (entry.th32ParentProcessID, name));

            if unsafe { Process32NextW(raw_snap, &mut entry) }.is_err() {
                break;
            }
        }

        table
    }

    fn apply_to_session(
        control: &IAudioSessionControl,
        root_pid: u32,
        self_exe_name: &str,
        icon_path: &str,
        table: &HashMap<u32, (u32, String)>,
    ) {
        let Ok(ctrl2) = control.cast::<IAudioSessionControl2>() else {
            return;
        };
        let Ok(pid) = (unsafe { ctrl2.GetProcessId() }) else {
            return;
        };
        if !should_rename_session(pid, root_pid, table, self_exe_name) {
            return;
        }

        let display_name = HSTRING::from(MIXER_DISPLAY_NAME);
        let _ = unsafe { control.SetDisplayName(&display_name, std::ptr::null()) };

        if !icon_path.is_empty() {
            let icon = HSTRING::from(icon_path);
            let _ = unsafe { control.SetIconPath(&icon, std::ptr::null()) };
        }
    }

    fn rename_existing_sessions(
        manager: &IAudioSessionManager2,
        root_pid: u32,
        self_exe_name: &str,
        icon_path: &str,
    ) {
        let Ok(enumerator) = (unsafe { manager.GetSessionEnumerator() }) else {
            return;
        };
        let Ok(count) = (unsafe { enumerator.GetCount() }) else {
            return;
        };
        if count <= 0 {
            return;
        }
        let table = snapshot_process_table();
        for idx in 0..count {
            if let Ok(control) = unsafe { enumerator.GetSession(idx) } {
                apply_to_session(&control, root_pid, self_exe_name, icon_path, &table);
            }
        }
    }

    #[implement(IAudioSessionNotification)]
    struct SessionNotificationHandler {
        root_pid: u32,
        self_exe_name: String,
        icon_path: String,
    }

    impl IAudioSessionNotification_Impl for SessionNotificationHandler_Impl {
        fn OnSessionCreated(
            &self,
            newsession: windows_core::Ref<'_, IAudioSessionControl>,
        ) -> windows::core::Result<()> {
            if let Some(control) = newsession.as_ref() {
                let table = snapshot_process_table();
                apply_to_session(
                    control,
                    self.root_pid,
                    &self.self_exe_name,
                    &self.icon_path,
                    &table,
                );
            }
            Ok(())
        }
    }

    #[implement(IMMNotificationClient)]
    struct DeviceChangeHandler {
        device_changed: Arc<AtomicBool>,
    }

    impl IMMNotificationClient_Impl for DeviceChangeHandler_Impl {
        fn OnDeviceStateChanged(
            &self,
            _pwstrdeviceid: &PCWSTR,
            _dwnewstate: DEVICE_STATE,
        ) -> windows::core::Result<()> {
            Ok(())
        }

        fn OnDeviceAdded(&self, _pwstrdeviceid: &PCWSTR) -> windows::core::Result<()> {
            Ok(())
        }

        fn OnDeviceRemoved(&self, _pwstrdeviceid: &PCWSTR) -> windows::core::Result<()> {
            Ok(())
        }

        fn OnDefaultDeviceChanged(
            &self,
            flow: EDataFlow,
            _role: ERole,
            _pwstrdefaultdeviceid: &PCWSTR,
        ) -> windows::core::Result<()> {
            if flow == eRender {
                self.device_changed.store(true, Ordering::Release);
            }
            Ok(())
        }

        fn OnPropertyValueChanged(
            &self,
            _pwstrdeviceid: &PCWSTR,
            _key: &PROPERTYKEY,
        ) -> windows::core::Result<()> {
            Ok(())
        }
    }

    struct AttachedManager {
        manager: IAudioSessionManager2,
        notification: IAudioSessionNotification,
        attached_at: Instant,
        recheck_done: [bool; 2],
    }

    impl AttachedManager {
        fn attach(
            enumerator: &IMMDeviceEnumerator,
            root_pid: u32,
            self_exe_name: &str,
            icon_path: &str,
        ) -> Option<Self> {
            let device = unsafe { enumerator.GetDefaultAudioEndpoint(eRender, eMultimedia) }.ok()?;
            let manager: IAudioSessionManager2 =
                unsafe { device.Activate(CLSCTX_ALL, None) }.ok()?;
            rename_existing_sessions(&manager, root_pid, self_exe_name, icon_path);

            let notification: IAudioSessionNotification = SessionNotificationHandler {
                root_pid,
                self_exe_name: self_exe_name.to_string(),
                icon_path: icon_path.to_string(),
            }
            .into();
            unsafe {
                let _ = manager.RegisterSessionNotification(&notification);
            }

            Some(Self {
                manager,
                notification,
                attached_at: Instant::now(),
                recheck_done: [false; 2],
            })
        }

        fn maybe_recheck(&mut self, root_pid: u32, self_exe_name: &str, icon_path: &str) {
            let elapsed = self.attached_at.elapsed();
            for (i, offset) in INITIAL_RECHECK_OFFSETS.iter().enumerate() {
                if !self.recheck_done[i] && elapsed >= *offset {
                    self.recheck_done[i] = true;
                    rename_existing_sessions(&self.manager, root_pid, self_exe_name, icon_path);
                }
            }
        }
    }

    impl Drop for AttachedManager {
        fn drop(&mut self) {
            unsafe {
                let _ = self.manager.UnregisterSessionNotification(&self.notification);
            }
        }
    }

    fn run_worker(stop: Arc<AtomicBool>) {
        let Some(_com) = ComGuard::init_mta() else {
            return;
        };

        let root_pid = std::process::id();
        let exe_path = std::env::current_exe().ok();
        let self_exe_name = exe_path
            .as_deref()
            .and_then(|p| p.file_name())
            .map(|n| n.to_string_lossy().to_string())
            .unwrap_or_default();
        let icon_path = exe_path
            .as_deref()
            .map(format_icon_path)
            .unwrap_or_default();

        let enumerator: IMMDeviceEnumerator =
            match unsafe { CoCreateInstance(&MMDeviceEnumerator, None, CLSCTX_ALL) } {
                Ok(e) => e,
                Err(_) => return,
            };

        let device_changed = Arc::new(AtomicBool::new(false));
        let dev_client: IMMNotificationClient = DeviceChangeHandler {
            device_changed: Arc::clone(&device_changed),
        }
        .into();
        let registered_dev =
            unsafe { enumerator.RegisterEndpointNotificationCallback(&dev_client) }.is_ok();

        let mut attached = AttachedManager::attach(&enumerator, root_pid, &self_exe_name, &icon_path);
        let mut last_retry = Instant::now();

        while !stop.load(Ordering::Acquire) {
            if device_changed.swap(false, Ordering::AcqRel) {
                drop(attached.take());
                attached =
                    AttachedManager::attach(&enumerator, root_pid, &self_exe_name, &icon_path);
                last_retry = Instant::now();
            } else if let Some(ref mut cur) = attached {
                cur.maybe_recheck(root_pid, &self_exe_name, &icon_path);
            } else if last_retry.elapsed() >= Duration::from_secs(2) {
                attached =
                    AttachedManager::attach(&enumerator, root_pid, &self_exe_name, &icon_path);
                last_retry = Instant::now();
            }

            thread::sleep(POLL_INTERVAL);
        }

        drop(attached);
        if registered_dev {
            unsafe {
                let _ = enumerator.UnregisterEndpointNotificationCallback(&dev_client);
            }
        }
    }

    pub struct AudioIdentityGuard {
        stop: Arc<AtomicBool>,
        handle: Option<JoinHandle<()>>,
    }

    impl AudioIdentityGuard {
        pub fn start() -> Self {
            let stop = Arc::new(AtomicBool::new(false));
            let worker_stop = Arc::clone(&stop);
            let handle = thread::Builder::new()
                .name("aiyori-audio-identity".to_string())
                .spawn(move || run_worker(worker_stop))
                .ok();
            Self { stop, handle }
        }

        pub fn shutdown(&mut self) {
            self.stop.store(true, Ordering::Release);
            if let Some(handle) = self.handle.take() {
                let _ = handle.join();
            }
        }
    }

    impl Drop for AudioIdentityGuard {
        fn drop(&mut self) {
            self.shutdown();
        }
    }
}

#[cfg(not(target_os = "windows"))]
mod imp {
    pub struct AudioIdentityGuard;

    impl AudioIdentityGuard {
        pub fn start() -> Self {
            Self
        }

        pub fn shutdown(&mut self) {}
    }
}

pub use imp::AudioIdentityGuard;

#[cfg(test)]
mod tests {
    use super::*;
    use std::path::PathBuf;

    #[test]
    fn formats_icon_path_with_resource_index_zero() {
        let p = PathBuf::from(r"C:\Program Files\Aiyori Hub\Aiyori Hub.exe");
        assert_eq!(
            format_icon_path(&p),
            r"C:\Program Files\Aiyori Hub\Aiyori Hub.exe,0"
        );
        assert_eq!(format_icon_path(Path::new("")), "");
    }

    #[test]
    fn identifies_descendant_webview_and_rejects_unrelated_or_cyclic_trees() {
        let mut table: HashMap<u32, (u32, String)> = HashMap::new();
        // Aiyori Hub.exe (100) -> msedgewebview2.exe (200) -> msedgewebview2.exe AudioService (300)
        table.insert(100, (4, "Aiyori Hub.exe".to_string()));
        table.insert(200, (100, "msedgewebview2.exe".to_string()));
        table.insert(300, (200, "msedgewebview2.exe".to_string()));
        // Unrelated app (500) -> msedgewebview2.exe (600)
        table.insert(500, (4, "OtherApp.exe".to_string()));
        table.insert(600, (500, "msedgewebview2.exe".to_string()));
        // Unrelated child binary under Aiyori Hub.exe (should NOT be renamed)
        table.insert(700, (100, "ffmpeg.exe".to_string()));
        // PID cycle: 800 -> 801 -> 800
        table.insert(800, (801, "msedgewebview2.exe".to_string()));
        table.insert(801, (800, "msedgewebview2.exe".to_string()));

        assert!(should_rename_session(100, 100, &table, "Aiyori Hub.exe"));
        assert!(should_rename_session(200, 100, &table, "Aiyori Hub.exe"));
        assert!(should_rename_session(300, 100, &table, "Aiyori Hub.exe"));
        assert!(!should_rename_session(600, 100, &table, "Aiyori Hub.exe"));
        assert!(!should_rename_session(700, 100, &table, "Aiyori Hub.exe"));
        assert!(!should_rename_session(800, 100, &table, "Aiyori Hub.exe"));
        assert!(!should_rename_session(0, 100, &table, "Aiyori Hub.exe"));

        let parents: HashMap<u32, u32> = table.iter().map(|(&k, &(pp, _))| (k, pp)).collect();
        assert!(is_descendant_pid(300, 100, &parents));
        assert!(!is_descendant_pid(600, 100, &parents));
        assert!(!is_descendant_pid(800, 100, &parents));
    }
}
