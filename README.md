# FaultLine

A simulated mobile-money payments platform that **proves its own reliability**.
Fake money only.

**Core promise:** under load, failures and bad deploys, no accepted payment is
lost, none is processed twice, and the ledger always balances.

```bash
make tools    # pinned, checksum-verified CLI tools
make up       # Postgres, NATS and all services in Docker Compose
make demo     # real payments through a misbehaving provider + reconciler verdict
make test     # unit, race and end-to-end chaos tests
```

See [PLAN.md](PLAN.md) for the roadmap and [docs/learning/](docs/learning/) for
the notes behind each phase. Full documentation arrives in Phase 10.
