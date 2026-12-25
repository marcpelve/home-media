//! The backend process: starting it (or using one that runs already), starting
//! it again when it dies, and stopping it.

use std::io::Write;
use std::process::{Child, Command};
use std::sync::atomic::Ordering;
use std::sync::Mutex;
use std::time::{Duration, Instant};

use tauri::{AppHandle, Manager};

use crate::{job, port, shell_log, Closing};

#[cfg(target_os = "windows")]
use std::os::windows::process::CommandExt;

const ADDR: &str = "127.0.0.1:8790";
/// How long to wait for a backend that is stopping to let go of the port.
const PORT_WAIT: Duration = Duration::from_secs(10);
/// How long the backend gets to shut down by itself before it's killed.
const GRACEFUL_STOP: Duration = Duration::from_secs(5);
/// An exit in this time is a failed start.
const STARTUP: Duration = Duration::from_secs(30);
/// A backend that dies is started again, at most MAX_RESTARTS times in
/// RESTART_WINDOW: one that can't run at all must not be started for ever.
const MAX_RESTARTS: usize = 2;
const RESTART_WINDOW: Duration = Duration::from_secs(600);
/// Retry only waits for a backend younger than this, and replaces an older one
/// that doesn't answer. The page gives up after 20 s, so from its second try.
const STUCK_AFTER: Duration = Duration::from_secs(40);

struct Running {
    child: Child,
    since: Instant,
    /// "still running after 30s" is logged.
    settled: bool,
}

#[derive(Default)]
struct Backend {
    /// The one this app started. None: not started, dead, or another
    /// program's (that one isn't ours to watch or stop).
    running: Option<Running>,
    /// Someone is starting it right now.
    starting: bool,
    /// Quitting or updating: it must not come back.
    stopping: bool,
    restarts: Vec<Instant>,
}

/// Start the backend, and keep an eye on it for as long as the app runs. In a
/// thread, so the window never waits for it.
pub fn start(app: &AppHandle) {
    app.manage(Mutex::new(Backend::default()));
    let app = app.clone();
    std::thread::spawn(move || {
        launch(&app);
        watch(&app);
    });
}

fn launch(app: &AppHandle) {
    let state = app.state::<Mutex<Backend>>();
    {
        let mut b = state.lock().unwrap();
        if b.stopping || b.starting || b.running.is_some() {
            return;
        }
        b.starting = true;
    }
    // If a backend is already serving on :8790 (a dev one, or a previous
    // instance's that wasn't cleaned up), it's reused. We don't own it, so
    // `running` stays None and it's left running on exit.
    let wanted = port::should_start(&ADDR.parse().unwrap(), PORT_WAIT, || {
        state.lock().unwrap().stopping
    });
    let mut b = state.lock().unwrap();
    b.starting = false;
    if wanted && !b.stopping {
        b.running = spawn(app).map(|child| Running { child, since: Instant::now(), settled: false });
    }
}

