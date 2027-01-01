use anyhow::{bail, Result};
use clap::{Parser, Subcommand};
use std::{net::SocketAddr, path::PathBuf};
use tokio::{
    net::TcpStream,
    process::Command,
    time::{sleep, timeout, Duration},
};

// 31 Dec ring review: process creation precedes RPC device initialisation.
async fn ready(port: u16) -> Result<()> {
    timeout(Duration::from_secs(30), async {
        while TcpStream::connect(("127.0.0.1", port)).await.is_err() {
            sleep(Duration::from_millis(50)).await;
        }
    })
    .await
    .map_err(|_| anyhow::anyhow!("RPC backend did not start listening"))
}

#[derive(Parser)]
struct Cli {
    /// Enrolled node identity directory
    #[arg(long)]
    data_dir: PathBuf,
    #[command(subcommand)]
    action: Action,
}

#[derive(Subcommand)]
enum Action {
    /// Create a new borrower/lender pair in an unused directory.
    Pair,
    /// Serve a single local HTTPS endpoint for the Python client.
    Run {
        #[arg(long)]
        model: PathBuf,
        #[arg(long)]
        ring: Option<PathBuf>,
        #[arg(long)]
        port: u16,
        #[arg(long)]
        local_mib: u64,
        #[arg(long)]
        overhead_mib: u64,
    },
    /// Print this node's certificate fingerprint
    Pin,
    /// Verify an immutable local GGUF against a trusted digest before offering or borrowing.
    Index {
        #[arg(long)]
        model: PathBuf,
        #[arg(long)]
        sha256: String,
    },
    /// Offer one device to one explicitly authorised coordinator
    Worker {
        #[arg(long)]
        listen: SocketAddr,
        #[arg(long)]
        coordinator: String,
        #[arg(long)]
        device: String,
        /// Lower the automatic donation limit, in MiB (e.g. for dedicated VRAM)
        #[arg(long)]
        memory_mb: Option<u64>,
        #[arg(long, default_value = "ggml-rpc-server")]
        rpc_server: PathBuf,
        /// Persist large model weights on this worker, isolated per coordinator pin.
        /// Use a private, trusted directory. The operator manages retention.
        #[arg(long)]
        weight_cache: Option<PathBuf>,
        /// Read assigned tensors from a verified local GGUF with a matching patched backend.
        #[arg(long, conflicts_with = "weight_cache")]
        weight_model: Option<PathBuf>,
    },
}

