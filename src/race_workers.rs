//! Bounded, ordered processing of independent worker requests. Only prepared
//! races run here. The main thread owns the legacy skill table, seed batches,
//! error reporting and stdout, just as it does in serial mode.

use crate::{json, seed_sampling};
use std::io::{self, BufRead};
use std::sync::{mpsc, Arc, Mutex};

pub(super) enum Reply {
    Packet(Vec<u8>),
    Original(String),
}

// A ticket goes into the FIFO under the same lock as the input read. Each
// worker can run ahead by at most one in-flight reply plus the bounded queue.
// The writer never waits for another input line before returning a result.
type Ticket = io::Result<mpsc::Receiver<Reply>>;

pub(super) enum Input {
    Serial(io::StdinLock<'static>),
    Parallel(mpsc::Receiver<Ticket>),
}

impl Input {
    pub fn open(binary: bool) -> Result<Self, String> {
        const INVALID: &str = "GLOBALSIM_RACE_THREADS must be an integer from 0 to 256";
        let count = match std::env::var("GLOBALSIM_RACE_THREADS") {
            Err(std::env::VarError::NotPresent) => 1,
            Ok(value) => value.parse::<usize>().ok().filter(|&n| n <= 256).ok_or(INVALID)?,
            _ => return Err(INVALID.into()),
        };
        let count = if count == 0 {
            std::thread::available_parallelism().map_or(1, |n| n.get().min(256))
        } else {
            count
        };
        if count == 1 {
            return Ok(Self::Serial(io::stdin().lock()));
        }
        let input = Arc::new(Mutex::new(io::stdin()));
        let (send, ordered) = mpsc::sync_channel(count);
        for _ in 0..count {
            let input = Arc::clone(&input);
            let send = send.clone();
            std::thread::Builder::new()
                .name("globalsim-races".into())
                .spawn(move || serve(input, send, binary))
                .map_err(|e| e.to_string())?;
        }
        Ok(Self::Parallel(ordered))
    }

    pub fn next(&mut self, line: &mut String) -> Result<Option<Reply>, String> {
        match self {
            Self::Serial(reader) => {
                line.clear();
                let size = reader.read_line(line).map_err(|e| e.to_string())?;
                Ok((size != 0).then(|| Reply::Original(std::mem::take(line))))
            }
            Self::Parallel(queue) => match queue.recv() {
                Ok(ticket) => ticket.map_err(|e| e.to_string())?
                    .recv().map(Some).map_err(|_| "Race thread stopped".to_string()),
                Err(_) => Ok(None),
            },
        }
    }
}

fn serve(input: Arc<Mutex<io::Stdin>>, send: mpsc::SyncSender<Ticket>, binary: bool) {
    let mut line = String::new();
    let mut parser = json::RequestParser::default();
    let mut setups = seed_sampling::SetupCache::default();
    let mut metadata = String::new();
    loop {
        let reply = {
            let stdin = input.lock().unwrap();
            line.clear();
            match stdin.read_line(&mut line) {
                Ok(0) => return,
                Ok(_) if line.trim().is_empty() => continue,
                Ok(_) => {}
                Err(e) => {
                    let _ = send.send(Err(e));
                    return;
                }
            }
            let (reply, ticket) = mpsc::channel();
            if send.send(Ok(ticket)).is_err() {
                return;
            }
            reply
        };
        let packet = parser.parse(&line).ok().and_then(|mut request| {
            let controls = seed_sampling::Sampling::take(&mut request).ok()?;
            if controls.seeds.is_some() {
                return None;
            }
            let mut result = setups.reply(&request, true, controls.capture_frames)?;
            Some(seed_sampling::encode(&mut result, binary, &mut metadata))
        });
        let result = match packet {
            Some(bytes) => Reply::Packet(bytes),
            None => Reply::Original(std::mem::take(&mut line)),
        };
        if reply.send(result).is_err() {
            return;
        }
        if metadata.capacity() > 16 * 1024 * 1024 {
            metadata = String::new();
        }
    }
}
