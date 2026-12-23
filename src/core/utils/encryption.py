"""Encryption utilities for sensitive data."""

import base64
import binascii
import logging

from cryptography.fernet import Fernet, InvalidToken
from pydantic import GetCoreSchemaHandler
from pydantic_core import CoreSchema, core_schema

from src.core.config import get_settings

logger = logging.getLogger(__name__)


def _get_encryption_key() -> bytes:
    """Get encryption key from environment variable.

    Returns:
        Encryption key as bytes.

    Raises:
        ValueError: If ENCRYPTION_KEY environment variable is not set.
    """
    key = get_settings().auth.encryption_key
    if not key:
        raise ValueError(
            "ENCRYPTION_KEY environment variable not set. "
            "Generate a key with: python -c 'from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())'"
        )
    return key.encode()


def encrypt_api_key(plaintext: str) -> str:
    """Encrypt API key for storage.

    Args:
        plaintext: API key in plaintext.

    Returns:
        Encrypted API key as base64-encoded string.

    Raises:
        ValueError: If ENCRYPTION_KEY is not set or plaintext is empty.
    """
    if not plaintext:
        raise ValueError("Cannot encrypt empty string")

    key = _get_encryption_key()
    fernet = Fernet(key)
    encrypted = fernet.encrypt(plaintext.encode())
    return encrypted.decode()


def decrypt_api_key(ciphertext: str) -> str:
    """Decrypt API key for use.

    Args:
        ciphertext: Encrypted API key as base64-encoded string.

    Returns:
        Decrypted API key in plaintext.

    Raises:
        ValueError: If ENCRYPTION_KEY is not set, ciphertext is empty, or decryption fails.
    """
    if not ciphertext:
        raise ValueError("Cannot decrypt empty string")

    try:
        key = _get_encryption_key()
        fernet = Fernet(key)
        decrypted = fernet.decrypt(ciphertext.encode())
        return decrypted.decode()
    except InvalidToken:
        logger.error("Failed to decrypt API key - invalid token or wrong encryption key")
        raise ValueError("Invalid encrypted data or wrong encryption key")
    except Exception as e:
        logger.error(f"Unexpected error during decryption: {e}")
        raise ValueError(f"Decryption failed: {e}")


def is_encrypted(value: str | None) -> bool:
    """Check if a value appears to be encrypted.

    This is a heuristic check based on Fernet token format.
    Fernet tokens are base64-encoded and start with 'gAAAAA'.

    Args:
        value: String to check, or None.

    Returns:
        True if value appears to be encrypted, False otherwise.
    """
    if not value:
        return False

    # Fernet tokens are base64 and have a specific prefix
    # Try to decrypt - if it works, it's encrypted
    try:
        decrypt_api_key(value)
        return True
    except Exception:
        return False


def generate_encryption_key() -> str:
    """Generate a new Fernet encryption key.

    Returns:
        New encryption key as string.
    """
    return Fernet.generate_key().decode()


def _is_fernet_token(value: str) -> bool:
    """Whether *value* has a Fernet token's form: URL-safe base64 of a version byte 0x80, a
    timestamp, an IV, whole AES blocks and an HMAC. The form only, so no key is needed."""
    try:
        token = base64.urlsafe_b64decode(value.encode("ascii"))
    except (UnicodeEncodeError, binascii.Error, ValueError):
        return False
    # 1 version + 8 timestamp + 16 IV + at least one 16-byte block + 32 HMAC
    return len(token) >= 73 and token[0] == 0x80 and (len(token) - 57) % 16 == 0


class Secret:
    """A stored secret: the Fernet ciphertext, decrypted only when read.

    The stored form is the ciphertext, so a settings document that holds a ``Secret``
    serializes the ciphertext and never the value. :meth:`reveal` decrypts, at the one moment
    the value is used (an adapter building its client). A key that cannot decrypt raises
    ``AdCPConfigurationError`` there, for the one tenant whose settings hold it. Checking that
    a secret is present needs no decryption: a field typed ``Secret | None`` is present when it
    is not ``None``.

    Build one from a value with :meth:`encrypt`; pydantic validates one from its stored
    ciphertext.
    """

    __slots__ = ("_ciphertext",)

    def __init__(self, ciphertext: str) -> None:
        """Hold *ciphertext*, which must be a Fernet token: a plaintext value is refused, never stored.

        Raises:
            ValueError: *ciphertext* is not a Fernet token (pydantic reports it as a validation error).
        """
        if not _is_fernet_token(ciphertext):
            raise ValueError("A secret holds a Fernet token, not a plaintext value")
        self._ciphertext = ciphertext

    @classmethod
    def encrypt(cls, plaintext: str) -> "Secret":
        """The secret holding *plaintext*, encrypted with this deployment's key."""
        return cls(encrypt_api_key(plaintext))

    @property
    def ciphertext(self) -> str:
        """The stored form."""
        return self._ciphertext

    def reveal(self) -> str:
        """The value, decrypted.

        Raises:
            AdCPConfigurationError: This deployment's key cannot decrypt the value.
        """
        from src.core.exceptions import AdCPConfigurationError

        try:
            return decrypt_api_key(self._ciphertext)
        except ValueError as exc:
            raise AdCPConfigurationError(internal_detail=exc) from exc

    def __eq__(self, other: object) -> bool:
        return isinstance(other, Secret) and other._ciphertext == self._ciphertext

    def __hash__(self) -> int:
        return hash(self._ciphertext)

    def __repr__(self) -> str:
        return "Secret('**********')"

    @classmethod
    def __get_pydantic_core_schema__(cls, source_type: object, handler: GetCoreSchemaHandler) -> CoreSchema:
        """Validate from a ``Secret`` or its stored ciphertext; serialize to the ciphertext."""
        from_ciphertext = core_schema.no_info_after_validator_function(cls, core_schema.str_schema(min_length=1))
        return core_schema.json_or_python_schema(
            json_schema=from_ciphertext,
            python_schema=core_schema.union_schema([core_schema.is_instance_schema(cls), from_ciphertext]),
            serialization=core_schema.plain_serializer_function_ser_schema(lambda secret: secret.ciphertext),
        )
