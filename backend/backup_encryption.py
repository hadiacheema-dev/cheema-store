"""Authenticated backup-file encryption and Windows user key protection."""
from ctypes import POINTER, Structure, byref, cast, create_string_buffer, c_ubyte, c_void_p, string_at
from ctypes import wintypes
from hashlib import sha256
import os
from pathlib import Path
import re

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from service_credentials import read_systemd_credential


MAGIC = b"CHMABK02"
KEY_BYTES = 32
NONCE_BYTES = 12
TAG_BYTES = 16
CHUNK_BYTES = 1024 * 1024
DPAPI_UI_FORBIDDEN = 0x1


class EncryptionError(RuntimeError):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


class _DataBlob(Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", POINTER(c_ubyte))]


def parse_recovery_key(value):
    if not isinstance(value, str) or not re.fullmatch(r"[a-fA-F0-9]{64}", value.strip()):
        raise EncryptionError("INVALID_RECOVERY_KEY")
    return bytes.fromhex(value.strip())


def recovery_key_text(key):
    if not isinstance(key, bytes) or len(key) != KEY_BYTES:
        raise EncryptionError("INVALID_ENCRYPTION_KEY")
    return key.hex()


def _blob(data):
    buffer = create_string_buffer(data, len(data))
    return _DataBlob(len(data), cast(buffer, POINTER(c_ubyte))), buffer


def _dpapi(data, entropy, *, protect):
    if os.name != "nt":
        raise EncryptionError("WINDOWS_USER_KEY_PROTECTION_REQUIRED")
    from ctypes import WinDLL

    source, source_buffer = _blob(data)
    optional_entropy, entropy_buffer = _blob(entropy)
    output = _DataBlob()
    description = wintypes.LPWSTR()
    crypt32 = WinDLL("crypt32", use_last_error=True)
    kernel32 = WinDLL("kernel32", use_last_error=True)
    function = crypt32.CryptProtectData if protect else crypt32.CryptUnprotectData
    function.restype = wintypes.BOOL
    if protect:
        function.argtypes = [POINTER(_DataBlob), wintypes.LPCWSTR, POINTER(_DataBlob),
                             c_void_p, c_void_p, wintypes.DWORD, POINTER(_DataBlob)]
        succeeded = function(byref(source), "Cheema Atta Chakki backup key",
                             byref(optional_entropy), None, None, DPAPI_UI_FORBIDDEN, byref(output))
    else:
        function.argtypes = [POINTER(_DataBlob), POINTER(wintypes.LPWSTR), POINTER(_DataBlob),
                             c_void_p, c_void_p, wintypes.DWORD, POINTER(_DataBlob)]
        succeeded = function(byref(source), byref(description), byref(optional_entropy),
                             None, None, DPAPI_UI_FORBIDDEN, byref(output))
    if not succeeded:
        raise EncryptionError("WINDOWS_USER_KEY_PROTECTION_FAILED")
    try:
        return string_at(output.pbData, output.cbData)
    finally:
        kernel32.LocalFree.argtypes = [c_void_p]
        kernel32.LocalFree.restype = c_void_p
        kernel32.LocalFree(cast(output.pbData, c_void_p))
        if description:
            kernel32.LocalFree(cast(description, c_void_p))
        del source_buffer, entropy_buffer


SERVICE_KEY_MAGIC = b"CHMAWR01"


def _service_key_cipher():
    try:
        key = read_systemd_credential("backup-wrap", maximum=KEY_BYTES)
    except (OSError, ValueError) as error:
        raise EncryptionError("SERVICE_KEY_PROTECTION_UNAVAILABLE") from error
    if len(key) != KEY_BYTES:
        raise EncryptionError("SERVICE_KEY_PROTECTION_UNAVAILABLE")
    return AESGCM(key)


def protect_user_key(key, entropy):
    if not isinstance(key, bytes) or len(key) != KEY_BYTES:
        raise EncryptionError("INVALID_ENCRYPTION_KEY")
    if os.name == "nt":
        return _dpapi(key, entropy, protect=True)
    nonce = os.urandom(NONCE_BYTES)
    return SERVICE_KEY_MAGIC + nonce + _service_key_cipher().encrypt(nonce, key, entropy)


def unprotect_user_key(ciphertext, entropy):
    if os.name == "nt":
        key = _dpapi(ciphertext, entropy, protect=False)
    else:
        prefix = len(SERVICE_KEY_MAGIC)
        payload = prefix + NONCE_BYTES
        if (not ciphertext.startswith(SERVICE_KEY_MAGIC)
                or len(ciphertext) != payload + KEY_BYTES + TAG_BYTES):
            raise EncryptionError("INVALID_ENCRYPTION_KEY")
        try:
            key = _service_key_cipher().decrypt(ciphertext[prefix:payload], ciphertext[payload:], entropy)
        except InvalidTag as error:
            raise EncryptionError("SERVICE_KEY_PROTECTION_UNAVAILABLE") from error
    if len(key) != KEY_BYTES:
        raise EncryptionError("INVALID_ENCRYPTION_KEY")
    return key


def encrypt_file(source_path, destination_path, key, associated_data):
    if len(key) != KEY_BYTES:
        raise EncryptionError("INVALID_ENCRYPTION_KEY")
    nonce = os.urandom(NONCE_BYTES)
    encryptor = Cipher(algorithms.AES(key), modes.GCM(nonce)).encryptor()
    encryptor.authenticate_additional_data(associated_data)
    digest = sha256()
    created = False
    completed = False
    try:
        with open(source_path, "rb") as source, open(destination_path, "xb") as target:
            created = True
            target.write(MAGIC)
            target.write(nonce)
            digest.update(MAGIC)
            digest.update(nonce)
            while True:
                plain = source.read(CHUNK_BYTES)
                if not plain:
                    break
                encrypted = encryptor.update(plain)
                target.write(encrypted)
                digest.update(encrypted)
            tail = encryptor.finalize()
            if tail:
                target.write(tail)
                digest.update(tail)
            target.write(encryptor.tag)
            digest.update(encryptor.tag)
            target.flush()
            os.fsync(target.fileno())
        completed = True
        return {"sha256": digest.hexdigest(), "file_size": Path(destination_path).stat().st_size}
    except OSError as error:
        raise EncryptionError("ENCRYPTED_BACKUP_WRITE_FAILED") from error
    finally:
        if created and not completed:
            Path(destination_path).unlink(missing_ok=True)


def decrypt_file(source_path, destination_path, key, associated_data):
    if len(key) != KEY_BYTES:
        raise EncryptionError("INVALID_ENCRYPTION_KEY")
    created = False
    completed = False
    try:
        size = Path(source_path).stat().st_size
        if size < len(MAGIC) + NONCE_BYTES + TAG_BYTES:
            raise EncryptionError("ENCRYPTED_BACKUP_CORRUPTED")
        with open(source_path, "rb") as source:
            header = source.read(len(MAGIC) + NONCE_BYTES)
            if len(header) != len(MAGIC) + NONCE_BYTES or header[:len(MAGIC)] != MAGIC:
                raise EncryptionError("ENCRYPTED_BACKUP_FORMAT_INVALID")
            nonce = header[len(MAGIC):]
            source.seek(-TAG_BYTES, os.SEEK_END)
            tag = source.read(TAG_BYTES)
            ciphertext_bytes = size - len(header) - TAG_BYTES
            source.seek(len(header))
            decryptor = Cipher(algorithms.AES(key), modes.GCM(nonce, tag)).decryptor()
            decryptor.authenticate_additional_data(associated_data)
            digest = sha256()
            written = 0
            with open(destination_path, "xb") as target:
                created = True
                while written < ciphertext_bytes:
                    block = source.read(min(CHUNK_BYTES, ciphertext_bytes - written))
                    if not block:
                        raise EncryptionError("ENCRYPTED_BACKUP_CORRUPTED")
                    written += len(block)
                    plain = decryptor.update(block)
                    target.write(plain)
                    digest.update(plain)
                tail = decryptor.finalize()
                if tail:
                    target.write(tail)
                    digest.update(tail)
                target.flush()
                os.fsync(target.fileno())
        completed = True
        return {"sha256": digest.hexdigest(), "file_size": Path(destination_path).stat().st_size}
    except InvalidTag as error:
        raise EncryptionError("ENCRYPTED_BACKUP_AUTHENTICATION_FAILED") from error
    except OSError as error:
        raise EncryptionError("ENCRYPTED_BACKUP_READ_FAILED") from error
    finally:
        if created and not completed:
            Path(destination_path).unlink(missing_ok=True)
