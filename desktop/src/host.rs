//! The host process, `pocket-harness-host`, and the pipe to it: JSON lines, as
//! pocket_harness/host/sessions.py describes them. They pass through as they are. Only
//! two things are looked at: what the page asks for, because some methods are
//! not for it, and the answers to what this program has asked for itself.
//!
//! The pipe is also what ends the host. When this process is gone, in whatever way,
//! the system closes its stdin, and the host stops its conversations and exits.

use std::collections::{HashMap, VecDeque};
use std::ffi::OsString;
use std::io::{BufRead, BufReader, IsTerminal, Write};
use std::path::{Path, PathBuf};
use std::process::{Child, ChildStdin, Command, Stdio};
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::mpsc::{sync_channel, SyncSender};
use std::sync::{Arc, Mutex, OnceLock};
use std::time::{Duration, Instant};

use serde::Deserialize;
use serde_json::{json, Value};
use tauri::ipc::Channel;
use tauri::{AppHandle, Manager};

use crate::keychain;

/// What the page may ask for. Not attach_file, skills_in_folder, plugins_in_folder, add_project and set_keys: with
/// them it could read any file, and choose the folder in which commands run unasked. And
/// save_provider and remove_provider are commands of main.rs, which keep the keys.
const METHODS: &[&str] = &[
    "open_session",
    "mcp_config",
    "save_mcp_server",
    "change_mcp_server",
    "remove_mcp_server",
    "paste_mcp",
    "agree_project_mcp",
    "set_skill",
    "new_skill",
    "delete_skill",
    "skills_online",
    "install_skills",
    "forget_skills",
    "plugins",
    "plugins_online",
    "install_plugins",
    "forget_plugins",
    "set_plugin",
    "delete_plugin",
    "rename_session",
    "pin_session",
    "archive_session",
    "delete_preview",
    "delete_session",
    "project_preview",
    "restore_project",
    "fork_preview",
    "fork_session",
    "project_settings",
    "save_project",
    "forget_memory",
    "forget_project",
    "unwatch",
    "close_session",
    "projects",
    "remove_project",
    "changes",
    "revert_file",
    "branch",
    "show_file",
    "show_picture",
    "locate",
    "read_table",
    "find_files",
    "list_folder",
    "task_log",
    "skills",
    "skipped_skills",
    "project_branch",
    "browser_watch",
    "browser_go",
    "browser_dialog",
    "browser_extent",
    "browser_copy",
    "browser_close",
    "browser_forget",
    "browser_pick",
    "browser_show",
    "browser_reveal",
    "browser_control",
    "browser_continue",
    "browser_picture",
    "server_options",
    "server_start",
    "server_log",
    "server_stop",
    "worktree",
    "remove_worktree",
    "settings",
    "save_settings",
    "rules",
    "remove_rule",
    "activate_provider",
    "test_provider",
    "refresh_models",
    "restore_environment",
    "detect_search",
    "instructions",
    "save_instructions",
    "upload",
    "attach_draft",
    "picture",
];
const COMMANDS: [&str; 27] = [
    "check_version",
    "finish_task",
    "user_message",
    "mcp_reconnect",
    "remember",
    "withdraw_message",
    "send_now",
    "approval_response",
    "question_response",
    "question_hold",
    "interrupt",
    "set_plan_mode",
    "set_mode",
    "set_model",
    "set_effort",
    "set_executor",
    "board_post",
    "set_goal",
    "allow_once",
    "compact",
    "undo",
    "undo_turn",
    "rewind",
    "stop_task",
    "to_background",
    "side_question",
    "browser_input",
];
const OURS: &str = "shell-"; // the IDs of our own requests; the page has numbers
const PATIENCE: Duration = Duration::from_secs(20); // the host gives its engines up to 16

#[derive(Default)]
pub struct Host {
    process: Mutex<Option<Process>>,
    link: Arc<Link>,
    requests: AtomicU64,
}

struct Process {
    child: Child,
    stdin: ChildStdin,
}

/// Shared with the thread that reads what the host says.
#[derive(Default)]
struct Link {
    page: Mutex<Page>,
    waiting: Mutex<HashMap<String, SyncSender<Result<Value, String>>>>,
}

#[derive(Default)]
struct Page {
    channel: Option<Channel<Value>>,
    /// the last message of these kinds, for a page that is loaded again: the host says them only once
    connected: Option<String>,
    sessions: Option<String>,
}

#[derive(Deserialize)]
struct Head {
    #[serde(rename = "type")]
    kind: String,
    id: Option<Value>,
}

