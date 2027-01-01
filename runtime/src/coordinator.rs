//! Keep the engine on loopback behind a pair-specific, mutually authenticated endpoint.
use super::*;
use tokio::process::Command;

async fn health(port: u16) -> Result<()> {
    loop {
        if let Ok(mut tcp) = TcpStream::connect(("127.0.0.1", port)).await {
            tcp.write_all(b"GET /health HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n\r\n")
                .await?;
            let mut status = [0; 12];
            if tcp.read_exact(&mut status).await.is_ok() && &status == b"HTTP/1.1 200" {
                return Ok(());
            }
        }
        sleep(Duration::from_millis(100)).await;
    }
}

async fn forward(
    listener: TcpListener,
    acceptor: TlsAcceptor,
    expected: String,
    port: u16,
) -> Result<()> {
    let mut tasks = JoinSet::new();
    loop {
        tokio::select! {
            Some(_)=tasks.join_next(), if !tasks.is_empty()=>{},
            client=listener.accept(), if tasks.len()<8=>{
                let (tcp,_)=client?;
                let acceptor=acceptor.clone();
                let expected=expected.clone();
                tasks.spawn(async move {
                    let mut tls=timeout(LIMIT,acceptor.accept(tcp)).await??;
                    let cert=tls.get_ref().1.peer_certificates().and_then(|c|c.first()).context("Missing local client")?;
                    ensure!(pki::fingerprint(cert)==expected,"Local client refused");
                    let mut backend=TcpStream::connect(("127.0.0.1",port)).await?;
                    copy_bidirectional(&mut tls,&mut backend).await?;
                    Ok::<_,anyhow::Error>(())
                });
            }
        }
    }
}
pub async fn run(
    dir: &Path,
    model: &Path,
    plan: Option<&Path>,
    port: u16,
    local_mb: u64,
    overhead_mb: u64,
) -> Result<()> {
    ensure!(
        port > 0 && overhead_mb > 0,
        "Invalid port or memory allowance"
    );
    let record = model::lookup(dir, model)?.context("Index this model before serving")?;
    let id = Identity::load(dir)?;
    let expected = pin(dir)?;
    let acceptor = TlsAcceptor::from(pki::server_config(&id.ca, &id.cert, &id.key)?);
    let listener = TcpListener::bind(("127.0.0.1", port)).await?;
    let weights_mb = fs::metadata(model)?.len().div_ceil(1024 * 1024);
    let mut ring = if let Some(file) = plan {
        Some(
            Ring::open(
                dir,
                file,
                &record.sha256,
                1,
                Memory {
                    weights_mb,
                    local_mb,
                    overhead_mb,
                },
            )
            .await
            .context("Ring unavailable")?,
        )
    } else {
        ensure!(
            weights_mb.saturating_add(overhead_mb) <= local_mb,
            "Model exceeds local budget"
        );
        None
    };
    let backend = TcpListener::bind("127.0.0.1:0").await?.local_addr()?.port();
    let mut cmd = Command::new(std::env::current_exe()?.with_file_name("llama-server"));
    let slots = std::env::var_os("LLAMA_ARG_SLOT_SAVE_PATH");
    cmd.env_clear().arg("-m").arg(model).args([
        "--host",
        "127.0.0.1",
        "--port",
        &backend.to_string(),
        "-c",
        "8192",
        "--jinja",
        "-np",
        "1",
        "--cache-ram",
        "1024",
        "--alias",
        &record.sha256,
        "--no-webui",
    ]);
    if let Some(slots) = slots {
        cmd.env("LLAMA_ARG_SLOT_SAVE_PATH", slots);
    }
    if let Some(pool) = &ring {
        cmd.args(&pool.args);
        model::configure(&mut cmd, Some(&record));
    }
    let stop = shutdown_signal()?;
    let mut child = cmd.kill_on_drop(true).spawn()?;
    let status = tokio::select! {
        _=stop=>0,
        exit=child.wait()=>anyhow::bail!("Inference engine exited: {}",exit?),
        _=async {
            if let Some(pool)=&mut ring {pool.disconnected().await} else {std::future::pending().await}
        }=>75,
        result=async {
            health(backend).await?;
            eprintln!("Mutua engine ready");
            forward(listener,acceptor,expected,backend).await
        }=>{result?;0},
    };
    if child.try_wait()?.is_none() {
        child.kill().await?;
    }
    if status == 75 {
        std::process::exit(75)
    }
    Ok(())
}
