# Session Egress Proxy

`main.go` is a tiny HTTP/HTTPS proxy used by Mini Cochise per-session runtime.

Each live session gets:

- an internal Docker network (`mc-sess-<id>`) with no external route;
- a proxy container attached to that internal network (alias `egress-proxy`) and
  to the attacker network (so it can reach the authorised target);
- an attacker container attached only to the internal network, with
  `HTTP_PROXY/HTTPS_PROXY=http://egress-proxy:3128`.

The proxy reads `ALLOW_JSON={"entries":["host:port","host"]}` built from the
session's target/scope. Any other CONNECT or HTTP request receives `403`.

Build:

```powershell
docker build -t mini-cochise-egress-proxy:local lab/egress_proxy
```

The start scripts build this image on first run if it is missing.
