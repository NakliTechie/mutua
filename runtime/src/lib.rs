//! Mutually authenticated peers for split inference.
pub mod model;
use anyhow::{ensure, Context, Result};
pub mod coordinator;
pub mod pki;
use rustls_pki_types::{pem::PemObject, CertificateDer, ServerName};
use serde::Deserialize;
use std::{fs, net::SocketAddr, path::Path, sync::Arc, time::Duration};
use tokio::{
    io::{copy_bidirectional, AsyncReadExt, AsyncWriteExt},
    net::{TcpListener, TcpStream},
    sync::watch,
    task::JoinSet,
    time::{sleep, timeout},
};
use tokio_rustls::{client::TlsStream, TlsAcceptor, TlsConnector};

const LIMIT: Duration = Duration::from_secs(5);
const PING: u8 = 1;
const DATA: u8 = 2;
const PROTOCOL: &[u8] = b"mutua/1";

pub fn shutdown_signal() -> Result<impl std::future::Future<Output = ()>> {
    use tokio::signal::unix::{signal, SignalKind};
    let mut term = signal(SignalKind::terminate())?;
    let mut interrupt = signal(SignalKind::interrupt())?;
    Ok(async move {
        tokio::select! { _=term.recv()=>{}, _=interrupt.recv()=>{} }
    })
}

struct Identity {
    ca: String,
    cert: String,
    key: String,
}

impl Identity {
    fn load(dir: &Path) -> Result<Self> {
        Ok(Self {
            ca: fs::read_to_string(dir.join("ca.pem"))?,
            cert: fs::read_to_string(dir.join("node.pem"))?,
            key: fs::read_to_string(dir.join("node.key"))?,
        })
    }
}

pub fn pin(dir: &Path) -> Result<String> {
    let cert = CertificateDer::from_pem_file(dir.join("node.pem"))?;
    Ok(pki::fingerprint(&cert))
}

fn check_pin(pin: &str) -> Result<()> {
    ensure!(
        pin.len() == 64
            && pin
                .bytes()
                .all(|b| b.is_ascii_hexdigit() && !b.is_ascii_uppercase()),
        "Expected a lowercase SHA-256 certificate pin"
    );
    Ok(())
}

/// The coordinator and worker both opt in. Authenticate before touching raw RPC.
pub async fn prepare(
    dir: &Path,
    listen: SocketAddr,
    coordinator: String,
    port: u16,
    budget_mb: u64,
) -> Result<impl std::future::Future<Output = Result<()>> + Send + 'static> {
    check_pin(&coordinator)?;
    ensure!(
        !listen.ip().is_unspecified() && listen.port() != 0 && port != 0,
        "Specify an interface and nonzero ports"
    );
    let id = Identity::load(dir)?;
    let mut config = pki::server_config(&id.ca, &id.cert, &id.key)?;
    Arc::make_mut(&mut config).alpn_protocols = vec![PROTOCOL.to_vec()];
    let acceptor = TlsAcceptor::from(config);
    Ok(async move {
        // The borrower probes this socket. Publish it only after backend readiness.
        let listener = TcpListener::bind(listen).await?;
        let (pulse, lease) = watch::channel(());
        let mut tasks = JoinSet::new();
        loop {
            tokio::select! {
                result = tasks.join_next(), if !tasks.is_empty() => {
                    if let Some(Err(err)) = result { eprintln!("Ring connection task failed: {err}"); }
                }
                accepted = listener.accept(), if tasks.len() < 32 => {
                    let (tcp, _) = match accepted {
                        Ok(connection) => connection,
                        Err(e) if matches!(e.kind(),std::io::ErrorKind::Interrupted | std::io::ErrorKind::ConnectionAborted) => continue,
                        Err(e) => return Err(e.into()),
                    };
                    let pulse = pulse.clone();
                    let lease = lease.clone();
                    let acceptor = acceptor.clone();
                    let expected = coordinator.clone();
                    tasks.spawn(async move {
                        let opening = async {
                            tcp.set_nodelay(true)?;
                            let mut tls = acceptor.accept(tcp).await?;
                            let peer = tls.get_ref().1;
                            ensure!(peer.alpn_protocol()==Some(PROTOCOL), "Wrong protocol");
                            let cert = peer.peer_certificates().and_then(|c|c.first()).context("Missing peer")?;
                            ensure!(pki::fingerprint(cert)==expected, "Unapproved coordinator");
                            let kind = tls.read_u8().await?;
                            let backend = match kind {
                                PING => None,
                                DATA => Some(TcpStream::connect(("127.0.0.1",port)).await?),
                                _ => anyhow::bail!("Unknown ring request"),
                            };
                            tls.write_u8(kind).await?;
                            if kind == PING {
                                tls.write_u64(budget_mb).await?;
                                pulse.send_replace(());
                            }
                            tls.flush().await?;
                            Ok::<_,anyhow::Error>((tls,backend))
                        };
                        if let Ok(Ok((mut tls,Some(mut backend)))) = timeout(LIMIT,opening).await {
                            tokio::select! {
                                _ = copy_bidirectional(&mut tls, &mut backend) => {},
                                _ = expired(lease, Duration::from_secs(15)) => {},
                            }
                        }
                    });
                }
            }
        }
    })
}

