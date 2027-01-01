//! A trusted operator can validate a local, read-only GGUF once at enrolment.
//! Never source a digest from a peer or from the model directory.
use anyhow::{ensure, Result};
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};
use std::{
    fs::{self, File},
    io::Read,
    path::{Path, PathBuf},
};
use tokio::process::Command;

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct Verified {
    path: PathBuf,
    stamp: String,
    pub sha256: String,
}

const RECORD: &str = "ring-model.json";

#[cfg(target_os = "macos")]
fn stamp(f: &File) -> Result<String> {
    use std::os::unix::fs::MetadataExt;
    let m = f.metadata()?;
    ensure!(
        m.is_file() && m.permissions().readonly(),
        "Expected a read-only local model"
    );
    Ok(format!(
        "{}:{}:{}:{}:{}:{}:{}",
        m.dev(),
        m.ino(),
        m.len(),
        m.mtime(),
        m.mtime_nsec(),
        m.ctime(),
        m.ctime_nsec()
    ))
}

#[cfg(not(target_os = "macos"))]
fn stamp(_: &File) -> Result<String> {
    anyhow::bail!("Indexed model loading currently requires macOS")
}

fn valid(s: &str) -> bool {
    s.len() == 64
        && s.bytes()
            .all(|c| c.is_ascii_hexdigit() && !c.is_ascii_uppercase())
}

pub fn index(dir: &Path, model: &Path, expected: &str) -> Result<()> {
    ensure!(valid(expected), "Expected a lowercase SHA-256 digest");
    let path = model.canonicalize()?;
    let mut f = File::open(&path)?;
    let before = stamp(&f)?;
    let mut h = Sha256::new();
    let mut buf = vec![0; 1 << 20];
    loop {
        let n = f.read(&mut buf)?;
        if n == 0 {
            break;
        }
        h.update(&buf[..n]);
    }
    ensure!(
        format!("{:x}", h.finalize()) == expected,
        "Model digest mismatch"
    );
    ensure!(
        stamp(&f)? == before && stamp(&File::open(&path)?)? == before,
        "Model changed during verification"
    );
    let record = Verified {
        path,
        stamp: before,
        sha256: expected.into(),
    };
    let tmp = dir.join(format!("{}.{}", RECORD, std::process::id()));
    use std::io::Write;
    let mut out = File::options().write(true).create_new(true).open(&tmp)?;
    out.write_all(&serde_json::to_vec(&record)?)?;
    out.sync_all()?;
    fs::rename(tmp, dir.join(RECORD))?;
    Ok(())
}

pub fn lookup(dir: &Path, path: &Path) -> Result<Option<Verified>> {
    let data = match fs::read(dir.join(RECORD)) {
        Ok(bytes) => bytes,
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => return Ok(None),
        Err(e) => return Err(e.into()),
    };
    let record: Verified = serde_json::from_slice(&data)?;
    if record.path != path.canonicalize()? {
        return Ok(None);
    }
    ensure!(
        valid(&record.sha256) && stamp(&File::open(path)?)? == record.stamp,
        "Indexed model changed. Verify it again before loading."
    );
    Ok(Some(record))
}

pub fn configure(cmd: &mut Command, record: Option<&Verified>) {
    cmd.env_remove("RING_FILE_ID")
        .env_remove("RING_MODEL_SHA256");
    if let Some(r) = record {
        cmd.env("RING_FILE_ID", &r.stamp)
            .env("RING_MODEL_SHA256", &r.sha256);
    }
}

#[cfg(all(test, target_os = "macos"))]
mod tests {
    use super::*;
    use std::os::unix::fs::PermissionsExt;
    #[test]
    fn changed_or_replaced_files_require_reverification() -> Result<()> {
        let root = std::env::temp_dir().join(format!("ring-index-{}", std::process::id()));
        fs::create_dir(&root)?;
        let file = root.join("test.gguf");
        let digest = format!("{:x}", Sha256::digest(b"abc"));
        fs::write(&file, b"abc")?;
        assert!(lookup(&root, &file)?.is_none());
        assert!(index(&root, &file, &digest).is_err());
        fs::set_permissions(&file, fs::Permissions::from_mode(0o400))?;
        assert!(index(&root, &file, &"0".repeat(64)).is_err());
        index(&root, &file, &digest)?;
        assert_eq!(lookup(&root, &file)?.unwrap().sha256, digest);
        let other = root.join("other.gguf");
        fs::write(&other, b"xyz")?;
        fs::set_permissions(&other, fs::Permissions::from_mode(0o400))?;
        assert!(lookup(&root, &other)?.is_none());
        fs::rename(&other, &file)?;
        assert!(lookup(&root, &file).is_err());
        fs::remove_file(file)?;
        fs::remove_file(root.join(RECORD))?;
        fs::remove_dir(root)?;
        Ok(())
    }
}
