use std::io::Write;
use std::path::PathBuf;
use std::process::{Child, Command};
use std::sync::Mutex;
use std::time::{Duration, SystemTime, UNIX_EPOCH};
use tauri::{App, Manager, WindowEvent};
use tauri_plugin_updater::UpdaterExt;

#[cfg(target_os = "windows")]
use std::os::windows::process::CommandExt;

/// Update info surfaced to the frontend.
#[derive(serde::Serialize)]
struct UpdateInfo {
    version: String,
    notes: Option<String>,
}

/// Ask the configured update endpoint(s) whether a newer release is available.
#[tauri::command]
async fn check_for_update(app: tauri::AppHandle) -> Result<Option<UpdateInfo>, String> {
    let updater = app.updater().map_err(|e| e.to_string())?;
    match updater.check().await.map_err(|e| e.to_string())? {
        Some(update) => Ok(Some(UpdateInfo {
            version: update.version,
            notes: update.body,
        })),
        None => Ok(None),
    }
}

/// Download and install the latest release, then relaunch.
#[tauri::command]
async fn install_update(app: tauri::AppHandle) -> Result<(), String> {
    let updater = app.updater().map_err(|e| e.to_string())?;
    let update = updater
        .check()
        .await
        .map_err(|e| e.to_string())?
        .ok_or_else(|| "No update available".to_string())?;
    shell_log(&format!("downloading update {}", update.version));
    let bytes = update
        .download(|_received: usize, _total: Option<u64>| {}, || {})
        .await
        .map_err(|e| e.to_string())?;
    // On Windows, install() starts the installer and exits this process
    // straight away, so the window-close handler never runs. Stop the
    // backend first: left running, it holds resources\home-media open, the
    // installer can't replace it, and the next launch reuses the old backend
    // still bound to :8790.
    stop_backend(&app);
    shell_log(&format!("installing update {}", update.version));
    update.install(bytes).map_err(|e| e.to_string())?;
    Ok(())
}

/// Kill the backend this app started (no-op for a reused one), and wait for
/// it to exit so its files are released.
fn stop_backend(app: &tauri::AppHandle) {
    if let Some(state) = app.try_state::<Mutex<Option<Child>>>() {
        if let Some(mut child) = state.lock().unwrap().take() {
            let _ = child.kill();
            let _ = child.wait();
            shell_log("stopped backend");
        }
    }
}

/// Quit the app: stop the backend this app started, then exit.
///
/// The power button needs this: the frontend has no window API
/// (withGlobalTauri is off), and WebView2 ignores window.close() on the
/// main window. app.exit() doesn't go through CloseRequested, so the
/// backend is stopped here explicitly.
#[tauri::command]
fn quit_app(app: tauri::AppHandle) {
    shell_log("quit requested");
    stop_backend(&app);
    app.exit(0);
}

/// Return the app version string.
#[tauri::command]
fn app_get_version(app: tauri::AppHandle) -> Result<String, String> {
    Ok(app.package_info().version.to_string())
}

/// Open a URL in the default browser.
#[tauri::command]
fn open_url(url: String) -> Result<(), String> {
    open::that(&url).map_err(|e| e.to_string())
}

/// Seconds since the epoch -> "YYYY-MM-DD HH:MM:SS UTC" (no chrono dependency;
/// civil-from-days per Howard Hinnant's date algorithms).
fn utc_timestamp() -> String {
    let secs = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_secs() as i64)
        .unwrap_or(0);
    let (days, rem) = (secs.div_euclid(86_400), secs.rem_euclid(86_400));
    let z = days + 719_468;
    let era = z.div_euclid(146_097);
    let doe = z - era * 146_097;
    let yoe = (doe - doe / 1_460 + doe / 36_524 - doe / 146_096) / 365;
    let doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    let mp = (5 * doy + 2) / 153;
    let d = doy - (153 * mp + 2) / 5 + 1;
    let m = if mp < 10 { mp + 3 } else { mp - 9 };
    let y = yoe + era * 400 + if m <= 2 { 1 } else { 0 };
    format!(
        "{y:04}-{m:02}-{d:02} {:02}:{:02}:{:02} UTC",
        rem / 3_600,
        rem % 3_600 / 60,
        rem % 60
    )
}