/// Start the bundled backend. A failure is only logged: the page says the
/// backend didn't start, and its Retry comes back here.
fn spawn(app: &AppHandle) -> Option<Child> {
    // The backend ships as a PyInstaller one-dir bundle in the app's
    // resources: a home-media/ folder (exe + _internal/), no runtime
    // extraction, so it starts in a couple of seconds. Tauri may place
    // bundle resources directly under the resource dir or in a
    // resources/ subfolder, so try both locations.
    let res = match app.path().resource_dir() {
        Ok(p) => p,
        Err(e) => {
            shell_log(&format!("no resource folder: {e}"));
            return None;
        }
    };
    let sidecar_name = if cfg!(target_os = "windows") { "home-media.exe" } else { "home-media" };
    let candidates = [
        res.join("home-media").join(sidecar_name),
        res.join("resources").join("home-media").join(sidecar_name),
    ];
    let Some(sidecar) = candidates.iter().find(|p| p.exists()) else {
        // Most likely antivirus quarantined it: the installer always
        // ships it.
        shell_log(&format!(
            "backend executable not found (antivirus quarantine?). Looked in: {candidates:?}"
        ));
        return None;
    };
    let mut cmd = Command::new(sidecar);
    // Null out std handles so Windows doesn't allocate a console/ConPTY.
    cmd.stdin(std::process::Stdio::null());
    cmd.stdout(std::process::Stdio::null());
    cmd.stderr(std::process::Stdio::null());
    #[cfg(target_os = "windows")]
    cmd.creation_flags(0x08000000); // CREATE_NO_WINDOW
    match cmd.spawn() {
        Ok(child) => {
            shell_log(&format!("started backend pid {}: {}", child.id(), sidecar.display()));
            if let Err(e) = job::tie(&child) {
                shell_log(&format!("couldn't tie the backend to the app (it runs, but may outlive a killed app): {e}"));
            }
            Some(child)
        }
        Err(e) => {
            shell_log(&format!("failed to start backend {}: {e}", sidecar.display()));
            None
        }
    }
}

/// Look once a second whether the backend still runs, and start it again if it
/// died. Antivirus once killed it while the window was open: nothing on the
/// page worked any more until the app was restarted, and no log said why.
fn watch(app: &AppHandle) {
    let state = app.state::<Mutex<Backend>>();
    loop {
        std::thread::sleep(Duration::from_secs(1));
        let mut b = state.lock().unwrap();
        let Some(running) = b.running.as_mut() else {
            continue; // reused, stopped, or it couldn't be started
        };
        let age = running.since.elapsed();
        let status = match running.child.try_wait() {
            Ok(Some(status)) => status,
            Ok(None) => {
                if !running.settled && age >= STARTUP {
                    running.settled = true;
                    shell_log("backend still running after 30s");
                }
                continue;
            }
            Err(e) => {
                shell_log(&format!("could not check backend status: {e}"));
                return;
            }
        };
        let pid = running.child.id();
        b.running = None;
        shell_log(&if age < STARTUP {
            format!("backend exited during startup ({status}); see backend.log")
        } else {
            format!("backend exited while the app was open ({status}), after {} s; see backend.log", age.as_secs())
        });
        if status.success() {
            // It exits with 0 only when asked to stop (POST /shutdown).
            shell_log("not starting the backend again: it was asked to stop");
            continue;
        }
        let closing = app.try_state::<Closing>().is_some_and(|c| c.0.load(Ordering::SeqCst));
        let again = !closing && may_restart(&mut b.restarts, Instant::now());
        drop(b);
        close_player(pid);
        if again {
            shell_log("starting the backend again");
            launch(app);
        } else if closing {
            shell_log("not starting the backend again: the app is closing");
        } else {
            shell_log("not starting the backend again: it died too often (Retry in the window does)");
        }
    }
}

fn may_restart(restarts: &mut Vec<Instant>, now: Instant) -> bool {
    restarts.retain(|t| now.duration_since(*t) < RESTART_WINDOW);
    if restarts.len() >= MAX_RESTARTS {
        return false;
    }
    restarts.push(now);
    true
}

/// Quit the mpv that a dead backend left behind. Windows doesn't end it with
/// the backend: the film would play on with nobody saving the progress, and
/// the next Play would start a second one on top. The watcher saved the place
/// at most 10 s before. The pipe's name is mpv.py's (`_socket_name`).
fn close_player(backend_pid: u32) {
    if !cfg!(target_os = "windows") {
        return;
    }
    let pipe = format!(r"\\.\pipe\hm-mpv-{backend_pid}");
    // No pipe: no player was open.
    if let Ok(mut f) = std::fs::OpenOptions::new().read(true).write(true).open(pipe) {
        let sent = f.write_all(b"{\"command\":[\"quit\"]}\n");
        std::thread::sleep(Duration::from_millis(300)); // let mpv read it before the pipe closes
        shell_log(&match sent {
            Ok(()) => "closed the player the backend left behind".to_string(),
            Err(e) => format!("couldn't close the player the backend left behind: {e}"),
        });
    }
}

