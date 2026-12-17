//! The desktop window of MiniCoder.
//!
//! Only what needs the system is here: the window, the process of the host, its
//! pipe, dialogs, notifications and the keychain. Conversations, projects and
//! everything else are the host's, minicoder/host in Python, and how they look is
//! the page's, ui/. Both work without this program, with a browser.
//!
//! The page is trusted less than this program. It shows text that a model wrote, so
//! it gets the few commands below and nothing of Tauri's own (no capabilities),
//! and it cannot name a file: paths come from the system's dialog or from a drop.
#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

mod host;
mod keychain;

use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering};
use std::sync::Mutex;

use serde::Serialize;
use serde_json::{json, Value};
use tauri::ipc::{Channel, Response};
use tauri::webview::NewWindowResponse;
use tauri::{AppHandle, DragDropEvent, Manager, RunEvent, State, WebviewUrl, WebviewWindowBuilder, WindowEvent};
use tauri_plugin_dialog::{DialogExt, MessageDialogButtons};
use tauri_plugin_window_state::StateFlags;

use host::Host;

const MAX_DROPPED: u64 = 50_000_000; // as in minicoder/attachments.py

struct Shell {
    host: Host,
    /// Files that were dropped on the window. The page knows them by their place in this list.
    dropped: Mutex<Vec<PathBuf>>,
    /// conversations that would be interrupted
    busy: AtomicUsize,
    /// The page says so. For the few words that are not on the page
    english: AtomicBool,
}

impl Shell {
    fn say(&self, chinese: &str, english: &str) -> String {
        if self.english.load(Ordering::Relaxed) { english } else { chinese }.into()
    }
}

// -- commands of the page. `async`: on a thread, because they wait for something -----------

/// Start the host, or go on with the one that runs: the page has been loaded again.
#[tauri::command(async)]
fn connect(shell: State<Shell>, app: AppHandle, channel: Channel<Value>) -> Result<(), String> {
    shell.host.connect(&app, channel)
}

#[tauri::command(async)]
fn send(shell: State<Shell>, line: &str) -> Result<(), String> {
    shell.host.page_says(line)
}

#[tauri::command(async)]
fn pick_folder(shell: State<Shell>, app: AppHandle, window: tauri::WebviewWindow) -> Result<Value, String> {
    let Some(folder) =
        app.dialog().file().set_parent(&window).set_title(shell.say("打开文件夹", "Open a folder")).blocking_pick_folder()
    else {
        return Ok(Value::Null);
    };
    let path = folder.into_path().map_err(|e| e.to_string())?;
    shell.host.ask("add_project", json!({ "path": path }))
}

/// Add or change a model service. The host gets the key through the pipe and writes it
/// down nowhere; the engines get it as a variable. Only the keychain keeps it.
#[tauri::command(async)]
fn save_provider(shell: State<Shell>, provider: Value, key: Option<String>, activate: bool) -> Result<Value, String> {
    let key = key.map(|k| k.trim().to_string()).filter(|k| !k.is_empty());
    let mut settings = shell.host.ask("save_provider", json!({ "provider": provider, "key": key, "activate": activate }))?;
    // the key of the environment, if its service was copied. Not for the page
    let copied = settings.as_object_mut().and_then(|s| s.remove("keep_key")).and_then(|k| k.as_str().map(String::from));
    if let Some(key) = key.or(copied) {
        let id = settings["saved"].as_str().unwrap_or_default();
        if let Err(why) = keychain::store(id, Some(&key)) {
            let said = shell.say(
                "配置已保存，但 API Key 没能存进系统的钥匙串，所以 key 只在这次有效：",
                "Saved, but the API key could not go into the keychain of the system, so it holds only until you quit: ",
            );
            settings["key_problem"] = format!("{said}{why}").into();
        }
    }
    Ok(settings)
}

#[tauri::command(async)]
fn remove_provider(shell: State<Shell>, id: &str) -> Result<Value, String> {
    let settings = shell.host.ask("remove_provider", json!({ "provider_id": id }))?;
    keychain::store(id, None).map(|()| settings)
}

fn dropped(shell: &Shell, id: usize) -> Result<PathBuf, String> {
    shell.dropped.lock().unwrap().get(id).cloned().ok_or_else(|| "no such file".into())
}

/// A document goes straight to the host.
#[tauri::command(async)]
fn attach_dropped(shell: State<Shell>, session_id: &str, id: usize) -> Result<Value, String> {
    shell.host.ask("attach_file", json!({ "session_id": session_id, "path": dropped(&shell, id)? }))
}

