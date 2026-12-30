import os
import shutil
import struct
import tempfile

from .common import (
    CONTAINER_FLAG_ENTRY_HASHES,
    CONTAINER_HEADER_SIZE,
    CONTAINER_MAGIC,
    guess_mime_code,
)

_HEADER_STRUCT = struct.Struct("<8sIIQQQQQQ")
_TOC_ENTRY_STRUCT = struct.Struct("<HBBQQ32s")


def _align8(value: int) -> int:
    return (value + 7) & ~7


def write_3xamer_atomic(
    resolved_path: str,
    manifest_bytes: bytes,
    file_entries: list[tuple[str, str, str]],
) -> None:
    """Write a .3xamer v1 binary package atomically.

    Each item in file_entries is (rel_path, abs_path, sha256_hex).
    Identical blobs (same SHA-256 + byte length) are stored only once.
    """
    out_dir = os.path.dirname(os.path.abspath(resolved_path))
    os.makedirs(out_dir, exist_ok=True)

    seen_paths: set[str] = set()
    dedup_offsets: dict[tuple[bytes, int], int] = {}
    blobs_to_write: list[tuple[str, int, int]] = []
    toc_parts: list[bytes] = []
    cur_data_len = 0

    for rel_path, abs_path, sha256_hex in file_entries:
        norm_path = rel_path.replace("\\", "/")
        if norm_path in seen_paths:
            raise ValueError(f"Duplicate archive path in .3xamer export: {norm_path}")
        seen_paths.add(norm_path)

        path_bytes = norm_path.encode("utf-8")
        if len(path_bytes) > 0xFFFF:
            raise ValueError(f"Archive path exceeds 65535 UTF-8 bytes: {norm_path}")

        sha_bytes = bytes.fromhex(sha256_hex)
        if len(sha_bytes) != 32:
            raise ValueError(f"Invalid SHA-256 digest length for: {norm_path}")

        blob_size = os.path.getsize(abs_path)
        dedup_key = (sha_bytes, blob_size)
        if dedup_key in dedup_offsets:
            rel_offset = dedup_offsets[dedup_key]
        else:
            rel_offset = cur_data_len
            padded_size = _align8(blob_size)
            pad_len = padded_size - blob_size
            dedup_offsets[dedup_key] = rel_offset
            blobs_to_write.append((abs_path, blob_size, pad_len))
            cur_data_len += padded_size

        mime_code = guess_mime_code(norm_path)
        toc_parts.append(
            _TOC_ENTRY_STRUCT.pack(
                len(path_bytes), mime_code, 0, rel_offset, blob_size, sha_bytes
            )
            + path_bytes
        )

    manifest_offset = CONTAINER_HEADER_SIZE
    manifest_length = len(manifest_bytes)
    manifest_pad = _align8(manifest_length) - manifest_length

    toc_bytes = b"".join(toc_parts)
    toc_offset = manifest_offset + manifest_length + manifest_pad
    toc_length = len(toc_bytes)
    toc_pad = _align8(toc_length) - toc_length

    data_offset = toc_offset + toc_length + toc_pad
    total_size = data_offset + cur_data_len

    header = _HEADER_STRUCT.pack(
        CONTAINER_MAGIC,
        CONTAINER_FLAG_ENTRY_HASHES,
        len(file_entries),
        manifest_offset,
        manifest_length,
        toc_offset,
        toc_length,
        data_offset,
        total_size,
    )

    fd, tmp_path = tempfile.mkstemp(suffix=".tmp", dir=out_dir)
    os.close(fd)
    try:
        with open(tmp_path, "wb") as out:
            out.write(header)
            out.write(manifest_bytes)
            if manifest_pad:
                out.write(b"\x00" * manifest_pad)
            out.write(toc_bytes)
            if toc_pad:
                out.write(b"\x00" * toc_pad)
            for abs_path, _blob_size, pad_len in blobs_to_write:
                with open(abs_path, "rb") as src:
                    shutil.copyfileobj(src, out, length=1024 * 1024)
                if pad_len:
                    out.write(b"\x00" * pad_len)
            if out.tell() != total_size:
                raise RuntimeError(
                    f"Unexpected .3xamer output size: wrote {out.tell()}, expected {total_size}"
                )
        os.replace(tmp_path, resolved_path)
    except Exception:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)
        raise