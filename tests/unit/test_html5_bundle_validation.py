"""Pure ZIP validation: resource budgets precede any member decompression."""

import struct
import zipfile

import pytest

from src.core.tools._creative_trafficking import _is_intact_zip
from tests.factories.creative_asset import html5_zip_bundle


@pytest.mark.parametrize("compression", [zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED])
def test_intact_supported_bundle(compression):
    assert _is_intact_zip(html5_zip_bundle(compression=compression))


@pytest.mark.parametrize(
    "bundle",
    [
        html5_zip_bundle(content=b"x" * (10 * 1024 * 1024 + 1), compression=zipfile.ZIP_DEFLATED),
        html5_zip_bundle(content=b"x" * (6 * 1024 * 1024), compression=zipfile.ZIP_DEFLATED, members=2),
        html5_zip_bundle(members=1025),
        html5_zip_bundle(compression=zipfile.ZIP_BZIP2),
        html5_zip_bundle(compression=zipfile.ZIP_LZMA),
    ],
    ids=["expanded-byte-budget", "aggregate-expanded-budget", "member-budget", "bzip2", "lzma"],
)
def test_archive_budget_and_method_refused_before_any_member_opens(bundle, monkeypatch):
    def must_not_open(*args, **kwargs):
        raise AssertionError("unsafe ZIP metadata must be refused before decompression")

    monkeypatch.setattr(zipfile.ZipFile, "open", must_not_open)
    assert not _is_intact_zip(bundle)


@pytest.mark.parametrize("compression", [zipfile.ZIP_DEFLATED, zipfile.ZIP_BZIP2, zipfile.ZIP_LZMA])
def test_damaged_compressed_member_is_unusable(compression):
    assert not _is_intact_zip(html5_zip_bundle(compression=compression, damaged=True))


@pytest.mark.parametrize(
    "bundle",
    [
        html5_zip_bundle(content=b"x" * (10 * 1024 * 1024), compression=zipfile.ZIP_DEFLATED),
        html5_zip_bundle(members=1024),
    ],
    ids=["expanded-boundary", "member-boundary"],
)
def test_archive_exactly_at_budget_is_accepted(bundle):
    assert _is_intact_zip(bundle)


def test_invalid_utf8_directory_filename_is_unusable():
    bundle = bytearray(html5_zip_bundle())
    central = bundle.index(b"PK\x01\x02")
    struct.pack_into("<H", bundle, central + 8, 0x800)
    bundle[central + 46] = 0xFF
    assert not _is_intact_zip(bytes(bundle))
