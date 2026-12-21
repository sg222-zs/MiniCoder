//! U13: the terminal in the panel. A shell in a pseudo-terminal, in the folder of a conversation.
//!
//! The page names the conversation and the host says which folder that is (terminal_folder):
//! the page chooses neither the folder nor the program, and it gets no command run that the
//! user has not typed. What is typed here is the user's own: no sandbox, no undo, and no key of
//! a model service is added to its environment. Output goes to the page as raw bytes; the page
//! keeps them, so a terminal goes on when its tab is closed and is shown again (store.ts).
//! It ends with Pocket Harness: closing the pseudo-terminal ends the shell.

use std::collections::HashMap;
use std::io::{Read, Write};
use std::path::Path;
use std::sync::atomic::{AtomicU32, Ordering};
use std::sync::Mutex;

use portable_pty::{native_pty_system, Child, CommandBuilder, MasterPty, PtySize};
use serde_json::{json, Value};
use tauri::ipc::{Channel, Response};

struct Term {
    writer: Box<dyn Write + Send>,
    master: Box<dyn MasterPty + Send>,
    child: Box<dyn Child + Send + Sync>,
}

#[derive(Default)]
pub struct Terminals {
    next: AtomicU32,
    open: Mutex<HashMap<u32, Term>>,
}

fn size(cols: u16, rows: u16) -> PtySize {
    PtySize { rows: rows.clamp(2, 500), cols: cols.clamp(10, 1000), pixel_width: 0, pixel_height: 0 }
}

impl Terminals {
    /// {"id", "shell"}. Output goes to `output`, an empty message when the shell has ended.
    pub fn open(&self, folder: &Path, cols: u16, rows: u16, output: Channel<Response>) -> Result<Value, String> {
        if !folder.is_dir() {
            return Err(format!("the folder is gone: {}", folder.display()));
        }
        let (program, args) = crate::terminal::shell();
        let pair = native_pty_system().openpty(size(cols, rows)).map_err(|e| e.to_string())?;
        let mut command = CommandBuilder::new(&program);
        command.args(&args);
        command.cwd(folder);
        for (name, value) in crate::host::outside_env() {
            match value {
                Some(value) => command.env(name, value),
                None => command.env_remove(name),
            }
        }
        command.env("TERM", "xterm-256color");
        command.env("COLORTERM", "truecolor");
        let child = pair.slave.spawn_command(command).map_err(|e| format!("{}: {e}", program.display()))?;
        drop(pair.slave); // or the end of the shell would not reach the reader
        let mut reader = pair.master.try_clone_reader().map_err(|e| e.to_string())?;
        let writer = pair.master.take_writer().map_err(|e| e.to_string())?;
        let id = self.next.fetch_add(1, Ordering::Relaxed) + 1;
        self.open.lock().map_err(|e| e.to_string())?.insert(id, Term { writer, master: pair.master, child });
        std::thread::spawn(move || {
            let mut buffer = [0u8; 16 * 1024];
            while let Ok(n) = reader.read(&mut buffer) {
                if n == 0 || output.send(Response::new(buffer[..n].to_vec())).is_err() {
                    break;
                }
            }
            let _ = output.send(Response::new(Vec::new())); // the end
        });
        Ok(json!({ "id": id, "shell": program }))
    }

    pub fn write(&self, id: u32, data: &str) -> Result<(), String> {
        let mut open = self.open.lock().map_err(|e| e.to_string())?;
        let term = open.get_mut(&id).ok_or("this terminal has ended")?;
        term.writer.write_all(data.as_bytes()).and_then(|_| term.writer.flush()).map_err(|e| e.to_string())
    }

    pub fn resize(&self, id: u32, cols: u16, rows: u16) -> Result<(), String> {
        let open = self.open.lock().map_err(|e| e.to_string())?;
        open.get(&id).ok_or("this terminal has ended")?.master.resize(size(cols, rows)).map_err(|e| e.to_string())
    }

    pub fn close(&self, id: u32) {
        let gone = self.open.lock().ok().and_then(|mut open| open.remove(&id));
        if let Some(mut term) = gone {
            let _ = term.child.kill();
            std::thread::spawn(move || term.child.wait()); // or a zombie would stay
        }
    }

    pub fn close_all(&self) {
        let ids: Vec<u32> = self.open.lock().map(|open| open.keys().copied().collect()).unwrap_or_default();
        for id in ids {
            self.close(id);
        }
    }
}

#[cfg(all(test, unix))]
mod tests {
    use super::*;

    #[test]
    fn a_shell_runs_in_the_folder_and_its_end_is_noticed() {
        let terms = Terminals::default();
        let folder = std::env::temp_dir();
        let pair = native_pty_system().openpty(size(80, 24)).unwrap();
        let mut command = CommandBuilder::new("/bin/sh");
        command.args(["-c", "pwd"]);
        command.cwd(&folder);
        let mut child = pair.slave.spawn_command(command).unwrap();
        drop(pair.slave);
        let mut out = String::new();
        let _ = pair.master.try_clone_reader().unwrap().read_to_string(&mut out);
        assert!(
            out.contains(folder.canonicalize().unwrap().to_str().unwrap()) || out.contains(folder.to_str().unwrap()),
            "{out}"
        );
        assert!(child.wait().unwrap().success());
        assert!(terms.write(7, "x").is_err()); // no such terminal
    }
}
