use std::io::Write;
use std::path::PathBuf;
use std::sync::atomic::{AtomicBool, Ordering};
use std::time::{SystemTime, UNIX_EPOCH};
use tauri::{App, Manager, WindowEvent};
use tauri_plugin_updater::UpdaterExt;

mod backend;
mod job;
mod port;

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
    backend::stop(&app);
    shell_log(&format!("installing update {}", update.version));
    if let Err(e) = update.install(bytes) {
        shell_log(&format!("couldn't install the update: {e}"));
        backend::resume(&app);
        return Err(e.to_string());
    }
    Ok(())
}

/// Set while a close from the window's X is in progress: the frontend is
/// running its save + sync + quit. A second close exits straight away, so a
/// stuck frontend can never trap the window.
struct Closing(AtomicBool);

/// Retry on the page's "Backend didn't start" / "The backend stopped".
#[tauri::command(async)]
fn start_backend(app: tauri::AppHandle) {
    shell_log("Retry pressed: checking the backend");
    backend::start_again(&app);
}

/// The frontend cancelled a close from the window's X (the user answered
/// No to the active-downloads question): the next X asks again.
#[tauri::command]
fn cancel_close(app: tauri::AppHandle) {
    if let Some(flag) = app.try_state::<Closing>() {
        flag.0.store(false, Ordering::SeqCst);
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
    backend::stop(&app);
    app.exit(0);
}

/// Return the app version string.
#[tauri::command]
fn app_get_version(app: tauri::AppHandle) -> Result<String, String> {
    Ok(app.package_info().version.to_string())
}

/// Open a web page in the default browser, or a folder in Explorer (the
/// "Open ... folder" buttons in Settings).
#[tauri::command]
fn open_url(url: String) -> Result<(), String> {
    if !may_open(&url) {
        shell_log(&format!("refused to open {url:?}"));
        return Err("not a web page or a folder".to_string());
    }
    open::that(&url).map_err(|e| e.to_string())
}

/// Web pages and existing folders only. open::that also starts programs,
/// files and ms-*: links, so a bad address in something the app downloaded
/// could have run one.
fn may_open(target: &str) -> bool {
    let lower = target.to_ascii_lowercase();
    lower.starts_with("https://")
        || lower.starts_with("http://")
        || std::path::Path::new(target).is_dir()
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
        .invoke_handler(tauri::generate_handler![check_for_update, install_update, app_get_version, open_url, quit_app, cancel_close, start_backend])
        .setup(|app: &mut App| {
            app.manage(Closing(AtomicBool::new(false)));
            shell_log(&format!(
                "---- Home Media {} starting",
                app.package_info().version
            ));
            backend::start(app.handle());
            Ok(())
        })
        .on_window_event(|window, event| {
            if let WindowEvent::CloseRequested { api, .. } = event {
                let app = window.app_handle();
                let closing = app.try_state::<Closing>();
                let already = closing
                    .as_ref()
                    .map(|c| c.0.swap(true, Ordering::SeqCst))
                    .unwrap_or(true);
                if already {
                    // Second close while quitting: don't wait any longer.
                    shell_log("close requested again: quitting now");
                    backend::stop(app);
                    app.exit(0);
                    return;
                }
                // Hand the close to the frontend, so the X saves progress,
                // stops mpv and syncs like the power button; it then calls
                // quit_app. If the page isn't loaded far enough to have
                // __quitFromShell, quit_app is invoked directly.
                api.prevent_close();
                shell_log("close requested: handing over to the frontend");
                let js = "window.__quitFromShell ? window.__quitFromShell() \
                          : window.__TAURI_INTERNALS__.invoke('quit_app')";
                let sent = app
                    .get_webview_window(window.label())
                    .map(|w| w.eval(js).is_ok())
                    .unwrap_or(false);
                if !sent {
                    shell_log("couldn't reach the frontend: quitting now");
                    backend::stop(app);
                    app.exit(0);
                }
            }
        })
        .run(tauri::generate_context!())
        .expect("error while running tauri application");
}

#[cfg(test)]
mod tests {
    use super::may_open;

    #[test]
    fn opens_web_pages_and_folders_only() {
        assert!(may_open("https://www.themoviedb.org/settings/api"));
        assert!(may_open("HTTP://trakt.tv/activate"));
        let dir = std::env::temp_dir();
        assert!(may_open(dir.to_str().unwrap()));

        let file = std::env::current_exe().unwrap(); // a program that exists
        assert!(!may_open(file.to_str().unwrap()));
        assert!(!may_open(dir.join("no-such-folder-hm").to_str().unwrap()));
        for target in ["ms-settings:display", "file:///C:/Windows/System32/calc.exe", "calc.exe", ""] {
            assert!(!may_open(target), "{target}");
        }
    }
}
