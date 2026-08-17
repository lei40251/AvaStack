# Resource Scheduler

Owns capacity registration, static/dynamic resource selection, leases, draining,
and unique-owner renewal. It never transports model or media payloads.

M1 uses `StaticScheduler`, which returns profile endpoints while preserving the
same SESSION/STREAM/TASK lease and idempotency semantics as production.

