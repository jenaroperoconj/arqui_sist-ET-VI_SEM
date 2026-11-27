"""Provision TLS identities for containers in this local Compose project."""
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import NamedTemporaryFile

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

SERVICES = ("api", "mysql", "rabbitmq", "localhost")


def name(common_name):
    return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, common_name)])


def save(path, data):
    # Per-service read-only volumes isolate the keys from other containers.
    with NamedTemporaryFile(dir=path.parent, delete=False) as staging:
        staging.write(data)
        staging_path = Path(staging.name)
    staging_path.chmod(0o444)
    os.replace(staging_path, path)


def builder(subject, issuer, public_key, days):
    now = datetime.now(timezone.utc)
    return (x509.CertificateBuilder().subject_name(subject).issuer_name(issuer).public_key(public_key)
            .serial_number(x509.random_serial_number()).not_valid_before(now - timedelta(minutes=5))
            .not_valid_after(now + timedelta(days=days)))


def provision(trust, keys):
    directories = {host: keys / host for host in SERVICES}
    paths = [p / f for p in directories.values() for f in ("cert.pem", "key.pem", "ca.pem")]
    if trust.exists() and all(p.exists() for p in paths):
        for directory in directories.values():
            cert = x509.load_pem_x509_certificate((directory / "cert.pem").read_bytes())
            if cert.not_valid_after_utc <= datetime.now(timezone.utc):
                raise SystemExit("Certificado interno vencido. Renovar los volúmenes TLS con los servicios detenidos.")
        return
    ca = name("ShopFast local CA")
    key = rsa.generate_private_key(public_exponent=65537, key_size=3072)
    ca_cert = (builder(ca, ca, key.public_key(), 730)
               .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
               .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
               .add_extension(x509.KeyUsage(False, False, False, False, False, True, True, None, None), critical=True)
               .sign(key, hashes.SHA256()))
    ca_pem = ca_cert.public_bytes(serialization.Encoding.PEM)
    for host, directory in directories.items():
        server_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        cert = (builder(name(host), ca, server_key.public_key(), 365)
                .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
                .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(key.public_key()), critical=False)
                .add_extension(x509.SubjectKeyIdentifier.from_public_key(server_key.public_key()), critical=False)
                .add_extension(x509.SubjectAlternativeName([x509.DNSName(host)]), critical=False)
                .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
                .sign(key, hashes.SHA256()))
        save(directory / "cert.pem", cert.public_bytes(serialization.Encoding.PEM))
        save(directory / "key.pem", server_key.private_bytes(serialization.Encoding.PEM,
             serialization.PrivateFormat.TraditionalOpenSSL, serialization.NoEncryption()))
        save(directory / "ca.pem", ca_pem)
    save(trust, ca_pem)


if __name__ == "__main__":
    provision(Path("/trust/ca.pem"), Path("/keys"))