/// Retry in the window: start the backend if there is none (a new exe after a
/// quarantine, a reused one that is gone), however often it died before.
pub fn start_again(app: &AppHandle) {
    let state = app.state::<Mutex<Backend>>();
    let mut b = state.lock().unwrap();
    b.restarts.clear();
    let known = b.running.as_mut().map(|r| (r.child.try_wait(), r.since.elapsed()));
    drop(b);
    match known {
        None => {}
        // Just died: the watcher sees it within a second, and may start it.
        Some((Ok(Some(_)), _)) => std::thread::sleep(Duration::from_millis(1500)),
        Some((_, age)) => {
            if age < STUCK_AFTER || port::answers(&ADDR.parse().unwrap(), Duration::from_secs(3)) {
                return;
            }
            let stuck = state.lock().unwrap().running.take();
            if let Some(mut r) = stuck {
                shell_log("the backend doesn't answer: replacing it");
                kill(&mut r.child);
            }
        }
    }
    launch(app);
}

/// After an update that couldn't be installed: the app goes on, so it needs
/// its backend back.
pub fn resume(app: &AppHandle) {
    app.state::<Mutex<Backend>>().lock().unwrap().stopping = false;
    launch(app);
}

/// Ask the backend to shut down by itself (POST /shutdown). A plain
/// TcpStream request, so no HTTP client crate is needed for one call.
fn request_shutdown() -> bool {
    let addr = ADDR.parse().unwrap();
    let Ok(mut stream) = std::net::TcpStream::connect_timeout(&addr, Duration::from_millis(500))
    else {
        return false;
    };
    let _ = stream.set_write_timeout(Some(Duration::from_millis(500)));
    stream
        .write_all(
            b"POST /shutdown HTTP/1.1\r\nHost: 127.0.0.1:8790\r\nContent-Length: 0\r\nConnection: close\r\n\r\n",
        )
        .is_ok()
}

/// Stop the backend this app started (no-op for a reused one), and wait for
/// it to exit so its files are released. It isn't started again after this.
///
/// It's asked to shut down first, so its lifespan saves the playing title,
/// flushes Drive pushes and stops mpv; a hard kill (TerminateProcess) skips
/// all of that. After GRACEFUL_STOP it's killed.
pub fn stop(app: &AppHandle) {
    let Some(state) = app.try_state::<Mutex<Backend>>() else {
        return;
    };
    let running = {
        let mut b = state.lock().unwrap();
        b.stopping = true;
        b.running.take()
    };
    let Some(mut running) = running else {
        return;
    };
    if request_shutdown() {
        let deadline = Instant::now() + GRACEFUL_STOP;
        while Instant::now() < deadline {
            if let Ok(Some(_)) = running.child.try_wait() {
                shell_log("stopped backend (graceful)");
                return;
            }
            std::thread::sleep(Duration::from_millis(100));
        }
    }
    kill(&mut running.child);
    shell_log("stopped backend (killed)");
}

fn kill(child: &mut Child) {
    let _ = child.kill();
    let _ = child.wait();
    close_player(child.id());
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn restarts_twice_in_ten_minutes() {
        let mut restarts = Vec::new();
        let start = Instant::now();
        let at = |s: u64| start + Duration::from_secs(s);
        assert!(may_restart(&mut restarts, at(0)));
        assert!(may_restart(&mut restarts, at(300)));
        assert!(!may_restart(&mut restarts, at(301)));
        assert!(!may_restart(&mut restarts, at(599)));
        assert!(may_restart(&mut restarts, at(601))); // the first is long enough ago
        assert!(!may_restart(&mut restarts, at(700)));
        assert!(may_restart(&mut restarts, at(901)));
    }
}
