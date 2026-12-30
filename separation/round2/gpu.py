"""Read the whole-board memory counter without polling nvidia-smi processes."""
import ctypes as c
import os
from pathlib import Path
import threading
from time import perf_counter


class Memory(c.Structure):
    _fields_ = [(name, c.c_ulonglong) for name in ("total", "free", "used")]


class Board:
    def __init__(self):
        self.lib = c.CDLL(str(Path(os.environ["SystemRoot"]) / "System32/nvml.dll"))
        self.handle = c.c_void_p()
        self.readings = []
        self.stop = threading.Event()
        self.worker = threading.Thread(target=self.poll, daemon=True)

    def call(self, fn, *args):
        code = getattr(self.lib, fn)(*args)
        if code:
            raise RuntimeError(f"{fn} returned {code}")

    def read(self):
        memory = Memory()
        self.call("nvmlDeviceGetMemoryInfo", self.handle, c.byref(memory))
        self.readings.append((round(perf_counter() - self.start, 3), memory.used))

    def poll(self):
        while not self.stop.wait(.1):
            self.read()

    def __enter__(self):
        self.start = perf_counter()
        self.call("nvmlInit_v2")
        self.call("nvmlDeviceGetHandleByIndex_v2", c.c_uint(0), c.byref(self.handle))
        self.read()
        self.worker.start()
        return self

    def __exit__(self, *_):
        self.stop.set()
        self.worker.join()
        self.read()
        self.call("nvmlShutdown")

    def stats(self):
        return {"board_start_bytes": self.readings[0][1],
                "board_peak_bytes": max(y for _, y in self.readings),
                "board_samples": len(self.readings),
                "board_meter": "NVML nvmlDeviceGetMemoryInfo GPU 0, 100 ms nominal, all processes",
                "max_interval_sec": round(max(b[0] - a[0] for a, b in zip(
                    self.readings, self.readings[1:])), 3)}
