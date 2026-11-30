//! lp-rights: running with administrator rights (Windows) or as root, and what Libre Panel then
//! holds back (rights.py).
//!
//! Started with the highest rights, Libre Panel would hand them to whatever it starts, loads
//! or writes where programs without those rights can change it, or names in the environment:
//! a program of the same user without the rights may write the user's profile (config.toml,
//! the plugin folders), the user's registry hive (and so the variables an elevated start is
//! given) and every folder the user may write. So, while it has them:
//! - it starts a program (the engine, ffmpeg, PresentMon) and writes the panel's picture file
//!   only in a folder that only administrators may change, and what it starts is the path that
//!   was judged, its links followed ([`checked`]):
//!   - Windows: Program Files and Windows (as the registry of the machine names them), and the
//!     folder of the program itself with its `tools`: whoever may write there may replace Libre
//!     Panel anyway;
//!   - elsewhere, as root: a file or folder that, with every folder above it, belongs to root
//!     and that nobody else may write to (a folder anyone may write to with the sticky bit, as
//!     /tmp, keeps what is root's in it root's);
//! - it believes what only the tests and developers set in the environment (a plugin host, a
//!   library, a release to install, a folder to write to) only where no program without those
//!   rights may have written it ([`environment_believed`], [`believed_var_os`]);
//! - on Windows it loads a library only by its full path, from its own folder, Windows' system
//!   folder or a safe folder on PATH, and never looks for one on PATH or in the current folder
//!   (library.rs).
//!
//! Without those rights nothing is held back. A crate of its own so that every crate that
//! reads the environment or loads a library (lp-text and lp-decode too, below lp-devices,
//! which gives it on as `lp_devices::rights`) asks the one rule.

use std::ffi::OsString;
use std::path::{Path, PathBuf};

pub mod library;

/// Whether this program runs with administrator rights (Windows) or as root (elsewhere).
/// LP_TEST_RIGHTS is the tests' own: "admin" with the highest rights whoever runs them, and
/// "user" as an ordinary user (a CI runner on Windows is an administrator, a container is
/// root) where [`lowered`] lets it count.
pub fn elevated() -> bool {
    let said = std::env::var("LP_TEST_RIGHTS").ok();
    lowered(said.as_deref(), environment_believed).unwrap_or_else(really_elevated)
}

/// What LP_TEST_RIGHTS makes of the rights: Some(true) for "admin" (that only holds back
/// more), Some(false) for "user" where the environment is `believed`; None: as the system
/// says.
///
/// "user" turns off everything this file holds back, so it must be of no use to a program
/// without the rights: it counts only where such a program cannot have set it ([`believes`]).
fn lowered(said: Option<&str>, believed: impl FnOnce() -> bool) -> Option<bool> {
    match said {
        Some("admin") => Some(true),
        Some("user") if believed() => Some(false),
        _ => None,
    }
}

/// Whether what this program's environment says is believed: [`believes`] with this
/// program's facts.
pub fn environment_believed() -> bool {
    believes(
        really_elevated(),
        cfg!(windows),
        installed_for_all,
        started_through,
    )
}

/// May what the environment says have been written by a program without the rights this
/// program has? Where it may not, it is believed (true):
/// - without the highest rights (`really`: as the system says, not the tests' switch) no such
///   program exists;
/// - with them on Windows (`windows`), only where the program does not lie in the machine's
///   folders (`installed`, [`installed_for_all`]): a start with the highest rights takes the
///   user's environment (HKCU\Environment, which every program of theirs may write), and where
///   the program lies in a folder its user may write (a build's folder, as the tests run it, a
///   download unpacked into the profile) whoever sets a variable can replace the program
///   anyway;
/// - with them elsewhere (root), unless sudo, doas or pkexec started the program (`through`):
///   they may have kept their caller's variables (`sudo -E`). A root in a container or a
///   service has an environment of its own.
pub fn believes(
    really: bool,
    windows: bool,
    installed: impl FnOnce() -> bool,
    through: impl FnOnce() -> bool,
) -> bool {
    match (really, windows) {
        (false, _) => true,
        (true, true) => !installed(),
        (true, false) => !through(),
    }
}

