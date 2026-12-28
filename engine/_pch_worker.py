"""Private E3 worker. Only load session-generated objects and prevalidated data."""
import ctypes as ct
from pathlib import Path
import sys


def run(so, ds, size, maps, rounds):
    n, m, it = int(size), int(maps), int(rounds)
    if not (1 <= n <= 64 and 1 <= m <= 32 and 1 <= it <= 32768):
        raise ValueError("invalid batch shape")
    lib = ct.CDLL(so)
    ds_buf = ct.create_string_buffer(Path(ds).read_bytes())
    idx, lengths, checks = (ct.c_int * n)(), (ct.c_int64 * n)(), (ct.c_uint64 * n)()
    func = lib.e3_run_fat_batch
    func.argtypes = [ct.c_void_p, ct.c_int, ct.c_int, ct.POINTER(ct.c_int),
                     ct.POINTER(ct.c_int64), ct.POINTER(ct.c_uint64)]
    func.restype = ct.c_double
    func(ds_buf, m, it, idx, lengths, checks)
    for row in zip(idx, lengths, checks):
        print(*row)


if __name__ == "__main__":
    run(*sys.argv[1:])
