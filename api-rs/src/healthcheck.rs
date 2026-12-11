//! `bikemapy-api healthcheck`: the container health probe. The runtime image
//! has no shell or curl, so the binary asks its own readiness endpoint.

use std::io::{Read, Write};
use std::net::{SocketAddr, TcpStream};
use std::time::Duration;

/// Exit status 0 when `GET /health/ready/` on the configured port answers 200.
pub fn run() -> i32 {
    let bind = std::env::var("API_RS_BIND").unwrap_or_else(|_| "0.0.0.0:8001".to_owned());
    match bind.parse::<SocketAddr>() {
        Ok(addr) => match probe(SocketAddr::from(([127, 0, 0, 1], addr.port()))) {
            Ok(true) => 0,
            Ok(false) => {
                eprintln!("readiness check did not answer 200");
                1
            }
            Err(error) => {
                eprintln!("readiness check failed: {error}");
                1
            }
        },
        Err(error) => {
            eprintln!("API_RS_BIND: {error}");
            1
        }
    }
}

fn probe(addr: SocketAddr) -> std::io::Result<bool> {
    let timeout = Duration::from_secs(4);
    let mut stream = TcpStream::connect_timeout(&addr, timeout)?;
    stream.set_read_timeout(Some(timeout))?;
    stream.set_write_timeout(Some(timeout))?;
    stream.write_all(
        b"GET /health/ready/ HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n",
    )?;
    let mut head = [0u8; 12];
    stream.read_exact(&mut head)?;
    Ok(&head[8..12] == b" 200")
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::net::TcpListener;
    use std::thread;

    fn serve(answer: &'static [u8]) -> SocketAddr {
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let addr = listener.local_addr().unwrap();
        thread::spawn(move || {
            let (mut stream, _) = listener.accept().unwrap();
            let mut request = [0u8; 256];
            let _ = stream.read(&mut request);
            stream.write_all(answer).unwrap();
        });
        addr
    }

    #[test]
    fn only_a_200_counts_as_ready() {
        assert!(probe(serve(b"HTTP/1.1 200 OK\r\n\r\n")).unwrap());
        assert!(!probe(serve(b"HTTP/1.1 503 Service Unavailable\r\n\r\n")).unwrap());
    }
}