/// Whether sudo, doas or pkexec started this program: each sets a variable of its own for the
/// program it starts (sudo SUDO_UID, doas DOAS_USER, pkexec PKEXEC_UID), which its caller
/// cannot take away.
fn started_through() -> bool {
    ["SUDO_UID", "DOAS_USER", "PKEXEC_UID"]
        .iter()
        .any(|name| std::env::var_os(name).is_some())
}

/// What only the tests and developers set: a program or its arguments, a library, a file read
/// as if it were the real thing or one written to, a place something is fetched from. The
/// variable `name` where the environment is believed ([`environment_believed`]), else none;
/// an empty one is none.
pub fn believed_var_os(name: &str) -> Option<OsString> {
    let value = std::env::var_os(name).filter(|value| !value.is_empty())?;
    environment_believed().then_some(value)
}

/// [`believed_var_os`] as text (none where it is not text).
pub fn believed_var(name: &str) -> Option<String> {
    believed_var_os(name)?.into_string().ok()
}

/// Whether the program lies in one of the machine's folders that only administrators may
/// change (Windows: Program Files and Windows; a program whose place is not known counts as
/// installed). Elsewhere never (there [`believes`] asks how root was started).
fn installed_for_all() -> bool {
    #[cfg(windows)]
    {
        let folder = std::env::current_exe()
            .ok()
            .and_then(|program| std::fs::canonicalize(program).ok())
            .and_then(|program| program.parent().map(Path::to_path_buf));
        folder.is_none_or(|folder| inside(&folder, &machine_folders()))
    }
    #[cfg(not(windows))]
    {
        false
    }
}

/// What the system says of this program's rights.
pub(crate) fn really_elevated() -> bool {
    #[cfg(windows)]
    {
        // SAFETY: a call without arguments.
        unsafe { windows_sys::Win32::UI::Shell::IsUserAnAdmin() != 0 }
    }
    #[cfg(unix)]
    {
        // SAFETY: a call without arguments.
        unsafe { libc::geteuid() == 0 }
    }
    #[cfg(not(any(windows, unix)))]
    {
        false
    }
}

/// Windows' system folder (`C:\Windows\System32`) as the system names it, not as the
/// environment (SystemRoot, the user's) would; none elsewhere.
pub fn system_folder() -> Option<PathBuf> {
    #[cfg(windows)]
    {
        use windows_sys::Win32::System::SystemInformation::GetSystemWindowsDirectoryW;
        let mut buffer = [0u16; 512];
        // SAFETY: a buffer of the size given.
        let length =
            unsafe { GetSystemWindowsDirectoryW(buffer.as_mut_ptr(), buffer.len() as u32) };
        let length = length as usize;
        (length > 0 && length < buffer.len())
            .then(|| PathBuf::from(String::from_utf16_lossy(&buffer[..length])).join("System32"))
    }
    #[cfg(not(windows))]
    {
        None
    }
}

/// A text value of the machine's registry; none where it is not there.
#[cfg(windows)]
fn machine_text(key: &str, name: &str) -> Option<String> {
    use windows_sys::Win32::System::Registry::{RegGetValueW, HKEY_LOCAL_MACHINE, RRF_RT_REG_SZ};
    let wide = |text: &str| -> Vec<u16> { text.encode_utf16().chain(std::iter::once(0)).collect() };
    let mut buffer = [0u16; 1024];
    let mut size = size_of_val(&buffer) as u32;
    // SAFETY: the value is written into a buffer of the size given.
    let code = unsafe {
        RegGetValueW(
            HKEY_LOCAL_MACHINE,
            wide(key).as_ptr(),
            wide(name).as_ptr(),
            RRF_RT_REG_SZ,
            std::ptr::null_mut(),
            buffer.as_mut_ptr().cast(),
            &mut size,
        )
    };
    if code != 0 {
        return None;
    }
    let end = buffer.iter().position(|unit| *unit == 0).unwrap_or(0);
    Some(String::from_utf16_lossy(&buffer[..end])).filter(|text| !text.is_empty())
}

