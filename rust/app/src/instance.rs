//! Only one Libre Panel may drive the panel at a time (instance.py): the start at login, a
//! second click on the program and `libre-panel run` in a terminal would otherwise fight over
//! the USB device. The lock is the system's file lock, so it goes with the process, even after
//! a crash.

use std::fs::{File, OpenOptions};
use std::io::{Seek, SeekFrom, Write};
use std::path::{Path, PathBuf};
use std::sync::OnceLock;
use std::time::{Duration, Instant, SystemTime};

use lp_devices::hongtai::Before;

const LOCK_FILENAME: &str = "libre-panel.lock";
/// how long after its settings were copied a portable copy's update may start the new one
/// (install.rs waits as long for the one before to quit)
const COPIED: Duration = Duration::from_secs(60);
/// how long a second start waits for the first to serve its app
pub const STARTING_S: f64 = 30.0;

/// When the Libre Panel before this process was last at work (`before`), as this one took the
/// lock.
static BEFORE: OnceLock<Option<Before>> = OnceLock::new();

/// When the Libre Panel before this process was last at work, by what it left in the settings
/// folder: the file of its address, which it takes away as it quits, once it has let its panels
/// go (the folder's own time), and its log. None where none ran before, or where this process
/// did not take the lock.
pub fn before() -> Option<Before> {
    BEFORE.get().copied().flatten()
}

/// `before` for a settings folder with something in its log and no lock, asked before this
/// process writes there (its log is made by then): one copied from another's. A portable copy's update takes the settings along while
/// the one before still runs, and starts the new one as that quits (install.rs). When that
/// was, the new folder does not say: just now, where it was copied within COPIED.
fn copied_from(settings: &Path) -> Option<Before> {
    let log = settings.join("logs").join(lp_config::dirs::LOG_FILENAME);
    let logged = std::fs::metadata(&log).is_ok_and(|log| log.len() > 0);
    if !logged || settings.join(LOCK_FILENAME).exists() {
        return None;
    }
    let at = last_at_work(settings)?;
    let at = match at.elapsed() {
        Ok(ago) if ago > COPIED => at,
        _ => SystemTime::now(),
    };
    Some(Before { at, copied: true })
}

/// When the settings folder `settings` or its log was last written.
fn last_at_work(settings: &Path) -> Option<SystemTime> {
    let log = settings.join("logs").join(lp_config::dirs::LOG_FILENAME);
    let changed = |path: &Path| std::fs::metadata(path).and_then(|m| m.modified()).ok();
    changed(settings).max(changed(&log))
}

/// Why the lock was not had: another Libre Panel holds it (AlreadyRunning), or the settings
/// folder cannot be written.
#[derive(Debug)]
pub enum NotLocked {
    Running(String),
    Failed(String),
}

impl NotLocked {
    pub fn message(self) -> String {
        match self {
            NotLocked::Running(why) | NotLocked::Failed(why) => why,
        }
    }
}

/// The lock, held until it is dropped.
pub struct InstanceLock {
    _file: File,
}

fn already_running() -> String {
    lp_i18n::t(
        "Libre Panel is already running and drives the panel (look for its tray icon, or stop \
         `libre-panel run`/`start` in the other terminal)",
    )
}

impl InstanceLock {
    /// acquire: the lock in the settings folder `settings`, with this process's number in
    /// it. Err: why not (another Libre Panel holds it, or the folder cannot be written).
    pub fn acquire(settings: &Path) -> Result<InstanceLock, NotLocked> {
        // (a lock without a process's number in it: none ran here before)
        let ran = std::fs::metadata(settings.join(LOCK_FILENAME)).is_ok_and(|m| m.len() > 0);
        let copied = copied_from(settings);
        let lock = InstanceLock::acquire_named(settings, LOCK_FILENAME)?;
        // (as soon as it is had: the one before is gone, and this one has written nothing yet)
        BEFORE.get_or_init(|| match ran {
            true => last_at_work(settings).map(|at| Before { at, copied: false }),
            false => copied,
        });
        Ok(lock)
    }

    /// As `acquire`, the lock of the file `name` in the settings folder (the window's own).
    pub fn acquire_named(settings: &Path, name: &str) -> Result<InstanceLock, NotLocked> {
        let path: PathBuf = settings.join(name);
        let failed = |why: std::io::Error| NotLocked::Failed(why.to_string());
        std::fs::create_dir_all(settings).map_err(failed)?;
        let mut file = (OpenOptions::new().read(true).append(true).create(true))
            .open(&path)
            .map_err(failed)?;
        if !try_lock(&file) {
            return Err(NotLocked::Running(already_running()));
        }
        let _ = file.set_len(0);
        let _ = file.seek(SeekFrom::Start(0));
        let _ = write!(file, "{}", std::process::id());
        let _ = file.flush();
        Ok(InstanceLock { _file: file })
    }

