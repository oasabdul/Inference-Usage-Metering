# Examples

| File | Purpose |
|---|---|
| `config.yaml` | Local SQLite configuration with all supported settings |
| `config.postgres-redis.yaml` | PostgreSQL + Redis rate limiting for the Compose demo |
| `sample_events.jsonl` | Valid event payloads, including failed/cancelled/partial and missing usage |
| `curl.sh` | Send one event with curl |
| `emit_usage.py` | Producer-side Python example; rejects invented token counts by using nulls |
| `docker-compose.yml` | Production-like PostgreSQL + Redis stack |

Sample token counts are **synthetic fixtures**, not measurements. Do not send
prompts, completions, messages, raw inputs/outputs, authorization headers, or
API keys to this service.

Run the offline demo first:

```bash
uv run usage-metering demo
```

For the production-like demo:

```bash
cd examples
POSTGRES_PASSWORD='choose-a-strong-password' docker compose up --build
```

Then create a key inside the container:

```bash
docker compose exec metering usage-metering create-key \
  --config /app/config.yaml --tenant tenant_acme --scope ingest
```

The Compose stack is an example, not a hardened production deployment. Review
TLS termination, secret delivery, database backups, resource limits, and
network policy before using it with real traffic.