// A quiet engine can own loaded tensors. Only authenticated heartbeats
// renew the lease, so a silent link failure releases the worker's session.
async fn expired(mut lease: watch::Receiver<()>, limit: Duration) {
    lease.borrow_and_update();
    while matches!(timeout(limit, lease.changed()).await, Ok(Ok(()))) {}
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Peer {
    address: SocketAddr,
    pin: String,
    layers: u32,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Plan {
    model: String,
    peers: Vec<Peer>,
    // Optional final accelerator, e.g. Metal0. A CPU coordinator can
    // participate through a pinned worker on loopback instead.
    local: Option<Local>,
    chunk: u32,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Local {
    device: String,
    layers: u32,
}

impl Plan {
    fn validate(&self, model: &str, slots: u32) -> Result<()> {
        ensure!(
            !model.is_empty() && self.model == model,
            "Ring plan is for a different model"
        );
        let count = self.peers.len() + usize::from(self.local.is_some());
        ensure!((2..=16).contains(&count), "Expected 2 to 16 devices");
        ensure!(
            (slots.max(32)..=2048).contains(&self.chunk),
            "Invalid prefill chunk for slot count"
        );
        for (i, p) in self.peers.iter().enumerate() {
            check_pin(&p.pin)?;
            ensure!(
                p.address.port() != 0
                    && !p.address.ip().is_unspecified()
                    && (1..=4096).contains(&p.layers),
                "Invalid peer or layer weight"
            );
            ensure!(
                !self.peers[..i]
                    .iter()
                    .any(|q| q.address == p.address || q.pin == p.pin),
                "Duplicate worker"
            );
        }
        if let Some(l) = &self.local {
            ensure!(
                (1..=4096).contains(&l.layers)
                    && !l.device.is_empty()
                    && l.device.bytes().all(|b| b.is_ascii_alphanumeric())
                    && !l.device.starts_with("RPC"),
                "Invalid local accelerator"
            );
        }
        Ok(())
    }

    // Reserve the full context allowance on each host. Layer weights are
    // proportions and do not account for embeddings or rounding.
    fn shares(&self, memory: Memory) -> Result<Vec<u64>> {
        let local = self.local.as_ref().map_or(0, |d| d.layers);
        let total = u64::from(local + self.peers.iter().map(|p| p.layers).sum::<u32>());
        let share = |layers: u32| {
            memory
                .weights_mb
                .saturating_mul(u64::from(layers))
                .div_ceil(total)
                .saturating_add(memory.overhead_mb)
        };
        ensure!(
            share(local) <= memory.local_mb,
            "Coordinator memory budget exceeded"
        );
        Ok(self.peers.iter().map(|p| share(p.layers)).collect())
    }

    fn args(&self, addresses: Vec<String>) -> Vec<String> {
        let mut devices: Vec<_> = (0..addresses.len()).map(|i| format!("RPC{i}")).collect();
        let mut weights: Vec<_> = self.peers.iter().map(|p| p.layers.to_string()).collect();
        if let Some(l) = &self.local {
            devices.push(l.device.clone());
            weights.push(l.layers.to_string());
        }
        vec![
            "--rpc".into(),
            addresses.join(","),
            "--device".into(),
            devices.join(","),
            "--split-mode".into(),
            "layer".into(),
            "--tensor-split".into(),
            weights.join(","),
            "-ngl".into(),
            "all".into(),
            "--fit".into(),
            "off".into(),
            "--cont-batching".into(),
            "--batch-size".into(),
            self.chunk.to_string(),
            "--ubatch-size".into(),
            self.chunk.to_string(),
        ]
    }
}

#[derive(Clone)]
struct Link {
    tls: TlsConnector,
    address: SocketAddr,
    expected: String,
}

impl Link {
    async fn connect(&self, kind: u8) -> Result<TlsStream<TcpStream>> {
        timeout(LIMIT, async {
            let tcp = TcpStream::connect(self.address).await?;
            tcp.set_nodelay(true)?;
            let mut tls = self
                .tls
                .connect(ServerName::try_from("lender.invalid")?, tcp)
                .await?;
            ensure!(
                tls.get_ref().1.alpn_protocol() == Some(PROTOCOL),
                "Wrong worker protocol"
            );
            let cert = tls
                .get_ref()
                .1
                .peer_certificates()
                .and_then(|c| c.first())
                .context("Missing lender certificate")?;
            ensure!(pki::fingerprint(cert) == self.expected, "Unapproved lender");
            tls.write_u8(kind).await?;
            tls.flush().await?;
            ensure!(tls.read_u8().await? == kind, "Worker refused");
            Ok(tls)
        })
        .await
        .context("Worker timed out")?
    }

    async fn heartbeat(&self) -> Result<()> {
        loop {
            sleep(Duration::from_secs(3)).await;
            let mut probe = self.connect(PING).await?;
            timeout(LIMIT, probe.read_u64()).await??;
        }
    }

    async fn forward(self, listener: TcpListener) -> Result<()> {
        let mut streams = JoinSet::new();
        loop {
            tokio::select! {
                accepted=listener.accept(), if streams.len()<16 => {
                    let (mut tcp,_)=accepted?;
                    tcp.set_nodelay(true)?;
                    let link=self.clone();
                    streams.spawn(async move {
                        let mut tls=link.connect(DATA).await?;
                        copy_bidirectional(&mut tcp,&mut tls).await?;
                        Ok::<_,anyhow::Error>(())
                    });
                }
                Some(result)=streams.join_next(), if !streams.is_empty()=>result??,
            }
        }
    }
}

#[derive(Clone, Copy)]
pub struct Memory {
    pub weights_mb: u64,
    pub overhead_mb: u64,
    pub local_mb: u64,
}

/// Dropping the engine drops all listeners, connections and heartbeat jobs.
pub struct Ring {
    pub args: Vec<String>,
    lost: watch::Receiver<bool>,
    _tasks: JoinSet<()>,
}

impl Ring {
    pub async fn open(
        dir: &Path,
        file: &Path,
        model: &str,
        slots: u32,
        memory: Memory,
    ) -> Result<Self> {
        let plan: Plan = serde_json::from_slice(&fs::read(file)?)?;
        plan.validate(model, slots)?;
        let id = Identity::load(dir)?;
        let (tx, lost) = watch::channel(false);
        let mut tasks = JoinSet::new();
        let mut addresses = Vec::new();
        for (p, needed) in plan.peers.iter().zip(plan.shares(memory)?) {
            let mut config = pki::client_config(&id.ca, &id.cert, &id.key)?;
            config.alpn_protocols = vec![PROTOCOL.to_vec()];
            let link = Link {
                tls: TlsConnector::from(Arc::new(config)),
                address: p.address,
                expected: p.pin.clone(),
            };
            let mut probe = link
                .connect(PING)
                .await
                .with_context(|| format!("Checking {}", p.address))?;
            let budget = timeout(LIMIT, probe.read_u64()).await??;
            ensure!(
                budget >= needed,
                "Worker {} offers {budget} MiB, needs {needed} MiB",
                p.address
            );
            let listener = TcpListener::bind("127.0.0.1:0").await?;
            addresses.push(listener.local_addr()?.to_string());
            let tx = tx.clone();
            tasks.spawn(async move {
                let error = tokio::select! {
                    r=link.heartbeat()=>r,
                    r=link.clone().forward(listener)=>r,
                };
                eprintln!("Ring worker {} disconnected: {error:?}", link.address);
                tx.send_replace(true);
            });
        }
        Ok(Self {
            args: plan.args(addresses),
            lost,
            _tasks: tasks,
        })
    }

    pub async fn disconnected(&mut self) {
        let _ = self.lost.wait_for(|v| *v).await;
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn plan() -> Plan {
        Plan {
            model: "tiny".into(),
            peers: vec![Peer {
                address: "127.0.0.1:4455".parse().unwrap(),
                pin: "a".repeat(64),
                layers: 12,
            }],
            local: Some(Local {
                device: "Metal0".into(),
                layers: 4,
            }),
            chunk: 128,
        }
    }

    #[test]
    fn rpc_order_and_prefill_budget() {
        let p = plan();
        p.validate("tiny", 8).unwrap();
        let memory = Memory {
            weights_mb: 16000,
            overhead_mb: 2048,
            local_mb: 6048,
        };
        assert_eq!(p.shares(memory).unwrap(), vec![14048]);
        assert!(p
            .shares(Memory {
                local_mb: 6047,
                ..memory
            })
            .is_err());
        let args = p.args(vec!["127.0.0.1:1234".into()]);
        for pair in [
            ["--device", "RPC0,Metal0"],
            ["--tensor-split", "12,4"],
            ["--split-mode", "layer"],
            ["--batch-size", "128"],
            ["--ubatch-size", "128"],
        ] {
            assert!(args.windows(2).any(|w| w == pair));
        }
    }

    #[test]
    fn refuse_ambiguous_or_unusable_plans() {
        let mut p = plan();
        assert!(p.validate("other", 8).is_err());
        p.local = None;
        assert!(p.validate("tiny", 8).is_err());
        p.peers.push(plan().peers.pop().unwrap());
        assert!(p.validate("tiny", 8).is_err());
        let mut p = plan();
        p.chunk = 32;
        assert!(p.validate("tiny", 64).is_err());
        p.chunk = 128;
        p.peers[0].layers = 0;
        assert!(p.validate("tiny", 8).is_err());
        p.peers[0].layers = 12;
        p.peers[0].pin.clear();
        assert!(p.validate("tiny", 8).is_err());
    }

    // 31 Dec ring review: a vanished coordinator must release idle RPC state.
    #[tokio::test]
    async fn silent_coordinator_expires() {
        let (_pulse, lease) = watch::channel(());
        timeout(
            Duration::from_secs(1),
            expired(lease, Duration::from_millis(30)),
        )
        .await
        .unwrap();
    }

    #[tokio::test]
    async fn mutual_pins_and_worker_loss() -> Result<()> {
        let root = std::env::temp_dir().join(format!("mutua-pair-{}", std::process::id()));
        pki::pair(&root)?;
        struct Cleanup(std::path::PathBuf);
        impl Drop for Cleanup {
            fn drop(&mut self) {
                let _ = fs::remove_dir_all(&self.0);
            }
        }
        let _cleanup = Cleanup(root.clone());
        assert!(pki::pair(&root).is_err());
        pki::pair(&root.join("other"))?;
        let worker = root.join("lender");
        let coordinator = root.join("borrower");
        let backend = TcpListener::bind("127.0.0.1:0").await?;
        let port = backend.local_addr()?.port();
        let addr = TcpListener::bind("127.0.0.1:0").await?.local_addr()?;
        let expected = pin(&coordinator)?;
        let actual = pin(&worker)?;
        let memory = Memory {
            weights_mb: 1024,
            overhead_mb: 1024,
            local_mb: 2048,
        };
        let server = tokio::spawn(async move {
            prepare(&worker, addr, expected, port, 4096)
                .await
                .unwrap()
                .await
        });
        let file = root.join("config.json");
        let write = |key: String| {
            fs::write(
                &file,
                serde_json::json!({
                    "model":"tiny","chunk":64,"local":{"device":"Metal0","layers":4},
                    "peers":[{"address":addr,"pin":key,"layers":12}]
                })
                .to_string(),
            )
        };
        write(actual)?;
        let mut ring = timeout(LIMIT, async {
            loop {
                if let Ok(r) = Ring::open(&coordinator, &file, "tiny", 2, memory).await {
                    break r;
                }
                sleep(Duration::from_millis(20)).await;
            }
        })
        .await?;
        assert!(
            Ring::open(&root.join("other/borrower"), &file, "tiny", 2, memory)
                .await
                .is_err()
        );
        assert!(Ring::open(
            &coordinator,
            &file,
            "tiny",
            2,
            Memory {
                weights_mb: 8192,
                local_mb: 8192,
                ..memory
            }
        )
        .await
        .is_err());
        write("0".repeat(64))?;
        assert!(Ring::open(&coordinator, &file, "tiny", 2, memory)
            .await
            .is_err());
        let mut client = TcpStream::connect(&ring.args[1]).await?;
        client.write_all(b"test").await?;
        let (mut socket, _) = timeout(LIMIT, backend.accept()).await??;
        let mut buf = [0; 4];
        timeout(LIMIT, socket.read_exact(&mut buf)).await??;
        assert_eq!(&buf, b"test");
        socket.write_all(b"okay").await?;
        timeout(LIMIT, client.read_exact(&mut buf)).await??;
        assert_eq!(&buf, b"okay");
        server.abort();
        timeout(Duration::from_secs(10), ring.disconnected()).await?;
        Ok(())
    }
}
