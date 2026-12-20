//! U13: which shell the terminal in the panel runs (pty.rs runs it).
//!
//! Windows: the highest stable PowerShell 7 that is installed, by number (7.10 is above 7.9),
//! never a preview; Windows PowerShell 5.1 only without one, and cmd last. Elsewhere the
//! user's own shell, $SHELL. Programs are never taken from the project's folder.

use std::path::{Path, PathBuf};

/// The program and its arguments
pub fn shell() -> (PathBuf, Vec<String>) {
    #[cfg(windows)]
    {
        let system = std::env::var_os("SystemRoot").map(PathBuf::from).unwrap_or_else(|| PathBuf::from(r"C:\Windows"));
        windows_shell(&installed_pwsh(), &system)
    }
    #[cfg(not(windows))]
    {
        let own = std::env::var_os("SHELL").map(PathBuf::from).filter(|p| p.is_absolute() && p.is_file());
        (own.unwrap_or_else(|| "/bin/bash".into()), vec![])
    }
}

#[cfg_attr(not(windows), allow(dead_code))]
pub fn windows_shell(pwsh: &[(String, PathBuf)], system: &Path) -> (PathBuf, Vec<String>) {
    let ps = system.join("System32").join("WindowsPowerShell").join("v1.0").join("powershell.exe");
    let cmd = system.join("System32").join("cmd.exe");
    match best_pwsh(pwsh) {
        Some(best) => (best, vec!["-NoLogo".into()]),
        None if ps.is_file() || !cmd.is_file() => (ps, vec!["-NoLogo".into()]),
        None => (cmd, vec![]),
    }
}

/// (version, path) -> the path of the highest stable version, by number.
pub fn best_pwsh(found: &[(String, PathBuf)]) -> Option<PathBuf> {
    found
        .iter()
        .filter_map(|(version, path)| stable(version).map(|numbers| (numbers, path)))
        .max_by(|a, b| a.0.cmp(&b.0))
        .map(|(_, path)| path.clone())
}

/// "7.4.1" -> [7, 4, 1]. None for a preview, or what is not a version.
fn stable(version: &str) -> Option<Vec<u32>> {
    let version = version.trim();
    if version.is_empty() || version.contains('-') || version.to_lowercase().contains("preview") {
        return None;
    }
    version.split('.').map(|part| part.parse().ok()).collect()
}

/// Where PowerShell 7 is: as the installer registers it, in its usual folders, and on PATH.
#[cfg(windows)]
fn installed_pwsh() -> Vec<(String, PathBuf)> {
    use std::os::windows::process::CommandExt;
    const CREATE_NO_WINDOW: u32 = 0x0800_0000;
    let mut found = vec![];
    let key = r"HKLM\SOFTWARE\Microsoft\PowerShellCore\InstalledVersions";
    if let Ok(out) = std::process::Command::new("reg").args(["query", key, "/s"]).creation_flags(CREATE_NO_WINDOW).output() {
        found.extend(registered(&String::from_utf8_lossy(&out.stdout)));
    }
    for base in ["ProgramFiles", "ProgramW6432"].iter().filter_map(std::env::var_os) {
        if let Ok(entries) = std::fs::read_dir(PathBuf::from(base).join("PowerShell")) {
            for entry in entries.flatten() {
                let exe = entry.path().join("pwsh.exe");
                if exe.exists() {
                    found.push((entry.file_name().to_string_lossy().into_owned(), exe));
                }
            }
        }
    }
    if let Some(exe) = which("pwsh.exe") {
        let version = exe.parent().and_then(Path::file_name).map(|n| n.to_string_lossy().into_owned()).unwrap_or_default();
        found.push((if stable(&version).is_some() { version } else { "0".into() }, exe));
    }
    found.retain(|(_, exe)| exe.exists());
    found
}

/// The output of `reg query ... /s`: each key has SemanticVersion and InstallLocation.
#[cfg_attr(not(windows), allow(dead_code))]
pub fn registered(output: &str) -> Vec<(String, PathBuf)> {
    let mut found = vec![];
    let (mut version, mut place) = (None::<String>, None::<String>);
    let value = |line: &str| line.split("REG_SZ").nth(1).map(|v| v.trim().to_string());
    for line in output.lines().chain(std::iter::once("")) {
        let line = line.trim();
        if line.is_empty() || line.starts_with("HKEY_") {
            if let (Some(v), Some(p)) = (version.take(), place.take()) {
                found.push((v, PathBuf::from(p).join("pwsh.exe")));
            }
        } else if line.starts_with("SemanticVersion") {
            version = value(line);
        } else if line.starts_with("InstallLocation") {
            place = value(line);
        }
    }
    found
}

#[cfg(windows)]
fn which(name: &str) -> Option<PathBuf> {
    std::env::split_paths(&std::env::var_os("PATH")?)
        .filter(|dir| dir.is_absolute()) // not ".", which would be wherever we are
        .map(|dir| dir.join(name))
        .find(|path| path.is_file())
}

#[cfg(test)]
mod tests {
    use super::*;

    fn at(version: &str, path: &str) -> (String, PathBuf) {
        (version.into(), PathBuf::from(path))
    }

    #[test]
    fn the_highest_stable_powershell_by_number() {
        let found = [at("7.9.0", "a"), at("7.10.1", "b"), at("7.11.0-preview.2", "c"), at("7-preview", "d"), at("7", "e")];
        assert_eq!(best_pwsh(&found), Some(PathBuf::from("b")));
        assert_eq!(best_pwsh(&[at("7", "only")]), Some(PathBuf::from("only")));
        assert_eq!(best_pwsh(&[at("7.5.0-rc.1", "x")]), None);
    }

    #[test]
    fn windows_powershell_5_only_without_7() {
        let system = Path::new("C:/Windows");
        assert_eq!(windows_shell(&[at("7.4.6", "C:/pwsh/pwsh.exe")], system).0, PathBuf::from("C:/pwsh/pwsh.exe"));
        let (without, args) = windows_shell(&[], system);
        assert_eq!(without.file_name().unwrap(), "powershell.exe");
        assert_eq!(args, ["-NoLogo"]);
    }

    #[test]
    fn what_the_registry_says() {
        let output = "\r\nHKEY_LOCAL_MACHINE\\SOFTWARE\\Microsoft\\PowerShellCore\\InstalledVersions\\31ab\r\n    \
            SemanticVersion    REG_SZ    7.4.6\r\n    InstallLocation    REG_SZ    C:\\Program Files\\PowerShell\\7\\\r\n\r\n\
            HKEY_LOCAL_MACHINE\\SOFTWARE\\Microsoft\\PowerShellCore\\InstalledVersions\\9f00\r\n    \
            InstallLocation    REG_SZ    D:\\pwsh\\\r\n    SemanticVersion    REG_SZ    7.10.0\r\n";
        let found = registered(output);
        assert_eq!(found.iter().map(|(v, _)| v.as_str()).collect::<Vec<_>>(), ["7.4.6", "7.10.0"]);
        assert_eq!(best_pwsh(&found), Some(PathBuf::from("D:\\pwsh\\").join("pwsh.exe")));
    }

    #[cfg(unix)]
    #[test]
    fn elsewhere_the_users_own_shell() {
        assert!(shell().0.is_absolute());
    }
}