impl Host {
    pub fn connect(&self, app: &AppHandle, channel: Channel<Value>) -> Result<(), String> {
        let mut process = self.process.lock().unwrap();
        let runs = process.as_mut().is_some_and(|p| matches!(p.child.try_wait(), Ok(None)));
        {
            let mut page = self.link.page.lock().unwrap();
            if !runs {
                *page = Page::default();
            }
            for line in [&page.connected, &page.sessions].into_iter().flatten() {
                let _ = channel.send(json!({ "host": line }));
            }
            page.channel = Some(channel);
        }
        if runs {
            return Ok(());
        }
        // before the host can say anything: the first conversation must not start without it
        let keys = keychain::load();
        let mut started = self.start(app)?;
        if !keys.is_empty() {
            let line = json!({ "type": "request", "id": format!("{OURS}keys"), "method": "set_keys", "keys": keys });
            writeln!(started.stdin, "{line}").map_err(|e| e.to_string())?;
        }
        *process = Some(started);
        Ok(())
    }

    fn start(&self, app: &AppHandle) -> Result<Process, String> {
        let mut command = program(app);
        let name = command.get_program().to_string_lossy().into_owned();
        if let Some(folder) = STARTED_IN.get() {
            command.current_dir(folder);
        }
        if cfg!(unix) && !std::io::stdin().is_terminal() {
            command.arg("--login-path"); // from an icon
        }
        #[cfg(windows)]
        std::os::windows::process::CommandExt::creation_flags(&mut command, 0x0800_0000); // CREATE_NO_WINDOW
        let mut child = outside(&mut command)
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped())
            .spawn()
            .map_err(|e| format!("{name}: {e}"))?;
        // Windows: it and all it starts end with us, however we end. Elsewhere its stdin does that
        if let Err(problem) = crate::job::hold(&child) {
            eprintln!("{problem}");
        }
        let (stdin, stdout, stderr) = (child.stdin.take().unwrap(), child.stdout.take().unwrap(), child.stderr.take().unwrap());
        let last_words = Arc::new(Mutex::new(VecDeque::new()));
        let words = last_words.clone();
        std::thread::spawn(move || {
            for line in lines(stderr) {
                eprintln!("{line}");
                let mut words = words.lock().unwrap();
                words.push_back(line);
                if words.len() > 20 {
                    words.pop_front();
                }
            }
        });
        let (link, app) = (self.link.clone(), app.clone());
        std::thread::spawn(move || {
            for line in lines(stdout) {
                link.heard(line);
            }
            let code = app.state::<crate::Shell>().host.reap();
            std::thread::sleep(Duration::from_millis(100)); // for the other thread
            let stderr = Vec::from(last_words.lock().unwrap().clone()).join("\n");
            link.ended(code, &stderr);
        });
        Ok(Process { child, stdin })
    }

    /// Wait for the process that has closed its stdout. Its exit code, if it had one.
    fn reap(&self) -> Option<i32> {
        let mut process = self.process.lock().unwrap();
        let code = process.as_mut()?.child.wait().ok()?.code();
        *process = None;
        code
    }

    /// A line from the page, if it may say that.
    pub fn page_says(&self, line: &str) -> Result<(), String> {
        let message: Value = serde_json::from_str(line).map_err(|e| e.to_string())?;
        let field = |name: &str| message.get(name).and_then(Value::as_str).unwrap_or_default();
        let allowed = match field("type") {
            "request" => METHODS.contains(&field("method")) && message["id"].is_number(),
            kind => COMMANDS.contains(&kind),
        };
        if !allowed {
            return Err("not for the page".into());
        }
        // written anew, not passed on: the text may have a line break with a second message behind it
        self.write(&message)
    }

    /// A request of our own.
    pub fn ask(&self, method: &str, mut message: Value) -> Result<Value, String> {
        let id = format!("{OURS}{}", self.requests.fetch_add(1, Ordering::Relaxed));
        message["type"] = "request".into();
        message["id"] = id.clone().into();
        message["method"] = method.into();
        let (answer, answered) = sync_channel(1);
        self.link.waiting.lock().unwrap().insert(id.clone(), answer);
        let result = self.write(&message).and_then(|()| {
            answered.recv_timeout(Duration::from_secs(60)).unwrap_or_else(|_| Err("no answer from the host".into()))
        });
        self.link.waiting.lock().unwrap().remove(&id);
        result
    }

    fn write(&self, message: &Value) -> Result<(), String> {
        let mut process = self.process.lock().unwrap();
        let stdin = &mut process.as_mut().ok_or("the host is not running")?.stdin;
        writeln!(stdin, "{message}").and_then(|()| stdin.flush()).map_err(|e| e.to_string())
    }

    pub fn tell_page(&self, event: Value) {
        self.link.send(json!({ "shell": event }));
    }

    /// The window is closed: let the host save everything and go.
    pub fn stop(&self) {
        self.link.page.lock().unwrap().channel = None;
        let Some(Process { mut child, stdin }) = self.process.lock().unwrap().take() else { return };
        drop(stdin);
        let began = Instant::now();
        while matches!(child.try_wait(), Ok(None)) {
            if began.elapsed() > PATIENCE {
                let _ = child.kill();
                let _ = child.wait();
                return;
            }
            std::thread::sleep(Duration::from_millis(20));
        }
    }
}