/// protected_folders: Windows: the folders only administrators may change, the program's own
/// among them.
pub fn protected_folders() -> Vec<PathBuf> {
    let mut folders = machine_folders();
    if let Some(own) = program_folder() {
        folders.push(own.join("tools"));
        folders.push(own);
    }
    folders
}

/// Windows: the machine's own folders that only administrators may change (Program Files and
/// Windows); none elsewhere.
fn machine_folders() -> Vec<PathBuf> {
    #[allow(unused_mut)]
    let mut folders: Vec<PathBuf> = Vec::new();
    #[cfg(windows)]
    {
        // (read from the registry of the machine: the environment of the process is the
        // user's, who may change it)
        const CURRENT: &str = r"SOFTWARE\Microsoft\Windows\CurrentVersion";
        const NT: &str = r"SOFTWARE\Microsoft\Windows NT\CurrentVersion";
        for (key, name) in [
            (CURRENT, "ProgramFilesDir"),
            (CURRENT, "ProgramFilesDir (x86)"),
            (CURRENT, "ProgramW6432Dir"),
            (NT, "SystemRoot"),
        ] {
            folders.extend(machine_text(key, name).map(PathBuf::from));
        }
    }
    folders
}

/// The folder Libre Panel's program is in, its links followed, written as a person writes it
/// (`plain`).
pub fn program_folder() -> Option<PathBuf> {
    let program = std::env::current_exe().ok()?;
    let program = std::fs::canonicalize(&program).map_or(program, plain);
    program.parent().map(Path::to_path_buf)
}

/// A resolved path as a person (and Python) writes it: Windows' long form `\\?\C:\x` as
/// `C:\x` (a network share's `\\?\UNC\...` stays as it is); others as they are.
pub fn plain(path: PathBuf) -> PathBuf {
    if !cfg!(windows) {
        return path;
    }
    match path.to_string_lossy().strip_prefix(r"\\?\") {
        Some(rest) if !rest.starts_with("UNC\\") => PathBuf::from(rest),
        _ => path,
    }
}

/// Elsewhere: whether `path` and every folder above it belong to root (`owners`) and nobody
/// else may write to them (but where the sticky bit keeps what is root's root's).
#[cfg(unix)]
pub fn root_only(path: &Path, owners: &[u32]) -> bool {
    use std::os::unix::fs::MetadataExt;
    for part in path.ancestors() {
        if part.as_os_str().is_empty() {
            continue;
        }
        let Ok(info) = std::fs::metadata(part) else {
            return false;
        };
        if !owners.contains(&info.uid()) {
            return false;
        }
        if info.mode() & 0o022 != 0 && !(part != path && info.mode() & 0o1000 != 0) {
            return false;
        }
    }
    true
}

/// Whether `path` is inside one of `folders`.
pub fn inside(path: &Path, folders: &[PathBuf]) -> bool {
    folders
        .iter()
        .any(|folder| std::fs::canonicalize(folder).is_ok_and(|folder| path.starts_with(folder)))
}

/// _safe: safe_place with the highest rights: on Windows inside `folders` (the protected
/// ones), elsewhere belonging to root all the way up.
pub fn safe(path: &Path, folders: &[PathBuf]) -> bool {
    judged(path, folders).is_some()
}

/// [`safe`], and the path that was judged: `path` resolved, its links followed, written as a
/// person writes it ([`plain`]); none where it is not safe. What is then started or read is
/// this path, so that a link switched after the check leads nowhere new.
pub fn judged(path: &Path, folders: &[PathBuf]) -> Option<PathBuf> {
    let resolved = std::fs::canonicalize(path).ok()?;
    #[cfg(unix)]
    let safe = {
        let _ = folders;
        root_only(&resolved, &[0])
    };
    #[cfg(not(unix))]
    let safe = inside(&resolved, folders);
    safe.then(|| plain(resolved))
}

