//! Win32 Job Object management and DWM dark titlebar integration.

#[cfg(windows)]
mod imp {
    use std::ffi::c_void;
    use std::mem::{size_of, zeroed};
    use std::os::windows::io::AsRawHandle;
    use std::process::Child;

    use windows_sys::Win32::Foundation::{CloseHandle, GetLastError, HANDLE, HWND};
    use windows_sys::Win32::Graphics::Dwm::{DwmSetWindowAttribute, DWMWA_USE_IMMERSIVE_DARK_MODE};
    use windows_sys::Win32::System::JobObjects::{
        AssignProcessToJobObject, CreateJobObjectW, JobObjectExtendedLimitInformation,
        SetInformationJobObject, TerminateJobObject, JOBOBJECT_EXTENDED_LIMIT_INFORMATION,
        JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE,
    };

    const DWMWA_USE_IMMERSIVE_DARK_MODE_BEFORE_20H1: u32 = 19;
    const DWMWA_CAPTION_COLOR: u32 = 35;
    // Sapphire nightfall whisper (#0E111B) encoded as COLORREF (0x00BBGGRR).
    const CAPTION_COLOR_SAPPHIRE: u32 = 0x001B_110E;

    pub struct WinJobObject {
        handle: HANDLE,
    }

    // SAFETY: Win32 kernel job object handles are safe to share across threads.
    unsafe impl Send for WinJobObject {}
    unsafe impl Sync for WinJobObject {}

    impl WinJobObject {
        pub fn new() -> Result<Self, String> {
            unsafe {
                let handle = CreateJobObjectW(std::ptr::null(), std::ptr::null());
                if handle.is_null() {
                    return Err(format!("CreateJobObjectW failed (error {})", GetLastError()));
                }

                let mut info: JOBOBJECT_EXTENDED_LIMIT_INFORMATION = zeroed();
                info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;

                let ok = SetInformationJobObject(
                    handle,
                    JobObjectExtendedLimitInformation,
                    &info as *const _ as *const c_void,
                    size_of::<JOBOBJECT_EXTENDED_LIMIT_INFORMATION>() as u32,
                );
                if ok == 0 {
                    let err = GetLastError();
                    CloseHandle(handle);
                    return Err(format!("SetInformationJobObject failed (error {err})"));
                }

                Ok(Self { handle })
            }
        }

        pub fn assign_child(&self, child: &Child) -> Result<(), String> {
            let proc_handle = child.as_raw_handle() as HANDLE;
            let ok = unsafe { AssignProcessToJobObject(self.handle, proc_handle) };
            if ok == 0 {
                let err = unsafe { GetLastError() };
                return Err(format!("AssignProcessToJobObject failed (error {err})"));
            }
            Ok(())
        }

        pub fn terminate(&self, exit_code: u32) {
            if !self.handle.is_null() {
                unsafe {
                    TerminateJobObject(self.handle, exit_code);
                }
            }
        }
    }

    impl Drop for WinJobObject {
        fn drop(&mut self) {
            if !self.handle.is_null() {
                unsafe {
                    CloseHandle(self.handle);
                }
                self.handle = std::ptr::null_mut();
            }
        }
    }

    pub fn apply_dark_titlebar(window: &tauri::WebviewWindow) {
        let Ok(raw_hwnd) = window.hwnd() else {
            return;
        };
        let hwnd = raw_hwnd.0 as HWND;
        let dark: i32 = 1;
        unsafe {
            let hr = DwmSetWindowAttribute(
                hwnd,
                DWMWA_USE_IMMERSIVE_DARK_MODE as u32,
                &dark as *const _ as *const c_void,
                size_of::<i32>() as u32,
            );
            if hr < 0 {
                let _ = DwmSetWindowAttribute(
                    hwnd,
                    DWMWA_USE_IMMERSIVE_DARK_MODE_BEFORE_20H1,
                    &dark as *const _ as *const c_void,
                    size_of::<i32>() as u32,
                );
            }
            // Windows 11 caption color matching #0E111B (silently ignored on Windows 10).
            let _ = DwmSetWindowAttribute(
                hwnd,
                DWMWA_CAPTION_COLOR,
                &CAPTION_COLOR_SAPPHIRE as *const _ as *const c_void,
                size_of::<u32>() as u32,
            );
        }
    }
}

#[cfg(not(windows))]
mod imp {
    use std::process::Child;

    pub struct WinJobObject;

    impl WinJobObject {
        pub fn new() -> Result<Self, String> {
            Ok(Self)
        }

        pub fn assign_child(&self, _child: &Child) -> Result<(), String> {
            Ok(())
        }

        pub fn terminate(&self, _exit_code: u32) {}
    }

    pub fn apply_dark_titlebar(_window: &tauri::WebviewWindow) {}
}

pub use imp::{apply_dark_titlebar, WinJobObject};
