# Findings for ds-agent and fafnir-wallet

Found while deploying EUNOMIA on Kubernetes (`deploy/`). Each one shaped the
charts, and each is written as an issue ready to file in its repository: what
happens (file and line), how to reproduce it, a proposal, and the workaround
`deploy/` uses meanwhile. None has been filed yet.

| # | Repository | Title | Type | How sure |
|---|---|---|---|---|
| 01 | ds-agent | A process that only serves the data plane cannot start without the wallet | enhancement | reproduced |
| 02 | ds-agent | The Redis connection is never reopened | bug | reproduced on Kubernetes |
| 03 | ds-agent | Every process start runs FLUSHALL on Redis | bug | code; the load-test effect not isolated |
| 04 | ds-agent | About 20 Postgres connections per process | enhancement | measured |
| 05 | ds-agent | The admin console login is checked in the browser only | security | code (check their security policy first) |
| 06 | ds-agent | Console notifications are kept in process memory | enhancement | code |
| 07 | fafnir-wallet | Private keys are files inside the container | bug | reproduced on Kubernetes |
| 08 | fafnir-wallet | is_docker rewrites "localhost" inside other host names | bug | reproduced |

"Reproduced on Kubernetes" ones say so in the text, and that the compose
equivalent was not tried. 05 is a security finding: it may be better sent
privately than as a public issue.

Where to file: https://github.com/EunomiaUPM/ds-agent/issues and
https://github.com/EunomiaUPM/fafnir-wallet/issues
