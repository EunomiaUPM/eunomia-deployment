# [fafnir-wallet] is_docker rewrites "localhost" anywhere in a URL, also inside other host names

**Repository:** EunomiaUPM/fafnir-wallet · **Type:** bug · **Seen at:** `fc29987a`

## What happens

With `is_docker: true`, every OID4VCI / OID4VP URL the wallet calls goes through:

- `src/utils/mod.rs:22-27`: `host.replace("localhost", "host.docker.internal").replace("127.0.0.1", "host.docker.internal")`

It is a plain substring replacement, so names that merely contain those strings break:

```
http://authority.eunomia.localhost/...  ->  http://authority.eunomia.host.docker.internal/...
```

(`*.localhost` names are a common way to give local participants their own host names.)

## Proposal

Parse the URL and replace the host only when it is exactly `localhost` or `127.0.0.1`.