/// A picture is first made smaller, which the page can do.
#[tauri::command(async)]
fn read_dropped(shell: State<Shell>, id: usize) -> Result<Response, String> {
    let path = dropped(&shell, id)?;
    let size = path.metadata().map_err(|e| e.to_string())?.len();
    if size > MAX_DROPPED {
        return Err("too large".into());
    }
    std::fs::read(path).map(Response::new).map_err(|e| e.to_string())
}

#[tauri::command(async)]
fn notify(app: AppHandle, title: String, body: String, session_id: String) {
    let mut note = notify_rust::Notification::new();
    note.summary(&title).body(&body.replace('&', "&amp;").replace('<', "&lt;")); // may contain markup on Linux
    #[cfg(target_os = "linux")]
    note.appname("MiniCoder").icon("minicoder-desktop").action("default", &app.state::<Shell>().say("打开", "Open"));
    #[cfg(target_os = "macos")]
    let _ = notify_rust::set_application(&app.config().identifier);
    #[cfg(windows)]
    note.app_id(&app.config().identifier);
    std::thread::spawn(move || {
        let Ok(shown) = note.show() else { return };
        let _ = shown.wait_for_response(|response: &notify_rust::NotificationResponse| {
            if response.is_default_action() {
                show(&app);
                app.state::<Shell>().host.tell_page(json!({ "type": "show_session", "session_id": session_id }));
            }
        });
    });
}

#[tauri::command(async)]
fn open_link(url: &str) -> Result<(), String> {
    let address = tauri::Url::parse(url).map_err(|e| e.to_string())?;
    if !["http", "https", "mailto"].contains(&address.scheme()) {
        return Err(format!("not opened: {url}"));
    }
    let mut last = "no program to open it".to_string();
    for mut command in open::commands(address.as_str()) {
        match host::outside(&mut command).spawn() {
            Ok(mut child) => {
                std::thread::spawn(move || child.wait()); // or a zombie would stay
                return Ok(());
            }
            Err(e) => last = e.to_string(),
        }
    }
    Err(last)
}

/// Show a file in the file manager. Not open it: that would run some of them.
#[tauri::command(async)]
fn reveal(path: &Path) -> Result<(), String> {
    tauri_plugin_opener::reveal_item_in_dir(path).map_err(|e| e.to_string())
}

/// The page draws the title bar, so it has the buttons that belong there.
#[tauri::command]
fn window_action(window: tauri::WebviewWindow, action: &str) -> Result<(), String> {
    match action {
        "minimize" => window.minimize(),
        "maximize" if window.is_maximized().unwrap_or(false) => window.unmaximize(),
        "maximize" => window.maximize(),
        "close" => window.close(), // asks first if something is running
        "drag" => window.start_dragging(),
        _ => return Err("no such action".into()),
    }
    .map_err(|e| e.to_string())
}

#[tauri::command]
fn set_busy(shell: State<Shell>, count: usize) {
    shell.busy.store(count, Ordering::Relaxed);
}

#[tauri::command]
fn set_language(shell: State<Shell>, language: &str) {
    shell.english.store(language == "en", Ordering::Relaxed);
}

// -- the window --------------------------------------------------------------------------

fn show(app: &AppHandle) {
    if let Some(window) = app.get_webview_window("main") {
        let _ = window.unminimize();
        let _ = window.show();
        #[cfg(not(target_os = "linux"))]
        let _ = window.set_focus();
        // set_focus() gives the time of the last click in this window. If the user has
        // been in another one since, as with a click on a notification, the window
        // manager takes that for a program that pushes itself to the front
        #[cfg(target_os = "linux")]
        let _ = app.run_on_main_thread(move || {
            if let Ok(window) = window.gtk_window() {
                use gtk::prelude::GtkWindowExt;
                window.present_with_time((gtk::glib::monotonic_time() / 1000) as u32);
                // the clock of X servers
            }
        });
    }
}

#[derive(Serialize)]
struct Dropped {
    id: usize,
    name: String,
    size: u64,
}

fn files_dropped(shell: &Shell, paths: &[PathBuf]) {
    let mut known = shell.dropped.lock().unwrap();
    let files: Vec<Dropped> = paths
        .iter()
        .map(|path| {
            known.push(path.clone());
            Dropped {
                id: known.len() - 1,
                name: path.file_name().unwrap_or_default().to_string_lossy().into(),
                size: path.metadata().map_or(0, |m| m.len()),
            }
        })
        .collect();
    shell.host.tell_page(json!({ "type": "dropped", "files": files }));
}