impl Link {
    fn heard(&self, line: String) {
        let Ok(head) = serde_json::from_str::<Head>(&line) else { return };
        if let Some(id) = head.id.as_ref().and_then(Value::as_str).filter(|id| id.starts_with(OURS)) {
            let Ok(mut message) = serde_json::from_str::<Value>(&line) else { return };
            if let Some(answer) = self.waiting.lock().unwrap().remove(id) {
                let _ = answer.send(match message.get("error").and_then(Value::as_str) {
                    Some(error) => Err(error.into()),
                    None => Ok(message["result"].take()),
                });
            }
            return;
        }
        let mut page = self.page.lock().unwrap();
        if let Some(channel) = &page.channel {
            let _ = channel.send(json!({ "host": line }));
        }
        match head.kind.as_str() {
            "connected" => page.connected = Some(line),
            "sessions" => page.sessions = Some(line),
            _ => {}
        }
    }

    fn send(&self, message: Value) {
        if let Some(channel) = &self.page.lock().unwrap().channel {
            let _ = channel.send(message);
        }
    }

    fn ended(&self, code: Option<i32>, stderr: &str) {
        self.waiting.lock().unwrap().clear(); // whoever waits hears that nobody will answer
        self.send(json!({ "ended": { "code": code, "stderr": stderr } }));
    }
}

fn lines(stream: impl std::io::Read) -> impl Iterator<Item = String> {
    let mut reader = BufReader::with_capacity(1 << 16, stream);
    std::iter::from_fn(move || {
        let mut line = Vec::new();
        match reader.read_until(b'\n', &mut line) {
            Ok(n) if n > 0 => Some(String::from_utf8_lossy(&line).trim_end().to_string()),
            _ => None,
        }
    })
}

// -- how it is started -----------------------------------------------------------------------

/// The installed program brings a Python of its own, with pocket_harness in it. Without
/// one, in a checkout, `pocket-harness-host` is looked for in PATH, and then in a `.venv`
/// next to the checkout or above it: a program built there opens from an icon too,
/// where nobody has activated anything.
fn program(app: &AppHandle) -> Command {
    if let Some(named) = std::env::var_os("MINICODER_HOST") {
        return Command::new(named);
    }
    // before `runtime`: that is a copy, made when a package was last built, and would answer with old code
    let exe = std::env::current_exe().ok();
    if let Some(host) = exe.as_deref().and_then(host_of_checkout) {
        return Command::new(host);
    }
    let python = app.path().resource_dir().ok().map(|dir| python_in(&dir.join("runtime")));
    if let Some(python) = python.filter(|p| p.is_file()) {
        let mut command = Command::new(python);
        // -I: not the packages that PYTHONPATH or the user's home directory offer
        command.args(["-I", "-c", "from pocket_harness.host.pipe import main; main()"]);
        return command;
    }
    Command::new(host_in_checkout(exe.as_deref(), std::env::var_os("PATH")).unwrap_or_else(|| HOST.into()))
}

const HOST: &str = if cfg!(windows) { "pocket-harness-host.exe" } else { "pocket-harness-host" };

/// `pocket-harness-host` from PATH, else from the `.venv` of a folder that holds the program.
fn host_in_checkout(exe: Option<&Path>, path: Option<OsString>) -> Option<PathBuf> {
    let in_path = path.iter().flat_map(std::env::split_paths).map(|dir| dir.join(HOST)).find(|p| p.is_file());
    in_path.or_else(|| {
        let bin = if cfg!(windows) { "Scripts" } else { "bin" };
        exe?.ancestors().skip(1).map(|dir| dir.join(".venv").join(bin).join(HOST)).find(|p| p.is_file())
    })
}

