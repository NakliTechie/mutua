//! 1 Jan 2027. Exercise native process lifetime without loading a model.
#![cfg(target_os = "macos")]
use std::{
    fs,
    net::{TcpListener, TcpStream},
    os::unix::fs::PermissionsExt,
    path::PathBuf,
    process::{Child, Command},
    thread::sleep,
    time::Duration,
};

struct Fixture(PathBuf);
impl Drop for Fixture {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.0);
    }
}
fn setup(label: &str, backend: &str) -> (Fixture, Command, u16) {
    let root = std::env::temp_dir().join(format!("mutua-{label}-{}", std::process::id()));
    fs::create_dir(&root).unwrap();
    let f = Fixture(root.clone());
    let bin = root.join("mutua-ring");
    fs::copy(env!("CARGO_BIN_EXE_mutua-ring"), &bin).unwrap();
    let pair = root.join("pair");
    assert!(Command::new(&bin)
        .arg("--data-dir")
        .arg(&pair)
        .arg("pair")
        .status()
        .unwrap()
        .success());
    let stub = root.join(backend);
    fs::write(
        &stub,
        format!(
            "#!/bin/sh\necho $$ > '{}'\nexec /bin/sleep 12\n",
            root.join("pid").display()
        ),
    )
    .unwrap();
    fs::set_permissions(stub, fs::Permissions::from_mode(0o700)).unwrap();
    let port = TcpListener::bind("127.0.0.1:0")
        .unwrap()
        .local_addr()
        .unwrap()
        .port();
    (f, Command::new(bin), port)
}
fn observe(f: &Fixture, mut child: Child, port: u16) -> (bool, bool, bool) {
    for _ in 0..100 {
        if f.0.join("pid").exists() || child.try_wait().unwrap().is_some() {
            break;
        }
        sleep(Duration::from_millis(20));
    }
    let premature = TcpStream::connect(("127.0.0.1", port)).is_ok();
    let pid = fs::read_to_string(f.0.join("pid")).unwrap_or_default();
    if child.try_wait().unwrap().is_none() {
        Command::new("/bin/kill")
            .arg("-TERM")
            .arg(child.id().to_string())
            .status()
            .unwrap();
    }
    child.wait().unwrap();
    let orphan = !pid.is_empty()
        && Command::new("/bin/kill")
            .args(["-0", pid.trim()])
            .output()
            .unwrap()
            .status
            .success();
    if orphan {
        Command::new("/bin/kill")
            .args(["-TERM", pid.trim()])
            .status()
            .unwrap();
    }
    (!pid.is_empty(), premature, orphan)
}
fn worker(explicit: bool, label: &str) -> (bool, bool, bool) {
    let (f, mut cmd, port) = setup(label, "ggml-rpc-server");
    cmd.arg("--data-dir").arg(f.0.join("pair/lender")).args([
        "worker",
        "--listen",
        &format!("127.0.0.1:{port}"),
        "--coordinator",
        &"a".repeat(64),
        "--device",
        "MTL0",
    ]);
    if explicit {
        cmd.arg("--rpc-server").arg(f.0.join("ggml-rpc-server"));
    }
    observe(&f, cmd.spawn().unwrap(), port)
}
#[test]
fn default_worker_uses_sibling() {
    assert!(worker(false, "sibling").0);
}
#[test]
fn worker_waits_for_backend() {
    assert_eq!(worker(true, "delayed"), (true, false, false));
}
#[test]
fn direct_signal_reaps_engine() {
    let (f, mut cmd, port) = setup("shutdown", "llama-server");
    let model = f.0.join("test.gguf");
    fs::write(&model, b"abc").unwrap();
    fs::set_permissions(&model, fs::Permissions::from_mode(0o400)).unwrap();
    let dir = f.0.join("pair/borrower");
    mutua_ring::model::index(
        &dir,
        &model,
        "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad",
    )
    .unwrap();
    let child = cmd
        .arg("--data-dir")
        .arg(dir)
        .arg("run")
        .arg("--model")
        .arg(model)
        .args([
            "--port",
            &port.to_string(),
            "--local-mib",
            "10",
            "--overhead-mib",
            "1",
        ])
        .spawn()
        .unwrap();
    let (started, _, orphan) = observe(&f, child, port);
    assert!(started && !orphan);
}
