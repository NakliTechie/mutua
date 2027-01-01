//! Each pair has an independent trust root. Its signing key is never serialised.
use anyhow::Result;
use rcgen::{BasicConstraints, CertificateParams, CertifiedIssuer, DnType, IsCa, KeyPair};
use rustls_pki_types::{pem::PemObject, CertificateDer, PrivateKeyDer};
use sha2::{Digest, Sha256};
use std::{fs, os::unix::fs::DirBuilderExt, path::Path, sync::Arc};
use tokio_rustls::rustls::{
    server::WebPkiClientVerifier, ClientConfig, RootCertStore, ServerConfig,
};

pub fn fingerprint(cert: &CertificateDer<'_>) -> String {
    format!("{:x}", Sha256::digest(cert.as_ref()))
}

pub fn pair(root: &Path) -> Result<()> {
    let mut ca = CertificateParams::new(Vec::new())?;
    ca.distinguished_name.push(DnType::CommonName, "Mutua pair");
    ca.key_usages = vec![
        rcgen::KeyUsagePurpose::KeyCertSign,
        rcgen::KeyUsagePurpose::CrlSign,
    ];
    ca.is_ca = IsCa::Ca(BasicConstraints::Unconstrained);
    let issuer = CertifiedIssuer::self_signed(ca, KeyPair::generate()?)?;
    fs::DirBuilder::new().mode(0o700).create(root)?;
    for (role, san) in [("borrower", "127.0.0.1"), ("lender", "lender.invalid")] {
        let dir = root.join(role);
        fs::DirBuilder::new().mode(0o700).create(&dir)?;
        let key = KeyPair::generate()?;
        let mut params = CertificateParams::new(vec![san.to_string()])?;
        params.distinguished_name.push(DnType::CommonName, role);
        let cert = params.signed_by(&key, &issuer)?;
        fs::write(dir.join("node.pem"), cert.pem())?;
        use std::{io::Write, os::unix::fs::OpenOptionsExt};
        fs::OpenOptions::new()
            .write(true)
            .create_new(true)
            .mode(0o600)
            .open(dir.join("node.key"))?
            .write_all(key.serialize_pem().as_bytes())?;
        fs::write(dir.join("ca.pem"), issuer.pem())?;
    }
    for (role, peer) in [("borrower", "lender"), ("lender", "borrower")] {
        fs::write(
            root.join(role).join("peer.pin"),
            super::pin(&root.join(peer))?,
        )?;
    }
    Ok(())
}

fn roots(ca: &str) -> Result<RootCertStore> {
    let mut roots = RootCertStore::empty();
    roots.add(CertificateDer::from_pem_slice(ca.as_bytes())?)?;
    Ok(roots)
}
pub fn server_config(ca: &str, cert: &str, key: &str) -> Result<Arc<ServerConfig>> {
    let verify = WebPkiClientVerifier::builder_with_provider(
        Arc::new(roots(ca)?),
        Arc::new(tokio_rustls::rustls::crypto::aws_lc_rs::default_provider()),
    )
    .build()?;
    Ok(Arc::new(
        ServerConfig::builder_with_provider(Arc::new(
            tokio_rustls::rustls::crypto::aws_lc_rs::default_provider(),
        ))
        .with_safe_default_protocol_versions()?
        .with_client_cert_verifier(verify)
        .with_single_cert(
            vec![CertificateDer::from_pem_slice(cert.as_bytes())?],
            PrivateKeyDer::from_pem_slice(key.as_bytes())?,
        )?,
    ))
}
pub fn client_config(ca: &str, cert: &str, key: &str) -> Result<ClientConfig> {
    Ok(ClientConfig::builder_with_provider(Arc::new(
        tokio_rustls::rustls::crypto::aws_lc_rs::default_provider(),
    ))
    .with_safe_default_protocol_versions()?
    .with_root_certificates(roots(ca)?)
    .with_client_auth_cert(
        vec![CertificateDer::from_pem_slice(cert.as_bytes())?],
        PrivateKeyDer::from_pem_slice(key.as_bytes())?,
    )?)
}
