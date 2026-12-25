//! The desktop window of Pocket Harness.
//!
//! Only what needs the system is here: the window, the process of the host, its
//! pipe, dialogs, notifications and the keychain. Conversations, projects and
//! everything else are the host's, pocket_harness/host in Python, and how they look is
//! the page's, ui/. Both work without this program, with a browser.
//!
//! The page is trusted less than this program. It shows text that a model wrote, so
//! it gets the few commands below and nothing of Tauri's own (no capabilities),
//! and it cannot name a file: paths come from the system's dialog or from a drop.
#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

mod host;
mod job;
mod keychain;
mod pty;
mod terminal;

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

const MAX_DROPPED: u64 = 50_000_000; // as in pocket_harness/attachments.py

struct Shell {
    host: Host,
    /// Files that were dropped on the window. The page knows them by their place in this list.
    dropped: Mutex<Vec<PathBuf>>,
    /// conversations that would be interrupted
    busy: AtomicUsize,
    /// The page says so. For the few words that are not on the page
    english: AtomicBool,
    /// The folder that the user picked last and that is not a project yet: create_project makes it one
    picked: Mutex<Option<PathBuf>>,
    /// in the panel, see pty.rs
    terminals: pty::Terminals,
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
    let found = shell.host.ask("check_folder", json!({ "path": path }))?;
    if found["known"] == Value::Bool(true) {
        // it is a project already: open it, without asking again
        let opened = shell.host.ask("add_project", json!({ "path": found["path"] }))?;
        return Ok(json!({ "known": true, "path": opened["path"], "contains_home": opened["contains_home"] }));
    }
    // not a project yet: the page asks for its name and memory first, see create_project
    *shell.picked.lock().map_err(|e| e.to_string())? = Some(PathBuf::from(found["path"].as_str().unwrap_or_default()));
    Ok(found)
}

/// Make the folder that pick_folder found a project. The page cannot name another one.
#[tauri::command(async)]
fn create_project(shell: State<Shell>, name: String, memory: bool) -> Result<Value, String> {
    let path = shell.picked.lock().map_err(|e| e.to_string())?.take().ok_or("no folder was picked")?;
    shell.host.ask("add_project", json!({ "path": path, "name": name, "memory": memory }))
}

/// The skills in a folder that the user picks, for them to read before one is installed. Null: they picked none.
#[tauri::command(async)]
fn pick_skills(shell: State<Shell>, app: AppHandle, window: tauri::WebviewWindow) -> Result<Value, String> {
    let title = shell.say("选择技能所在的文件夹", "Choose the folder with the skills");
    match app.dialog().file().set_parent(&window).set_title(title).blocking_pick_folder() {
        Some(folder) => shell.host.ask("skills_in_folder", json!({ "path": folder.into_path().map_err(|e| e.to_string())? })),
        None => Ok(Value::Null),
    }
}

/// The same for plugins.
#[tauri::command(async)]
fn pick_plugins(shell: State<Shell>, app: AppHandle, window: tauri::WebviewWindow) -> Result<Value, String> {
    let title = shell.say("选择插件所在的文件夹", "Choose the folder with the plugins");
    match app.dialog().file().set_parent(&window).set_title(title).blocking_pick_folder() {
        Some(folder) => shell.host.ask("plugins_in_folder", json!({ "path": folder.into_path().map_err(|e| e.to_string())? })),
        None => Ok(Value::Null),
    }
}

/// U13: a terminal in the panel, in the folder where the conversation works. The host says which
/// folder that is: the page names neither a folder nor a program, see pty.rs.
#[tauri::command(async)]
fn terminal_open(
    shell: State<Shell>,
    session_id: String,
    cols: u16,
    rows: u16,
    output: Channel<Response>,
) -> Result<Value, String> {
    let found = shell.host.ask("terminal_folder", json!({ "session_id": session_id }))?;
    let folder = found["path"].as_str().ok_or("no folder")?;
    let mut opened = shell.terminals.open(Path::new(folder), cols, rows, output)?;
    opened["cwd"] = json!(folder);
    Ok(opened)
}

#[tauri::command]
fn terminal_write(shell: State<Shell>, id: u32, data: &str) -> Result<(), String> {
    shell.terminals.write(id, data)
}

#[tauri::command]
fn terminal_resize(shell: State<Shell>, id: u32, cols: u16, rows: u16) -> Result<(), String> {
    shell.terminals.resize(id, cols, rows)
}

#[tauri::command]
fn terminal_close(shell: State<Shell>, id: u32) {
    shell.terminals.close(id);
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
fn notify(app: AppHandle, title: String, body: String, session_id: String, urgent: bool) {
    if let (true, Some(window)) = (urgent, app.get_webview_window("main")) {
        let _ = window.request_user_attention(Some(tauri::UserAttentionType::Critical));
    }
    let mut note = notify_rust::Notification::new();
    note.summary(&title).body(&body.replace('&', "&amp;").replace('<', "&lt;")); // may contain markup on Linux
    #[cfg(target_os = "linux")]
    note.appname("Pocket Harness").icon("pocket-harness-desktop").action("default", &app.state::<Shell>().say("打开", "Open"));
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
        #[cfg(windows)]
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
                .title(shell.say("退出 Pocket Harness", "Quit Pocket Harness"))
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
            picked: Mutex::default(),
            terminals: pty::Terminals::default(),
        })
        .invoke_handler(tauri::generate_handler![
            connect,
            send,
            pick_folder,
            create_project,
            pick_skills,
            pick_plugins,
            terminal_open,
            terminal_write,
            terminal_resize,
            terminal_close,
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
                .title("Pocket Harness")
                .inner_size(1280.0, 820.0)
                .min_inner_size(400.0, 480.0)
                .decorations(false)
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
            app.state::<Shell>().terminals.close_all();
            app.state::<Shell>().host.stop();
        }
    });
}
