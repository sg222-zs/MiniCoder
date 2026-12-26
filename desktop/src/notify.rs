//! Notifications of the system. A click on one shows its conversation.
//!
//! Windows shows them only for programs that it knows, and says nothing if it does not
//! know one: a program that was not installed, like one built from source, never got a
//! word out. So we register our name and picture first, as Microsoft describes it for
//! programs without a package. On Linux the desktop takes them from everybody.

use tauri::AppHandle;
#[cfg(windows)]
use tauri::Manager;

/// Err: "off" (the user has turned all of them off), "off-here" (ours), or what the system said.
#[cfg(target_os = "linux")]
pub fn show(_app: &AppHandle, title: &str, body: &str, open: &str, clicked: impl Fn() + Send + 'static) -> Result<(), String> {
    let shown = notify_rust::Notification::new()
        .summary(title)
        .body(&body.replace('&', "&amp;").replace('<', "&lt;")) // may contain markup here
        .appname("Pocket Harness")
        .icon("pocket-harness-desktop")
        .action("default", open)
        .show()
        .map_err(|e| e.to_string())?;
    std::thread::spawn(move || {
        let _ = shown.wait_for_response(|response: &notify_rust::NotificationResponse| {
            if response.is_default_action() {
                clicked();
            }
        });
    });
    Ok(())
}

#[cfg(windows)]
pub fn show(app: &AppHandle, title: &str, body: &str, _open: &str, clicked: impl Fn() + Send + 'static) -> Result<(), String> {
    let id = &app.config().identifier;
    register(app)?;
    if registry::number(r"Software\Microsoft\Windows\CurrentVersion\PushNotifications", "ToastEnabled") == Some(0) {
        return Err("off".into());
    }
    if registry::number(&format!(r"Software\Microsoft\Windows\CurrentVersion\Notifications\Settings\{id}"), "Enabled") == Some(0)
    {
        return Err("off-here".into());
    }
    // the conversation, and below it how its answer begins
    let (about, text) = body.split_once('\n').unwrap_or((body, ""));
    let mut toast = tauri_winrt_notification::Toast::new(id).title(title).text1(about);
    if !text.is_empty() {
        toast = toast.text2(text);
    }
    toast
        .on_activated(move |_| {
            clicked();
            Ok(())
        })
        .show()
        .map_err(|e| e.to_string())
}

/// Tell Windows who we are, once in each run: the name and picture that stand on our notifications
/// and in its settings. An installed program has a shortcut that says the same, and that does no harm.
#[cfg(windows)]
pub fn register(app: &AppHandle) -> Result<(), String> {
    static DONE: std::sync::OnceLock<Result<(), String>> = std::sync::OnceLock::new();
    DONE.get_or_init(|| {
        let key = format!(r"Software\Classes\AppUserModelId\{}", app.config().identifier);
        registry::set_text(&key, "DisplayName", "Pocket Harness")?;
        // it takes a file, and not the picture in our program. Without it they come with a plain square
        if let Ok(folder) = app.path().app_local_data_dir() {
            let picture = folder.join("notification.png");
            if std::fs::create_dir_all(&folder)
                .and_then(|()| std::fs::write(&picture, include_bytes!("../icons/128x128.png")))
                .is_ok()
            {
                registry::set_text(&key, "IconUri", &picture.to_string_lossy())?;
            }
        }
        Ok(())
    })
    .clone()
}

/// What we need of the registry, all of it below HKEY_CURRENT_USER. Plain system calls, as in job.rs.
#[cfg(windows)]
mod registry {
    use std::ffi::c_void;

    const CURRENT_USER: isize = 0x8000_0001_u32 as i32 as isize; // the system extends the sign, too
    const TEXT: u32 = 1; // REG_SZ
    const ONLY_NUMBERS: u32 = 0x10; // RRF_RT_REG_DWORD

    #[link(name = "advapi32")]
    extern "system" {
        fn RegSetKeyValueW(root: isize, key: *const u16, name: *const u16, kind: u32, data: *const c_void, size: u32) -> i32;
        fn RegGetValueW(
            root: isize,
            key: *const u16,
            name: *const u16,
            flags: u32,
            kind: *mut u32,
            data: *mut c_void,
            size: *mut u32,
        ) -> i32;
    }

    fn wide(text: &str) -> Vec<u16> {
        text.encode_utf16().chain([0]).collect()
    }

    /// Makes the key if there is none.
    pub fn set_text(key: &str, name: &str, value: &str) -> Result<(), String> {
        let value = wide(value);
        let size = (value.len() * 2) as u32; // with the zero at the end
        match unsafe { RegSetKeyValueW(CURRENT_USER, wide(key).as_ptr(), wide(name).as_ptr(), TEXT, value.as_ptr().cast(), size) }
        {
            0 => Ok(()),
            error => Err(format!("cannot register for notifications: {}", std::io::Error::from_raw_os_error(error))),
        }
    }

    /// None: it is not there, and then the usual holds.
    pub fn number(key: &str, name: &str) -> Option<u32> {
        let (mut value, mut size) = (0_u32, 4_u32);
        let error = unsafe {
            RegGetValueW(
                CURRENT_USER,
                wide(key).as_ptr(),
                wide(name).as_ptr(),
                ONLY_NUMBERS,
                std::ptr::null_mut(),
                std::ptr::from_mut(&mut value).cast(),
                &mut size,
            )
        };
        (error == 0).then_some(value)
    }

    #[cfg(test)]
    mod tests {
        use super::*;

        #[link(name = "advapi32")]
        extern "system" {
            fn RegDeleteTreeW(root: isize, key: *const u16) -> i32;
        }

        #[test]
        fn a_name_is_registered() {
            let key = r"Software\Classes\AppUserModelId\io.github.sg222-zs.minicoder.test";
            set_text(key, "DisplayName", "测试").unwrap();
            assert_eq!(number(key, "DisplayName"), None); // a text, no number
                                                          // 0 only if the key was there
            assert_eq!(unsafe { RegDeleteTreeW(CURRENT_USER, wide(key).as_ptr()) }, 0);
        }
    }
}