/// The host in the `.venv` of the checkout that this program was built in, if it still lies where cargo has
/// put it: <checkout>/desktop/target/release/<program>.
fn host_of_checkout(exe: &Path) -> Option<PathBuf> {
    let root = exe.ancestors().nth(4)?;
    if !root.join("pyproject.toml").is_file() || !root.join("desktop").join("Cargo.toml").is_file() {
        return None;
    }
    host_in_checkout(Some(exe), None)
}

fn python_in(runtime: &Path) -> PathBuf {
    runtime.join(if cfg!(windows) { "python.exe" } else { "bin/python3" })
}

static STARTED_IN: OnceLock<PathBuf> = OnceLock::new();

/// The folder in which the program is started is the first project. From an icon
/// that is the home directory, which the host leaves out, or on Windows where
/// the program lives. An AppImage goes into itself and says where it was before.
///
/// Returns where an AppImage has to go back to: the WebKit in it looks there for its
/// other programs. Until then the folder is right for the first instance to hear of.
pub fn go_where_started() -> Option<PathBuf> {
    let cwd = std::env::current_dir().ok();
    let own = std::env::current_exe().ok().and_then(|exe| Some(exe.parent()?.to_path_buf()));
    let image = cfg!(target_os = "linux") && std::env::var_os("APPDIR").is_some();
    let folder = match image {
        true => std::env::var_os("OWD").map(PathBuf::from).or_else(std::env::home_dir),
        false if cwd == own => std::env::home_dir(),
        false => cwd.clone(),
    }?;
    let _ = std::env::set_current_dir(&folder);
    let _ = STARTED_IN.set(folder);
    cwd.filter(|_| image)
}

static SCROLLING: Mutex<Option<OsString>> = Mutex::new(None);

/// MATE turns these off for every program. WebKitGTK then draws the bar under a
/// code block on top of the next line.
#[cfg(target_os = "linux")]
pub fn set_overlay_scrolling() {
    *SCROLLING.lock().unwrap() = std::env::var_os("GTK_OVERLAY_SCROLLING");
    std::env::set_var("GTK_OVERLAY_SCROLLING", "1");
}

/// A program that is not a part of this one gets the environment that we were started
/// with. An AppImage changes it, so that this program finds the libraries it
/// brings along; git, python or a browser would then load the wrong ones.
pub fn outside(command: &mut Command) -> &mut Command {
    for (name, value) in outside_env() {
        match value {
            Some(value) => command.env(name, value),
            None => command.env_remove(name),
        };
    }
    command
}

/// What outside() changes in the environment: a variable gets this value, or None: it goes.
/// Also for the terminal in the panel, which is started in another way (pty.rs).
pub fn outside_env() -> Vec<(OsString, Option<OsString>)> {
    #[allow(unused_mut)]
    let mut changes = vec![];
    #[cfg(target_os = "linux")]
    {
        changes.push(("GTK_OVERLAY_SCROLLING".into(), SCROLLING.lock().unwrap().clone()));
        if let Some(image) = std::env::var_os("APPDIR").filter(|dir| !dir.is_empty()) {
            for (name, value) in without(&image.to_string_lossy(), std::env::vars()) {
                changes.push((name.into(), value.map(OsString::from)));
            }
        }
    }
    changes
}