    /// _instance_running: whether another Libre Panel holds the lock now.
    pub fn held_elsewhere(settings: &Path) -> bool {
        matches!(InstanceLock::acquire(settings), Err(NotLocked::Running(_)))
    }
}

/// running_instance's `editor`: the address of the running app's server, waiting up to
/// `seconds` for one that is starting (it writes its address down once its server runs).
pub fn editor_of_running_app(settings: &Path, seconds: f64) -> Option<String> {
    let until = Instant::now() + Duration::from_secs_f64(seconds);
    loop {
        let text = std::fs::read_to_string(settings.join("instance.json")).ok();
        let found = text
            .and_then(|text| lp_py::json::loads(&text).ok())
            .and_then(|told| match told {
                lp_py::Value::Dict(told) => match told.get("editor") {
                    Some(lp_py::Value::Str(url)) if !url.is_empty() => Some(url.clone()),
                    _ => None,
                },
                _ => None,
            });
        if found.is_some() || Instant::now() >= until {
            return found;
        }
        std::thread::sleep(Duration::from_millis(250));
    }
}

/// The file locked for this process alone, without waiting (fcntl.flock, LOCK_EX | LOCK_NB).
#[cfg(unix)]
fn try_lock(file: &File) -> bool {
    use std::os::fd::AsRawFd;
    // SAFETY: the descriptor is the open file's, for as long as the call
    unsafe { libc::flock(file.as_raw_fd(), libc::LOCK_EX | libc::LOCK_NB) == 0 }
}

/// The file's first byte locked for this process alone, without waiting (msvcrt.locking's
/// LK_NBLCK on one byte, as the Python app locks it).
#[cfg(windows)]
fn try_lock(file: &File) -> bool {
    use std::os::windows::io::AsRawHandle;
    use windows_sys::Win32::Storage::FileSystem::{
        LockFileEx, LOCKFILE_EXCLUSIVE_LOCK, LOCKFILE_FAIL_IMMEDIATELY,
    };
    use windows_sys::Win32::System::IO::OVERLAPPED;
    let flags = LOCKFILE_EXCLUSIVE_LOCK | LOCKFILE_FAIL_IMMEDIATELY;
    // SAFETY: the handle is the open file's; the OVERLAPPED says the range starts at 0
    unsafe {
        let mut at: OVERLAPPED = std::mem::zeroed();
        LockFileEx(file.as_raw_handle() as _, flags, 0, 1, 0, &mut at) != 0
    }
}

#[cfg(not(any(unix, windows)))]
fn try_lock(_file: &File) -> bool {
    true
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_libre_panel_before_was_last_at_work_as_its_folder_or_its_log_was_written() {
        let own = std::env::temp_dir().join(format!("lp-before-{}", std::process::id()));
        let log = own.join("logs").join(lp_config::dirs::LOG_FILENAME);
        assert_eq!(last_at_work(&own), None);
        std::fs::create_dir_all(log.parent().unwrap()).unwrap();
        let folder = std::fs::metadata(&own).unwrap().modified().unwrap();
        assert_eq!(last_at_work(&own), Some(folder));
        // (a line of the log after the last change of the folder)
        std::fs::write(&log, "a line\n").unwrap();
        let later = folder + Duration::from_secs(5);
        let file = OpenOptions::new().append(true).open(&log).unwrap();
        file.set_modified(later).unwrap();
        assert_eq!(last_at_work(&own), Some(later));
        file.set_modified(folder - Duration::from_secs(5)).unwrap();
        assert_eq!(last_at_work(&own), Some(folder));
        std::fs::remove_dir_all(&own).unwrap();
    }

    #[test]
    fn a_settings_folder_with_a_log_and_no_lock_was_copied_from_one_at_work_until_just_now() {
        let own = std::env::temp_dir().join(format!("lp-copied-{}", std::process::id()));
        let log = own.join("logs").join(lp_config::dirs::LOG_FILENAME);
        std::fs::create_dir_all(log.parent().unwrap()).unwrap();
        // (a first start: no log yet, or none with a line in it)
        assert!(copied_from(&own).is_none());
        std::fs::write(&log, "").unwrap();
        assert!(copied_from(&own).is_none());
        std::fs::write(&log, "a line\n").unwrap();
        let start = SystemTime::now();
        let before = copied_from(&own).unwrap();
        assert!(before.copied && before.at >= start);
        // (one that ran here itself)
        std::fs::write(own.join(LOCK_FILENAME), "1").unwrap();
        assert!(copied_from(&own).is_none());
        std::fs::remove_file(own.join(LOCK_FILENAME)).unwrap();
        // (a folder copied by hand some time ago; a folder's own time is set on Linux alone)
        #[cfg(unix)]
        {
            let long = SystemTime::now() - COPIED * 2;
            for path in [&log, &own] {
                File::open(path).unwrap().set_modified(long).unwrap();
            }
            assert_eq!(copied_from(&own).unwrap().at, long);
        }
        std::fs::remove_dir_all(&own).unwrap();
    }
}
