# CAPHR Pure-Silex Edge Server (`sx/edge_server/`)

Standalone zero-Rust, zero-libc static ELF64 edge scaffold mirroring `SylphxAI/cluster-api-provider-hetzner-robot` (`main.go` probe port `:8081`, metrics port loopback-only).

## Surface
- `PORT` (default `8081`), `INTERNAL_PORT` (default `0`, loopback-only `/metrics`; `404` on public listener).
- `GET`/`HEAD` `/healthz` & `/readyz` (`ok\n`, matching `healthz.Ping`; `503` while draining on `/readyz`).
- Protected routes (`POST /validate/*`, `POST /mutate/*` requiring `application/json` `415`; `GET`/`HEAD` `/v1/servers`, `/v1/clusters/*`): `60/min/IP` rate limit (`429` + `Retry-After: 60`), pre-decode `Authorization: Bearer` -> `401`, fail-closed `503` pending `craton` backend integration.
- Strict framing & traversal rejection: `Transfer-Encoding` (`400`), duplicate/invalid `Content-Length` (`400`), `>64 KiB` body cap (`413`), `..` / `%2e%2e` / `%5c` / `%00` (`400`), `X-Frame-Options: DENY`.

## Build & Verify
Links external `SylphxAI/silex/stdlib/sys/linux_syscall.sx` at build time (zero committed binaries or copied stdlib):

    python3 verify_caphr_edge.py --silexc /path/to/stage2.elf --linux-syscall /path/to/linux_syscall.sx