/// Variables that mention the image: without those parts, or not at all.
#[cfg(target_os = "linux")]
fn without(image: &str, variables: impl Iterator<Item = (String, String)>) -> Vec<(String, Option<String>)> {
    variables
        .filter(|(name, value)| value.contains(image) || ["APPIMAGE", "ARGV0", "OWD"].contains(&name.as_str()))
        .map(|(name, value)| {
            let kept: Vec<&str> = value.split(':').filter(|part| !part.is_empty() && !part.contains(image)).collect();
            let gone = kept.is_empty() || !value.contains(image);
            (name, (!gone).then(|| kept.join(":")))
        })
        .collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    fn host() -> Host {
        Host::default()
    }

    #[test]
    fn the_page_may_not_say_everything() {
        for line in [
            r#"{"type": "request", "id": 1, "method": "attach_file", "path": "/etc/passwd"}"#,
            r#"{"type": "request", "id": 1, "method": "add_project", "path": "/"}"#,
            r#"{"type": "request", "id": 1, "method": "set_keys", "keys": {}}"#,
            r#"{"type": "request", "id": 1, "method": "save_provider", "provider": {}}"#,
            r#"{"type": "request", "id": "shell-1", "method": "projects"}"#, // would get the answer to ours
            r#"{"type": "request", "id": 1, "method": ["projects"]}"#,
            r#"{"type": "request", "id": 1, "method": ""}"#,
            r#"{"type": "request", "id": 1}"#,
            r#"{"type": "shutdown"}"#,
            r#"{"type": "request", "method": "projects", "id": 1, "method": "set_keys"}"#,
            r#"["request"]"#,
            "",
        ] {
            assert_ne!(host().page_says(line), Err("the host is not running".into()), "{line}");
        }
        for line in [r#"{"type": "request", "id": 1, "method": "projects"}"#, r#"{"type": "interrupt", "session_id": "s"}"#] {
            assert_eq!(host().page_says(line), Err("the host is not running".into()), "{line}");
        }
    }

    #[test]
    fn answers_to_our_requests_do_not_reach_the_page() {
        let link = Link::default();
        let (answer, answered) = sync_channel(1);
        link.waiting.lock().unwrap().insert("shell-7".into(), answer);
        link.heard(r#"{"type": "response", "id": "shell-7", "result": {"path": "/x"}}"#.into());
        assert_eq!(answered.recv().unwrap().unwrap()["path"], "/x");
        link.heard(r#"{"type": "connected", "cwd": "/w"}"#.into());
        link.heard(r#"{"type": "sessions", "sessions": []}"#.into());
        let page = link.page.lock().unwrap();
        assert!(page.connected.is_some() && page.sessions.is_some());
    }

    #[test]
    fn whoever_waits_hears_that_the_host_is_gone() {
        let link = Link::default();
        let (answer, answered) = sync_channel::<Result<Value, String>>(1);
        link.waiting.lock().unwrap().insert("shell-1".into(), answer);
        link.ended(Some(1), "");
        assert!(answered.recv().is_err());
    }

    #[cfg(target_os = "linux")]
    #[test]
    fn programs_get_the_environment_from_before_the_appimage() {
        let set = |pairs: &[(&str, &str)]| pairs.iter().map(|(k, v)| (k.to_string(), v.to_string())).collect::<Vec<_>>();
        let found: HashMap<_, _> = without(
            "/tmp/.mount_x",
            set(&[
                ("PATH", "/tmp/.mount_x/usr/bin:/usr/bin:/bin"),
                ("GTK_PATH", "/tmp/.mount_x/usr/lib/gtk-3.0"),
                ("HOME", "/home/me"),
                ("APPIMAGE", "/home/me/Pocket_Harness.AppImage"),
                ("XDG_DATA_DIRS", "/tmp/.mount_x/usr/share:/usr/share"),
                ("EMPTY", ""),
            ])
            .into_iter(),
        )
        .into_iter()
        .collect();
        assert_eq!(found["PATH"].as_deref(), Some("/usr/bin:/bin"));
        assert_eq!(found["XDG_DATA_DIRS"].as_deref(), Some("/usr/share"));
        assert_eq!((&found["GTK_PATH"], &found["APPIMAGE"]), (&None, &None));
        assert_eq!(found.len(), 4); // the others stay as they are
    }

    #[test]
    fn a_program_built_in_a_checkout_finds_the_host_in_its_venv() {
        let root = std::env::temp_dir().join(format!("pocket-harness-host-test-{}", std::process::id()));
        let bin = root.join(".venv").join(if cfg!(windows) { "Scripts" } else { "bin" });
        std::fs::create_dir_all(&bin).unwrap();
        std::fs::write(bin.join(HOST), "").unwrap();
        let exe = root.join("repo/desktop/target/release/pocket-harness-desktop");
        assert_eq!(host_in_checkout(Some(&exe), Some("".into())), Some(bin.join(HOST)));
        assert_eq!(host_in_checkout(Some(Path::new("/nowhere/pocket-harness-desktop")), Some("".into())), None);
        // its own checkout, wherever PATH leads and whatever copy lies beside it
        assert_eq!(host_of_checkout(&exe), None); // no checkout yet
        std::fs::create_dir_all(root.join("repo/desktop/target/release/runtime/bin")).unwrap();
        std::fs::write(root.join("repo/pyproject.toml"), "").unwrap();
        std::fs::write(root.join("repo/desktop/Cargo.toml"), "").unwrap();
        assert_eq!(host_of_checkout(&exe), Some(bin.join(HOST)));
        // a package brings its own
        assert_eq!(host_of_checkout(&root.join("repo/desktop/target/release/bundle/app/pocket-harness-desktop")), None);
        // PATH comes first
        let other = root.join("other");
        std::fs::create_dir_all(&other).unwrap();
        std::fs::write(other.join(HOST), "").unwrap();
        assert_eq!(host_in_checkout(Some(&exe), Some(other.clone().into_os_string())), Some(other.join(HOST)));
        let _ = std::fs::remove_dir_all(&root);
    }
}
