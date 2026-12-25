//! Ties the backend to this app: when the app's process ends, however it ends,
//! Windows ends the backend too, and the mpv it started.
//!
//! Without it, ending only the window in Task Manager left the backend (and a
//! film) running with nothing on screen to close it. Together with the restart
//! in backend.rs that must never look like an app that won't go away. A normal
//! quit doesn't come to this: the backend is asked to stop first.

use std::process::Child;

/// Put a backend that was just started under the app's job object. The mpv it
/// starts later belongs to the same job by itself.
#[cfg(target_os = "windows")]
pub fn tie(child: &Child) -> std::io::Result<()> {
    use std::sync::Mutex;
    // Never closed: Windows does that when the process is gone, and that is
    // what ends the backend.
    static JOB: Mutex<Option<windows::Job>> = Mutex::new(None);
    let mut job = JOB.lock().unwrap();
    if job.is_none() {
        *job = Some(windows::Job::new()?);
    }
    job.as_ref().unwrap().add(child)
}

#[cfg(not(target_os = "windows"))]
pub fn tie(_child: &Child) -> std::io::Result<()> {
    Ok(())
}

#[cfg(target_os = "windows")]
mod windows {
    use std::io::{Error, Result};
    use std::os::windows::io::{AsRawHandle, FromRawHandle, OwnedHandle};
    use std::process::Child;
    use windows_sys::Win32::System::JobObjects::{
        AssignProcessToJobObject, CreateJobObjectW, JobObjectExtendedLimitInformation,
        SetInformationJobObject, JOBOBJECT_EXTENDED_LIMIT_INFORMATION,
        JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE,
    };

    /// Its processes end when the last handle to it is closed. Ours is the
    /// only one: a handle made without security attributes isn't inherited.
    pub struct Job(OwnedHandle);

    impl Job {
        pub fn new() -> Result<Job> {
            let raw = unsafe { CreateJobObjectW(std::ptr::null(), std::ptr::null()) };
            if raw.is_null() {
                return Err(Error::last_os_error());
            }
            let job = Job(unsafe { OwnedHandle::from_raw_handle(raw) });
            let mut info = JOBOBJECT_EXTENDED_LIMIT_INFORMATION::default();
            info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
            let ok = unsafe {
                SetInformationJobObject(
                    job.0.as_raw_handle(),
                    JobObjectExtendedLimitInformation,
                    &info as *const _ as *const _,
                    std::mem::size_of_val(&info) as u32,
                )
            };
            if ok == 0 { Err(Error::last_os_error()) } else { Ok(job) }
        }

        pub fn add(&self, child: &Child) -> Result<()> {
            let ok = unsafe { AssignProcessToJobObject(self.0.as_raw_handle(), child.as_raw_handle()) };
            if ok == 0 { Err(Error::last_os_error()) } else { Ok(()) }
        }
    }

    #[cfg(test)]
    mod tests {
        use super::*;
        use std::process::{Command, Stdio};
        use std::time::{Duration, Instant};

        #[test]
        fn a_process_ends_with_the_job() {
            let job = Job::new().unwrap();
            let mut child = Command::new("ping").args(["-n", "60", "127.0.0.1"])
                .stdout(Stdio::null()).spawn().unwrap();
            job.add(&child).unwrap();
            std::thread::sleep(Duration::from_millis(300));
            assert!(child.try_wait().unwrap().is_none(), "ended too early");
            drop(job); // what Windows does when the app is gone
            let began = Instant::now();
            while child.try_wait().unwrap().is_none() {
                assert!(began.elapsed() < Duration::from_secs(5), "still running");
                std::thread::sleep(Duration::from_millis(20));
            }
        }
    }
}
