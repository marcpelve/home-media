//! The backend's port: is it free, and if it isn't, is what's there a backend
//! worth using?

use std::io::{ErrorKind, Read, Write};
use std::net::{SocketAddr, TcpListener, TcpStream};
use std::time::{Duration, Instant};

use crate::shell_log;

/// What asking for GET /health on the port gave.
#[derive(Debug, PartialEq)]
enum Answer {
    /// A backend that is ready (it may have been starting when asked).
    Ready,
    /// A backend that is about to stop.
    Stopping,
    /// Some other program.
    Other,
    /// Connected, but hung up on or not answered in time.
    Silent,
    /// Nobody listens.
    Nobody,
}

/// Ask what's on the port. A backend takes its port before it's ready
/// (server.py), so the question can wait in line for up to *limit*. A plain
/// TcpStream request, so no HTTP client crate is needed for it.
fn ask(addr: &SocketAddr, limit: Duration) -> Answer {
    let deadline = Instant::now() + limit;
    let Ok(mut stream) = TcpStream::connect_timeout(addr, Duration::from_millis(750)) else {
        return Answer::Nobody;
    };
    let _ = stream.set_write_timeout(Some(Duration::from_millis(500)));
    let question = format!("GET /health HTTP/1.1\r\nHost: {addr}\r\nConnection: close\r\n\r\n");
    if stream.write_all(question.as_bytes()).is_err() {
        return Answer::Silent;
    }
    let mut got = Vec::new();
    let mut buf = [0u8; 1024];
    while got.len() < 16_384 {
        let left = deadline.saturating_duration_since(Instant::now());
        if left.is_zero() {
            break;
        }
        let _ = stream.set_read_timeout(Some(left));
        match stream.read(&mut buf) {
            Ok(0) | Err(_) => break,
            Ok(n) => got.extend_from_slice(&buf[..n]),
        }
    }
    let text = String::from_utf8_lossy(&got).replace(' ', "");
    if got.is_empty() {
        Answer::Silent
    } else if !text.contains("\"app\":\"home-media\"") {
        Answer::Other
    } else if text.contains("\"stopping\":true") {
        Answer::Stopping
    } else {
        Answer::Ready
    }
}

/// Whether a backend answers on the port within *limit*.
pub fn answers(addr: &SocketAddr, limit: Duration) -> bool {
    ask(addr, limit) == Answer::Ready
}

/// Whether the bundled backend should be started. Not when one is running
/// already (a dev one, a second window's, or one left behind): a second can't
/// have the port, so that one is used instead.
///
/// Taking the port for a moment tells at once whether it's free. Connecting to
/// it doesn't: Windows keeps trying a closed port, so every launch waited out
/// the whole 750 ms. Rust sets no SO_REUSEADDR on Windows, so this can't share
/// the port with someone who has it, and closing a socket that never had a
/// connection frees the port immediately.
///
/// One that is stopping, or was starting and died, isn't used: the port is
/// tried again until it's free, for at most *wait* or until *give_up* says so.
pub fn should_start(addr: &SocketAddr, wait: Duration, give_up: impl Fn() -> bool) -> bool {
    let began = Instant::now();
    let check = |what: &str| shell_log(&format!("port check: {what} ({} ms)", began.elapsed().as_millis()));
    let mut told = false;
    loop {
        match TcpListener::bind(addr) {
            Ok(_) => {
                check("free");
                return true;
            }
            Err(e) if e.kind() == ErrorKind::AddrInUse => {}
            Err(e) => {
                // Such as a range Windows keeps for itself (access denied).
                // The backend's own log says why, if it can't have it either.
                check(&format!("can't tell, starting the backend anyway: {e}"));
                return true;
            }
        }
        let left = wait.saturating_sub(began.elapsed());
        if left.is_zero() || give_up() {
            check("still taken by something that doesn't answer: not starting the backend");
            return false;
        }
        match ask(addr, left) {
            Answer::Ready => {
                check("taken by a backend");
                shell_log("port 8790 already in use: reusing that backend, not starting the bundled one");
                return false;
            }
            Answer::Other => {
                check("taken by another program: the backend can't start");
                return false;
            }
            Answer::Nobody => {
                check("taken, but nobody listens: starting the backend anyway");
                return true;
            }
            Answer::Stopping | Answer::Silent => {
                if !told {
                    told = true;
                    check("taken by a backend that is stopping or didn't answer: waiting for it");
                }
                std::thread::sleep(Duration::from_millis(100));
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::atomic::{AtomicBool, Ordering};
    use std::sync::Arc;

    const READY: &str = r#"{"status":"ok","app":"home-media","build":null}"#;
    const STOPPING: &str = r#"{"status":"ok","app":"home-media","build":null,"stopping":true}"#;

    /// Answers *replies* one after the other, each after *delay* ("" hangs
    /// up), then lets go of the port.
    fn serve(replies: &[&'static str], delay: Duration) -> SocketAddr {
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let addr = listener.local_addr().unwrap();
        let replies = replies.to_vec();
        std::thread::spawn(move || {
            for body in replies {
                let (mut s, _) = listener.accept().unwrap();
                let mut buf = [0u8; 1024];
                let n = s.read(&mut buf).unwrap();
                assert!(buf[..n].starts_with(b"GET /health HTTP/1.1\r\nHost: 127.0.0.1:"));
                std::thread::sleep(delay);
                if !body.is_empty() {
                    let _ = write!(s, "HTTP/1.1 200 OK\r\ncontent-length: {}\r\n\r\n{body}", body.len());
                }
            }
        });
        addr
    }

    const NOW: Duration = Duration::ZERO;
    const WAIT: Duration = Duration::from_secs(20);

    #[test]
    fn a_free_port_is_free_at_once_and_stays_free() {
        let addr = TcpListener::bind("127.0.0.1:0").unwrap().local_addr().unwrap();
        let began = Instant::now();
        assert!(should_start(&addr, WAIT, || false));
        assert!(began.elapsed() < Duration::from_millis(500));
        assert!(TcpListener::bind(addr).is_ok()); // the backend can have it
    }

    #[test]
    fn a_backend_that_runs_or_is_still_starting_is_used() {
        assert!(!should_start(&serve(&[READY], NOW), WAIT, || false));
        assert!(!should_start(&serve(&[READY], Duration::from_millis(1200)), WAIT, || false));
    }

    #[test]
    fn a_backend_that_is_stopping_or_dies_is_not() {
        assert!(should_start(&serve(&[STOPPING, STOPPING], NOW), WAIT, || false));
        assert!(should_start(&serve(&[""], NOW), WAIT, || false));
    }

    #[test]
    fn another_program_is_left_alone() {
        assert!(!should_start(&serve(&["<html>hello</html>"], NOW), WAIT, || false));
    }

    #[test]
    fn something_that_never_answers_is_given_up_on() {
        let listener = TcpListener::bind("127.0.0.1:0").unwrap(); // never accepts
        let addr = listener.local_addr().unwrap();
        assert!(!should_start(&addr, Duration::from_millis(300), || false));
        let quit = Arc::new(AtomicBool::new(true));
        assert!(!should_start(&addr, WAIT, || quit.load(Ordering::SeqCst)));
        assert_eq!(ask(&addr, Duration::from_millis(200)), Answer::Silent);
    }
}