fn window_event(app: &AppHandle, event: &WindowEvent) {
    let shell = app.state::<Shell>();
    match event {
        // on Linux a page is not told what was dropped, so it goes through here
        WindowEvent::DragDrop(DragDropEvent::Enter { .. }) => shell.host.tell_page(json!({ "type": "drag", "over": true })),
        WindowEvent::DragDrop(DragDropEvent::Leave) => shell.host.tell_page(json!({ "type": "drag", "over": false })),
        WindowEvent::DragDrop(DragDropEvent::Drop { paths, .. }) => {
            shell.host.tell_page(json!({ "type": "drag", "over": false }));
            files_dropped(&shell, paths);
        }
        WindowEvent::CloseRequested { api, .. } => {
            let busy = shell.busy.load(Ordering::Relaxed);
            if busy == 0 {
                return;
            }
            api.prevent_close();
            let app = app.clone();
            app.dialog()
                .message(shell.say(
                    &format!("还有 {busy} 个对话在运行。退出会中断它们，已经说过的话都会保留。"),
                    &format!(
                        "Conversations that are still running: {busy}. Quitting interrupts them. What has been said is kept."
                    ),
                ))
                .title(shell.say("退出 MiniCoder", "Quit MiniCoder"))
                .buttons(MessageDialogButtons::OkCancelCustom(shell.say("退出", "Quit"), shell.say("取消", "Cancel")))
                .show(move |yes| {
                    if yes {
                        app.exit(0)
                    }
                });
        }
        _ => {}
    }
}

/// What of the window is the same at the next start. Not DECORATIONS, which would bring
/// the title bar back. On Linux not the place either: without a frame, what is saved is a
/// little off what is set, so the window would climb with every start.
fn remembered() -> StateFlags {
    let flags = StateFlags::all() - StateFlags::DECORATIONS;
    if cfg!(target_os = "linux") {
        flags - StateFlags::POSITION
    } else {
        flags
    }
}

fn main() {
    let image = host::go_where_started();
    #[cfg(target_os = "linux")]
    host::set_overlay_scrolling();
    let app = tauri::Builder::default()
        // first of all: a second start ends here and shows the window of the first
        .plugin(tauri_plugin_single_instance::init(|app, _, cwd| {
            show(app);
            let app = app.clone();
            std::thread::spawn(move || {
                // started in a terminal: the user means that folder. From an icon it is the home directory
                let host = &app.state::<Shell>().host;
                if let Ok(project) = host.ask("add_project", json!({ "path": cwd, "chosen": false })) {
                    if project["contains_home"] == false {
                        host.tell_page(json!({ "type": "show_project", "path": project["path"] }));
                    }
                }
            });
        }))
        .plugin(tauri_plugin_window_state::Builder::default().with_state_flags(remembered()).build())
        .plugin(tauri_plugin_dialog::init())
        .manage(Shell {
            host: Host::default(),
            dropped: Mutex::default(),
            busy: AtomicUsize::new(0),
            english: AtomicBool::new(false),
        })
        .invoke_handler(tauri::generate_handler![
            connect,
            send,
            pick_folder,
            save_provider,
            remove_provider,
            attach_dropped,
            read_dropped,
            notify,
            open_link,
            reveal,
            window_action,
            set_busy,
            set_language
        ])
        .setup(move |app| {
            if let Some(image) = image {
                std::env::set_current_dir(image)?;
            }
            WebviewWindowBuilder::new(app, "main", WebviewUrl::App("index.html".into()))
                .title("MiniCoder")
                .inner_size(1280.0, 820.0)
                .min_inner_size(400.0, 480.0)
                .decorations(cfg!(target_os = "macos"))
                // a link in a reply must not replace the page, which has no "back"
                .on_navigation(|to| to.scheme() == "tauri" || to.host_str() == Some("tauri.localhost"))
                .on_new_window(|_, _| NewWindowResponse::Deny)
                .on_document_title_changed(|window, title| {
                    let _ = window.set_title(&title);
                })
                .build()?;
            Ok(())
        })
        .on_window_event(|window, event| window_event(window.app_handle(), event))
        .build(tauri::generate_context!())
        .expect("cannot create the window");
    app.run(|app, event| {
        if let RunEvent::Exit = event {
            app.state::<Shell>().host.stop();
        }
    });
}