/// safe_place: whether a program or a folder at `path` may be used with the rights Libre
/// Panel has: always without the highest rights; with them only where nobody without them
/// can change it.
pub fn safe_place(path: &Path) -> bool {
    !elevated() || safe(path, &protected_folders())
}

/// The path to start or read for `path` where it may be used ([`safe_place`]): without the
/// highest rights as it is written (people see it so in the log and in Settings); with them
/// the path that was judged ([`judged`]). None where it may not be used.
pub fn checked(path: &Path) -> Option<PathBuf> {
    if !elevated() {
        return Some(path.to_path_buf());
    }
    judged(path, &protected_folders())
}

#[cfg(unix)]
fn runs(path: &Path) -> bool {
    use std::os::unix::fs::PermissionsExt;
    std::fs::metadata(path).is_ok_and(|m| m.is_file() && m.permissions().mode() & 0o111 != 0)
}

#[cfg(not(unix))]
fn runs(path: &Path) -> bool {
    path.is_file()
}

/// The program `name` in `folder`, with the endings Windows runs.
fn in_folder(folder: &Path, name: &str) -> Option<PathBuf> {
    let plain = folder.join(name);
    if runs(&plain) && (cfg!(not(windows)) || Path::new(name).extension().is_some()) {
        return Some(plain);
    }
    if cfg!(windows) {
        for ending in ["exe", "cmd", "bat", "com"] {
            let named = folder.join(format!("{name}.{ending}"));
            if runs(&named) {
                return Some(named);
            }
        }
    }
    None
}

/// which: `shutil.which`, but with the highest rights only a program from a safe place: the
/// first one on PATH that is, as it was judged ([`judged`]). What was passed over is put into
/// `passed`.
pub fn which(name: &str, passed: &mut Vec<PathBuf>) -> Option<PathBuf> {
    let high = elevated();
    let folders = if high {
        protected_folders()
    } else {
        Vec::new()
    };
    for folder in std::env::split_paths(&std::env::var_os("PATH")?) {
        if folder.as_os_str().is_empty() {
            continue;
        }
        let Some(found) = in_folder(&folder, name) else {
            continue;
        };
        if !high {
            return Some(found);
        }
        // (the path judged is the one started)
        match judged(&found, &folders) {
            Some(judged) => return Some(judged),
            None => passed.push(found),
        }
    }
    None
}

#[cfg(test)]
mod switch_tests {
    use super::*;

    #[test]
    fn the_tests_switch_lowers_the_rights_only_where_the_environment_is_believed() {
        // "admin" holds back more: always; "user" holds back nothing: only where no program
        // without the rights can have set it
        for believed in [true, false] {
            assert_eq!(lowered(Some("admin"), || believed), Some(true));
            assert_eq!(lowered(None, || believed), None);
            assert_eq!(lowered(Some(""), || believed), None);
            assert_eq!(lowered(Some("User"), || believed), None);
        }
        assert_eq!(lowered(Some("user"), || true), Some(false));
        assert_eq!(lowered(Some("user"), || false), None);
    }

    #[test]
    fn the_environment_is_believed_where_no_program_without_the_rights_can_have_written_it() {
        let never = || -> bool { panic!("not a question here") };
        // without the highest rights: on every system, whatever else is so
        for windows in [true, false] {
            assert!(believes(false, windows, never, never));
        }
        // with them on Windows: in a build's folder or a download in the profile, not in the
        // machine's folders (how it was started is no question there)
        assert!(believes(true, true, || false, never));
        assert!(!believes(true, true, || true, never));
        // with them elsewhere: as root's own, not through sudo, doas or pkexec (where it lies
        // is no question there)
        assert!(believes(true, false, never, || false));
        assert!(!believes(true, false, never, || true));
    }

