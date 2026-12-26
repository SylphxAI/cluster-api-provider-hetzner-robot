#!/usr/bin/env python3
"""Build, ELF-audit, E2E-verify, and benchmark caphr pure-Silex edge server."""
import argparse, hashlib, json, signal, socket, struct, subprocess, sys, tempfile, time
from pathlib import Path

HERE = Path(__file__).resolve().parent


def elf_audit(path: Path):
    b = path.read_bytes()
    assert b[:4] == b"\x7fELF" and b[4] == 2 and b[5] == 1
    e_phoff = struct.unpack_from("<Q", b, 32)[0]
    e_phentsize, e_phnum = struct.unpack_from("<HH", b, 54)
    pt_load, pt_interp, pt_dyn = [], 0, 0
    for i in range(e_phnum):
        p_type, p_flags, _, _, _, p_filesz, p_memsz, _ = struct.unpack_from("<IIQQQQQQ", b, e_phoff + i * e_phentsize)
        if p_type == 1:
            pt_load.append((p_flags, hex(p_filesz), hex(p_memsz)))
        elif p_type == 3:
            pt_interp += 1
        elif p_type == 2:
            pt_dyn += 1
    assert pt_interp == 0 and pt_dyn == 0 and len(pt_load) == 2
    assert len(b) < 32 * 1024, f"ELF exceeds 32 KiB: {len(b)}"
    return {"bytes": len(b), "sha256": hashlib.sha256(b).hexdigest(), "pt_load": pt_load, "pt_interp": pt_interp, "pt_dynamic": pt_dyn, "relocs": 0}


def raw_req(port: int, data: bytes) -> tuple[int, bytes, bytes]:
    s = socket.create_connection(("127.0.0.1", port), timeout=3.0)
    try:
        try:
            s.sendall(data)
        except (BrokenPipeError, ConnectionResetError) as exc:
            sys.stderr.write(f"raw_req: sendall ended early ({exc})\n")
        buf = b""
        while b"\r\n\r\n" not in buf:
            d = s.recv(4096)
            if not d:
                break
            buf += d
        head, _, rest = buf.partition(b"\r\n\r\n")
        cl = 0
        for ln in head.split(b"\r\n")[1:]:
            if ln.lower().startswith(b"content-length:"):
                cl = int(ln.split(b":", 1)[1].strip())
        while len(rest) < cl:
            d = s.recv(4096)
            if not d:
                break
            rest += d
        code = int(head.split(b" ")[1]) if head.startswith(b"HTTP/1.1 ") else 0
        return code, head, rest[:cl]
    finally:
        s.close()