#[tokio::main]
async fn main() -> Result<()> {
    let cli = Cli::parse();
    match cli.action {
        Action::Pair => mutua_ring::pki::pair(&cli.data_dir)?,
        Action::Run {
            model,
            ring,
            port,
            local_mib,
            overhead_mib,
        } => {
            mutua_ring::coordinator::run(
                &cli.data_dir,
                &model,
                ring.as_deref(),
                port,
                local_mib,
                overhead_mib,
            )
            .await?;
        }
        Action::Index { model, sha256 } => {
            mutua_ring::model::index(&cli.data_dir, &model, &sha256)?
        }
        Action::Pin => println!("{}", mutua_ring::pin(&cli.data_dir)?),
        Action::Worker {
            listen,
            coordinator,
            device,
            memory_mb,
            rpc_server,
            weight_cache,
            weight_model,
        } => {
            anyhow::ensure!(
                !device.is_empty() && device.bytes().all(|b| b.is_ascii_alphanumeric()),
                "Specify one device"
            );
            let mut system = sysinfo::System::new();
            system.refresh_memory();
            let total = system.total_memory() / (1024 * 1024);
            let budget = (total * 2 / 3)
                .min(total.saturating_sub(4096))
                .min(memory_mb.unwrap_or(u64::MAX));
            anyhow::ensure!(budget > 0, "No spare worker memory");
            let port = std::net::TcpListener::bind("127.0.0.1:0")?
                .local_addr()?
                .port();
            let cache = weight_cache.map(|root| root.join(&coordinator));
            let serve =
                mutua_ring::prepare(&cli.data_dir, listen, coordinator, port, budget).await?;
            #[cfg(unix)]
            let stop = {
                use tokio::signal::unix::{signal, SignalKind};
                let mut term = signal(SignalKind::terminate())?;
                let mut interrupt = signal(SignalKind::interrupt())?;
                async move {
                    tokio::select! { _=term.recv()=>{}, _=interrupt.recv()=>{} }
                }
            };
            #[cfg(not(unix))]
            let stop = tokio::signal::ctrl_c();
            // prepare has validated the coordinator pin as 64 lowercase hex digits.
            let mut rpc = Command::new(rpc_server);
            rpc.env_clear();
            if let Some(path) = cache {
                private_cache(&path)?;
                rpc.env("LLAMA_CACHE", path.canonicalize()?).arg("--cache");
            }
            mutua_ring::model::configure(&mut rpc, None);
            if let Some(model) = weight_model {
                let verified = mutua_ring::model::lookup(&cli.data_dir, &model)?
                    .ok_or_else(|| anyhow::anyhow!("Index this model before lending"))?;
                mutua_ring::model::configure(&mut rpc, Some(&verified));
                anyhow::ensure!(model.is_file(), "Missing local GGUF");
                rpc.arg("--weight-model").arg(model.canonicalize()?);
            }
            let mut child = rpc
                .args([
                    "--host",
                    "127.0.0.1",
                    "--port",
                    &port.to_string(),
                    "--device",
                    &device,
                ])
                .kill_on_drop(true)
                .spawn()?;
            let outcome = tokio::select! {
                biased;
                _ = stop => Ok(()),
                status = child.wait() => bail!("RPC worker exited: {:?}", status?),
                result = async {
                    ready(port).await?;
                    serve.await
                } => result,
            };
            if child.try_wait()?.is_none() {
                child.kill().await?;
            }
            outcome?;
        }
    }
    Ok(())
}

fn private_cache(path: &std::path::Path) -> Result<()> {
    let mut builder = std::fs::DirBuilder::new();
    #[cfg(unix)]
    {
        use std::os::unix::fs::DirBuilderExt;
        builder.mode(0o700);
    }
    builder.recursive(true).create(path)?;
    let meta = path.symlink_metadata()?;
    anyhow::ensure!(meta.is_dir(), "Expected a cache directory");
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        anyhow::ensure!(
            meta.permissions().mode() & 0o077 == 0,
            "Cache must be private"
        );
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn caching_requires_explicit_opt_in() {
        for enabled in [false, true] {
            let mut args = vec![
                "ring",
                "--data-dir",
                ".",
                "worker",
                "--listen",
                "127.0.0.1:18888",
                "--coordinator",
                "pin",
                "--device",
                "MTL0",
            ];
            if enabled {
                args.extend(["--weight-cache", "weights"]);
            }
            let Action::Worker { weight_cache, .. } = Cli::parse_from(args).action else {
                unreachable!()
            };
            assert_eq!(weight_cache, enabled.then(|| PathBuf::from("weights")));
        }
    }

    #[test]
    fn model_source_excludes_tensor_cache() {
        let mut cmd = vec![
            "ring",
            "--data-dir",
            ".",
            "worker",
            "--listen",
            "127.0.0.1:18888",
            "--coordinator",
            "pin",
            "--device",
            "MTL0",
            "--weight-model",
            "test.gguf",
        ];
        assert!(Cli::try_parse_from(&cmd).is_ok());
        cmd.extend(["--weight-cache", "weights"]);
        assert!(Cli::try_parse_from(&cmd).is_err());
    }

    #[tokio::test]
    async fn readiness_waits_for_a_listening_backend() {
        let port = std::net::TcpListener::bind("127.0.0.1:0")
            .unwrap()
            .local_addr()
            .unwrap()
            .port();
        let mut check = tokio::spawn(ready(port));
        assert!(timeout(Duration::from_millis(100), &mut check)
            .await
            .is_err());
        let _listener = tokio::net::TcpListener::bind(("127.0.0.1", port))
            .await
            .unwrap();
        timeout(Duration::from_secs(2), check)
            .await
            .unwrap()
            .unwrap()
            .unwrap();
    }
}