    #[test]
    fn what_only_the_tests_set_is_read_where_the_environment_is_believed() {
        // (the tests run from a build's folder: believed, as root in a container too, unless
        // sudo started them)
        let believed = environment_believed();
        assert_eq!(
            believed,
            !really_elevated() || !started_through() || cfg!(windows)
        );
        let path = std::env::var_os("PATH").filter(|path| !path.is_empty());
        assert_eq!(believed_var_os("PATH"), path.filter(|_| believed));
        assert_eq!(believed_var_os("LP_NO_SUCH_VARIABLE_OF_THE_TESTS"), None);
    }

    #[test]
    fn a_build_is_not_installed_and_program_files_is() {
        // (the tests' own program lies in the build's folder)
        assert!(!installed_for_all());
        if cfg!(windows) {
            let machine = machine_folders();
            let first = std::fs::canonicalize(&machine[0]).expect("Program Files");
            assert!(inside(&first.join("Libre Panel"), &machine));
            assert!(!inside(&std::env::temp_dir(), &machine));
        } else {
            assert!(machine_folders().is_empty());
        }
    }
}

#[cfg(all(test, unix))]
mod tests {
    use super::*;

    #[test]
    fn a_resolved_path_is_written_as_a_person_writes_it() {
        let plain_here = |text: &str| plain(PathBuf::from(text)).display().to_string();
        if cfg!(windows) {
            assert_eq!(plain_here(r"\\?\C:\Program Files\x"), r"C:\Program Files\x");
            assert_eq!(plain_here(r"\\?\UNC\server\share"), r"\\?\UNC\server\share");
        }
        assert_eq!(
            plain_here("/opt/libre-panel/tools"),
            "/opt/libre-panel/tools"
        );
        let folder = program_folder().expect("the test's own folder");
        assert!(
            !folder.display().to_string().starts_with(r"\\?\"),
            "{}",
            folder.display()
        );
    }

    #[test]
    fn the_path_judged_is_the_path_started() {
        // a link in a folder of this user's to a program of root's: what is judged and
        // started is root's program, wherever the link leads later
        let own = std::env::temp_dir().join(format!("lp-judged-{}", std::process::id()));
        std::fs::create_dir_all(&own).unwrap();
        let target = std::fs::canonicalize("/usr/bin/env").ok();
        if let Some(target) = target.filter(|target| root_only(target, &[0])) {
            let link = own.join("env");
            std::os::unix::fs::symlink(&target, &link).unwrap();
            assert_eq!(judged(&link, &[]), Some(target.clone()));
            assert!(safe(&link, &[]));
        }
        let file = own.join("program");
        std::fs::write(&file, b"").unwrap();
        // SAFETY: a call without arguments.
        if unsafe { libc::geteuid() } != 0 {
            assert_eq!(judged(&file, &[]), None); // (this user's own: not root's)
        }
        assert_eq!(judged(&own.join("missing"), &[]), None);
        std::fs::remove_dir_all(&own).unwrap();
    }

    #[test]
    fn what_root_alone_may_change_is_safe() {
        // (as rights.py's _root_only judges: by the owner and the bits of every folder up)
        assert!(root_only(Path::new("/"), &[0]) || !Path::new("/").exists());
        let own = std::env::temp_dir().join(format!("lp-rights-{}", std::process::id()));
        std::fs::create_dir_all(&own).unwrap();
        let file = own.join("program");
        std::fs::write(&file, b"").unwrap();
        // SAFETY: a call without arguments.
        let me = unsafe { libc::geteuid() };
        if me != 0 {
            assert!(!root_only(&file, &[0])); // (this user's own: not root's)
        }
        assert!(!root_only(&own.join("missing"), &[0, me]));
        std::fs::remove_dir_all(&own).unwrap();
        assert!(
            inside(Path::new("/usr/bin/env"), &[PathBuf::from("/usr")])
                || !Path::new("/usr").exists()
        );
        assert!(!inside(Path::new("/usr/bin/env"), &[PathBuf::from("/var")]));
    }
}
