"""The signing key of an app (one per app, created once and kept forever).

Android installs an update over an existing app only when both are signed with the same key, so the key is made
here when the app is created, stored encrypted in the bot's database, and copied to the repo as GitHub secrets.
"""
import base64
import datetime as dt
import secrets

from cryptography import x509
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.serialization import PrivateFormat, pkcs12
from cryptography.x509.oid import NameOID

ALIAS = "upload"


def make(common_name: str = "APK Factory", years: int = 30) -> dict:
    """-> {"b64": PKCS12 keystore in base64, "password": ..., "alias": "upload"}"""
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, (common_name or "APK Factory")[:60])])
    now = dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=1)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now)
            .not_valid_after(now + dt.timedelta(days=365 * years)).sign(key, hashes.SHA256()))
    password = secrets.token_urlsafe(18)
    # the classic PKCS12 format (3DES + SHA1 MAC): every Java version and apksigner read it
    enc = (PrivateFormat.PKCS12.encryption_builder().kdf_rounds(50000)
           .key_cert_algorithm(pkcs12.PBES.PBESv1SHA1And3KeyTripleDESCBC).hmac_hash(hashes.SHA1())
           .build(password.encode()))
    p12 = pkcs12.serialize_key_and_certificates(ALIAS.encode(), key, cert, None, enc)
    return {"b64": base64.b64encode(p12).decode(), "password": password, "alias": ALIAS}


def check(ks: dict) -> bool:
    try:
        k, c, _ = pkcs12.load_key_and_certificates(base64.b64decode(ks["b64"]), ks["password"].encode())
        return k is not None and c is not None
    except (ValueError, KeyError, TypeError):
        return False