/// Append a line to %LOCALAPPDATA%\HomeMedia\logs\shell.log.
///
/// The shell decides whether a backend runs at all (reuse an existing one
/// on :8790 vs spawn the bundled one), and spawn failures used to be
/// silent: the window opened and the frontend simply timed out. This file
/// records what the shell did; backend.log (same folder) records the rest.
fn shell_log(msg: &str) {
    let Some(base) = std::env::var_os("LOCALAPPDATA") else {
        return;
    };
    let dir = PathBuf::from(base).join("HomeMedia").join("logs");
    if std::fs::create_dir_all(&dir).is_err() {
        return;
    }
    let path = dir.join("shell.log");
    // Start over past 1 MB rather than growing forever.
    if std::fs::metadata(&path).map(|m| m.len() > 1_000_000).unwrap_or(false) {
        let _ = std::fs::remove_file(&path);
    }
    if let Ok(mut f) = std::fs::OpenOptions::new().create(true).append(true).open(&path) {
        let _ = writeln!(f, "{} {}", utc_timestamp(), msg);
    }
}

pub fn run() {
    tauri::Builder::default()
        .plugin(tauri_plugin_opener::init())
        .plugin(tauri_plugin_updater::Builder::new().build())
        .invoke_handler(tauri::generate_handler![check_for_update, install_update, app_get_version, open_url, quit_app])
        .setup(|app: &mut App| {
            // If a backend is already serving on :8790 (a previous instance
            // whose sidecar did not clean up), reuse it. Spawning a second
            // sidecar would fail to bind the port and crash, leaving the
            // frontend with no backend to reach. We don't own a reused
            // backend, so store None (the on-close kill is then a no-op).
            let backend_up = std::net::TcpStream::connect_timeout(
                &"127.0.0.1:8790".parse().unwrap(),
                std::time::Duration::from_millis(750),
            )
            .is_ok();
            shell_log(&format!(
                "---- Home Media {} starting",
                app.package_info().version
            ));
            if backend_up {
                shell_log("port 8790 already in use: reusing that backend, not starting the bundled one");
                app.manage(Mutex::new(None::<Child>));
                return Ok(());
            }
            // The backend ships as a PyInstaller one-dir bundle in the app's
            // resources: a home-media/ folder (exe + _internal/), no runtime
            // extraction, so it starts in a couple of seconds. Tauri may place
            // bundle resources directly under the resource dir or in a
            // resources/ subfolder, so try both locations.
            let res = app.path().resource_dir()?;
            let sidecar_name = if cfg!(target_os = "windows") {
                "home-media.exe".to_string()
            } else {
                "home-media".to_string()
            };
            let candidates = [
                res.join("home-media").join(&sidecar_name),
                res.join("resources").join("home-media").join(&sidecar_name),
            ];
            let sidecar = match candidates.iter().find(|p| p.exists()) {
                Some(p) => p.clone(),
                None => {
                    // Most likely antivirus quarantined it: the installer
                    // always ships it. Logged before the error ends setup.
                    shell_log(&format!(
                        "backend executable not found (antivirus quarantine?). Looked in: {:?}",
                        candidates
                    ));
                    return Err(std::io::Error::new(
                        std::io::ErrorKind::NotFound,
                        "home-media sidecar not found",
                    )
                    .into());
                }
            };
            let mut cmd = Command::new(&sidecar);
            // Null out std handles so Windows doesn't allocate a console/ConPTY.
            cmd.stdin(std::process::Stdio::null());
            cmd.stdout(std::process::Stdio::null());
            cmd.stderr(std::process::Stdio::null());
            #[cfg(target_os = "windows")]
            {
                cmd.creation_flags(0x08000000); // CREATE_NO_WINDOW
            }
            let child = match cmd.spawn() {
                Ok(c) => c,
                Err(e) => {
                    shell_log(&format!("failed to start backend {}: {e}", sidecar.display()));
                    return Err(e.into());
                }
            };
            shell_log(&format!("started backend pid {}: {}", child.id(), sidecar.display()));
            app.manage(Mutex::new(Some(child)));

            // Watch the first 30s: a backend that dies at startup (import
            // error, port it can't bind) otherwise looks identical to a
            // slow one from the frontend's side.
            let handle = app.handle().clone();
            std::thread::spawn(move || {
                for _ in 0..30 {
                    std::thread::sleep(Duration::from_secs(1));
                    let Some(state) = handle.try_state::<Mutex<Option<Child>>>() else {
                        return;
                    };
                    let mut guard = state.lock().unwrap();
                    let Some(child) = guard.as_mut() else {
                        return; // window closed and the child was killed
                    };
                    match child.try_wait() {
                        Ok(Some(status)) => {
                            shell_log(&format!(
                                "backend exited during startup ({status}); see backend.log"
                            ));
                            *guard = None;
                            return;
                        }
                        Ok(None) => {}
                        Err(e) => {
                            shell_log(&format!("could not check backend status: {e}"));
                            return;
                        }
                    }
                }
                shell_log("backend still running after 30s");
            });
            Ok(())
        })
        .on_window_event(|window, event| {
            if let WindowEvent::CloseRequested { .. } = event {
                stop_backend(window.app_handle());
            }
        })
        .run(tauri::generate_context!())
        .expect("error while running tauri application");
}