def req(port: int, method: str, target: str, hdrs=None, body: bytes = b"") -> tuple[int, bytes, bytes]:
    h = {"Host": "127.0.0.1", "Connection": "close"}
    if hdrs:
        h.update(hdrs)
    if body and "Content-Length" not in h:
        h["Content-Length"] = str(len(body))
    lines = [f"{method} {target} HTTP/1.1"] + [f"{k}: {v}" for k, v in h.items()]
    return raw_req(port, ("\r\n".join(lines) + "\r\n\r\n").encode() + body)


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def bench_ka(port: int, path: str, n: int):
    payload = f"GET {path} HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: keep-alive\r\n\r\n".encode()
    lats, done, t0 = [], 0, time.perf_counter()
    while done < n:
        batch = min(100, n - done)
        s = socket.create_connection(("127.0.0.1", port), timeout=3.0)
        s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        try:
            for _ in range(batch):
                ts = time.perf_counter()
                s.sendall(payload)
                buf = b""
                while b"\r\n\r\n" not in buf:
                    d = s.recv(4096)
                    if not d:
                        raise RuntimeError(f"unexpected EOF on {path} at req {done}")
                    buf += d
                head, _, rest = buf.partition(b"\r\n\r\n")
                cl = 0
                for ln in head.split(b"\r\n")[1:]:
                    if ln.lower().startswith(b"content-length:"):
                        cl = int(ln.split(b":", 1)[1].strip())
                while len(rest) < cl:
                    d = s.recv(4096)
                    if not d:
                        raise RuntimeError(f"truncated body on {path} at req {done}")
                    rest += d
                assert head.startswith(b"HTTP/1.1 200")
                lats.append((time.perf_counter() - ts) * 1000.0)
                done += 1
        finally:
            s.close()
    dt = time.perf_counter() - t0
    lats.sort()
    return {"req_per_s": round(n / dt, 1), "p50_ms": round(lats[len(lats) // 2], 3), "p99_ms": round(lats[int(len(lats) * 0.99)], 3)}


def vmrss_kb(pid: int) -> int:
    for ln in Path(f"/proc/{pid}/status").read_text().splitlines():
        if ln.startswith("VmRSS:"):
            return int(ln.split()[1])
    return 0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--silexc", required=True)
    ap.add_argument("--linux-syscall", required=True)
    ap.add_argument("--bench-n", type=int, default=2000)
    args = ap.parse_args()

    files = ["hr_sys.sx", "hr_http.sx", "hr_main.sx"]
    locs = {f: len((HERE / f).read_text().splitlines()) for f in files}
    assert all(v <= 450 for v in locs.values()), locs
    with tempfile.TemporaryDirectory() as td:
        combo = Path(td) / "combo.sx"
        combo.write_bytes(Path(args.linux_syscall).read_bytes() + b"\n" + b"\n".join((HERE / f).read_bytes() for f in files))
        out1, out2 = Path(td) / "h1.elf", Path(td) / "h2.elf"
        t0 = time.perf_counter()
        subprocess.check_call([args.silexc, "build", "--emit=elf", "-o", str(out1), str(combo)])
        compile_ms = round((time.perf_counter() - t0) * 1000.0, 1)
        subprocess.check_call([args.silexc, "build", "--emit=elf", "-o", str(out2), str(combo)])
        repro = out1.read_bytes() == out2.read_bytes()
        assert repro
        out1.chmod(0o755)
        ea = elf_audit(out1)
        print("BUILD_OK caphr", f"locs={locs} total_loc={sum(locs.values())} compile_ms={compile_ms} repro={repro} elf={ea}", flush=True)

        port, iport = free_port(), free_port()
        env = {"PATH": "/usr/bin:/bin", "PORT": str(port), "INTERNAL_PORT": str(iport)}
        ts = time.perf_counter()
        proc = subprocess.Popen([str(out1)], env=env)
        try:
            cold_ms = 0.0
            for _ in range(200):
                try:
                    if req(port, "GET", "/healthz")[0] == 200:
                        cold_ms = round((time.perf_counter() - ts) * 1000.0, 2)
                        break
                except OSError:
                    time.sleep(0.001)
            assert cold_ms > 0
            assert subprocess.call([str(out1), "healthcheck"], env=env) == 0
            c, h, b = req(port, "GET", "/healthz")
            assert c == 200 and b == b"ok\n" and b"X-Frame-Options: DENY" in h
            assert req(port, "GET", "/readyz")[0] == 200
            assert req(port, "GET", "/metrics")[0] == 404
            assert req(port, "POST", "/healthz")[0] == 405
            assert req(port, "GET", "/validate/hetznerrobotmachine")[0] == 405
            assert req(port, "GET", "/unknown")[0] == 404
            assert req(port, "GET", "/v1/../secret")[0] == 400
            assert raw_req(port, b"GET /healthz HTTP/1.1\r\nHost: x\r\nContent-Length: 0\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")[0] == 400
            assert raw_req(port, b"GET /healthz HTTP/1.1\r\nHost: x\r\nContent-Length: 0\r\nTransfer-Encoding: chunked\r\nConnection: close\r\n\r\n")[0] == 400
            assert req(port, "POST", "/validate/hetznerrobotmachine", {"Content-Length": "70000"})[0] == 413
            # 5 requests hit RL (2x401 + 1x415 + 2x503) -> 55 left before 429 at 61
            assert req(port, "POST", "/validate/hetznerrobotmachine")[0] == 401
            assert req(port, "GET", "/v1/servers")[0] == 401
            assert req(port, "POST", "/validate/hetznerrobotmachine", {"Authorization": "Bearer probe-0001", "Content-Type": "text/plain"})[0] == 415
            assert req(port, "POST", "/validate/hetznerrobotmachine", {"Authorization": "Bearer probe-0001", "Content-Type": "application/json"})[0] == 503
            assert req(port, "GET", "/v1/servers", {"Authorization": "Bearer probe-0001"})[0] == 503
            codes = [req(port, "GET", "/v1/servers", {"Authorization": "Bearer probe-0001"})[0] for _ in range(55)]
            assert all(x == 503 for x in codes), set(codes)
            c61, h61, _ = req(port, "GET", "/v1/servers", {"Authorization": "Bearer probe-0001"})
            assert c61 == 429 and b"Retry-After: 60" in h61
            cm, _, bm = req(iport, "GET", "/metrics")
            assert cm == 200 and b"caphr_edge_unauth_total 2" in bm and b"caphr_edge_rate_limited_total 1" in bm
            rss = vmrss_kb(proc.pid)
            hb = bench_ka(port, "/healthz", args.bench_n)
            rb = bench_ka(port, "/readyz", args.bench_n)
            proc.send_signal(signal.SIGTERM)
            rc = proc.wait(timeout=5)
            assert rc == 0, f"SIGTERM rc={rc}"
            print("E2E_OK caphr", json.dumps({
                "e2e_ok": True, "public_metrics_404": True, "bearer_401": True,
                "json_415": True, "dup_cl_smuggling_400": True, "fail_closed_503": True,
                "rl_429_at_61": True, "cold_start_ms": cold_ms, "vmrss_kb": rss,
                "healthz": hb, "readyz": rb, "sigterm_rc": rc,
            }), flush=True)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=2)


if __name__ == "__main__":
    main()
