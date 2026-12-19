"""Complete-packet SHA-256 without copying successful native results into Python.

This extends GlobalSim's existing thread-confined C-ABI binding. The borrowed
view is used only during this call and never escapes to a caller. Native memory
is not mutated until hashing finishes. A mismatch returns owned bytes from the
same execution, so callers can run the existing full strict validator.
"""
import ctypes
import hashlib
from native_engine import NativeRace


class NativeAuditRace(NativeRace):
    def _execute(self, seed):
        self._check()
        if not isinstance(seed, int) or not -(1 << 63) <= seed < (1 << 63):
            raise ValueError('Seed must be a signed 64-bit integer')
        self._success(self._lib.globalsim_run(self._handle, seed))
        size = self._lib.globalsim_size(self._handle)
        pointer = self._lib.globalsim_data(self._handle)
        if not size or not pointer:
            raise RuntimeError('GlobalSim returned no packet')
        return pointer, size

    def run_digest(self, seed, expected=None, *, capture=False):
        """Return (SHA-256 bytes, packet length, optional owned packet).

        ``expected`` is a 32-byte SHA-256 digest (not hexadecimal text). A packet
        is copied only for an expected mismatch or explicit capture. ``None``
        means measure/hash only. Every output byte is hashed in all modes.
        """
        if expected is not None and (not isinstance(expected, bytes) or len(expected) != 32):
            raise ValueError('Expected digest must be 32-byte SHA-256 bytes')
        pointer, size = self._execute(seed)
        owner = (ctypes.c_ubyte * size).from_address(pointer)
        view = memoryview(owner).cast('B').toreadonly()
        try:
            checksum = hashlib.sha256(view).digest()
            packet = bytes(view) if capture or (expected is not None and checksum != expected) else None
        finally:
            view.release()
        return checksum, size, packet
