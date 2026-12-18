"""T11 Windows benchmark. Only synthetic files are created in the temporary directory."""
from collections import Counter
from ctypes import WinDLL, Structure, byref, c_size_t, c_ulong, sizeof, wintypes
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time

PROJECT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(PROJECT / "app"), str(PROJECT / "vendor")]
import pikepdf as pdf
from main import Batch


class Memory(Structure):
    _fields_ = [("size", c_ulong), ("faults", c_ulong), ("peak", c_size_t),
                ("working", c_size_t), ("other", c_size_t * 6)]


kernel = WinDLL("kernel32", use_last_error=True)
kernel.GetCurrentProcess.restype = wintypes.HANDLE
memory_info = WinDLL("psapi", use_last_error=True).GetProcessMemoryInfo
memory_info.argtypes = (wintypes.HANDLE, wintypes.LPVOID, c_ulong)


def memory(handle):
    info = Memory(sizeof(Memory))
    if memory_info(handle, byref(info), info.size):
        return info.working, info.peak
    return 0, 0


def machine():
    # MEMORYSTATUSEX with the initial two DWORDs followed by seven DWORDLONG fields.
    buf = (wintypes.DWORD * 16)()
    buf[0] = sizeof(buf)
    if not kernel.GlobalMemoryStatusEx(byref(buf)):
        raise OSError("GlobalMemoryStatusEx failed")
    win = sys.getwindowsversion()
    return dict(windows_build=win.build, process_bits=sizeof(c_size_t)*8, logical_cpu=os.cpu_count(),
                ram_gib=round((buf[2] + (buf[3] << 32)) / 2**30, 2), python=sys.version.split()[0])


def size(directory):
    total = 0
    for path, _, files in os.walk(directory):
        for f in files:
            try:
                total += (Path(path) / f).stat().st_size
            except OSError:
                pass  # A private worker directory may already have been released.
    return total


class Monitor:
    """Sample only this coordinator and its direct PDF workers, without process enumeration."""
    def __init__(self, temp):
        self.temp = temp
        self.parent = kernel.GetCurrentProcess()
        self.working = self.parent_peak = self.worker_peak = self.scratch = self.count = 0
        self.worker = None
        self.lock = threading.Lock()
        self.done = threading.Event()
        self.thread = threading.Thread(target=self.run, daemon=True)

    def sample(self):
        with self.lock:
            me, peak = memory(self.parent)
            child, high = memory(self.worker._handle) if self.worker else (0, 0)
            self.parent_peak = max(self.parent_peak, peak)
            self.worker_peak = max(self.worker_peak, high)
            self.working = max(self.working, me + child)
            self.scratch = max(self.scratch, size(self.temp))

    def run(self):
        while not self.done.wait(0.05):
            self.sample()

    def __enter__(self):
        monitor = self
        self.original = subprocess.Popen

        class ObservedWorker(subprocess.Popen):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                monitor.worker = self
                monitor.count += 1

            def wait(self, *args, **kwargs):
                code = super().wait(*args, **kwargs)
                # Include the worker's final item.json and candidate before cleanup.
                monitor.sample()
                monitor.worker = None
                return code

        subprocess.Popen = ObservedWorker
        self.thread.start()
        return self

    def __exit__(self, *args):
        self.done.set()
        self.thread.join()
        subprocess.Popen = self.original
        self.sample()


def sample_pdf(index, kind):
    with pdf.new() as doc:
        doc.docinfo.Author = f"Example User {index}"
        page = doc.add_blank_page(page_size=(595, 842))
        font = pdf.Dictionary(Type=pdf.Name.Font, Subtype=pdf.Name.Type1, BaseFont=pdf.Name.Helvetica)
        page.Resources = pdf.Dictionary(Font=pdf.Dictionary(F1=font))
        lines = [f"BT /F1 12 Tf 48 790 Td 20 TL (Test scope {index}) Tj"]
        lines += [f"T* (Line {j}   Units {j + 1}   Price {j * 12}.50) Tj" for j in range(1, 26)]
        page.Contents = doc.make_stream(("\n".join(lines) + "\nET\n").encode("ascii"))
        if kind == "signed":
            field = doc.make_indirect(pdf.Dictionary(FT=pdf.Name.Sig, T="Synthetic signature field"))
            doc.Root.AcroForm = pdf.Dictionary(SigFlags=3, Fields=[field])
        options = {"encryption": pdf.Encryption(owner="owner", user="test")} if kind == "encrypted" else {}
        f = BytesIO()
        doc.save(f, **options)
        return f.getvalue()


def run(root):
    inp, scratch = root / "source", root / "work"
    for path in (inp, scratch):
        path.mkdir()
    originals = {}
    for i, kind in enumerate(["ready"] * 95 + ["signed"] * 3 + ["encrypted"] * 2):
        path = inp / f"{i:03}-{kind}.pdf"
        path.write_bytes(sample_pdf(i, kind))
        originals[path.name] = sha256(path.read_bytes()).digest()
    previous = tempfile.tempdir
    oldenv = {k: os.environ.get(k) for k in ("TEMP", "TMP", "TMPDIR")}
    try:
        tempfile.tempdir = str(scratch)
        os.environ.update({k: str(scratch) for k in oldenv})
        batch = Batch(None, lambda **event: None)
        print(json.dumps(dict(config=machine(), input_bytes=size(inp))), flush=True)
        with Monitor(scratch) as meter:
            start = time.perf_counter()
            batch.scan([inp], {})
            middle = time.perf_counter()
            scanned = dict(Counter(r["status"] for r in batch.rows))
            print(json.dumps(dict(scanned=scanned, scan_s=round(middle-start, 3))), flush=True)
            assert scanned == {"ready": 95, "review": 5}, batch.rows[0].get("errors")
            batch.clean(root)
            end = time.perf_counter()
    finally:
        tempfile.tempdir = previous
        for k, v in oldenv.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
    counts = dict(Counter(r["status"] for r in batch.rows))
    assert counts == {"cleaned": 95, "review": 5}, counts
    for row in batch.rows:
        name = row["name"]
        original = (inp / name).read_bytes()
        assert sha256(original).digest() == originals[name]
        dest = Path(row["dest"])
        if name.endswith("-ready.pdf"):
            assert row["pages"] == 1 and row["status"] == "cleaned"
            with pdf.open(dest) as doc:
                assert "/Author" not in doc.docinfo
        else:
            assert row["status"] == "review" and dest.read_bytes() == original
            assert dest.parent.name == ("已签章" if "signed" in name else "加密文件")
    assert len(list(batch.output.rglob("*.pdf"))) == 100
    assert meter.working and meter.worker_peak and meter.scratch
    print(json.dumps(dict(result=counts, scan_s=round(middle-start, 3), clean_s=round(end-middle, 3),
                          total_s=round(end-start, 3), parent_peak_bytes=meter.parent_peak,
                          worker_peak_bytes=meter.worker_peak, sampled_tree_peak_bytes=meter.working,
                          worker_count=meter.count, sample_ms=50, scratch_peak_bytes=meter.scratch,
                          scratch_end_bytes=size(scratch), output_bytes=size(batch.output),
                          originals_verified=100, unchanged_protected_files=5)), flush=True)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="Bid-T11-") as folder:
        run(Path(folder))
