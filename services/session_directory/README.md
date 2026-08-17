# Session Directory

Stores only public Session state, stable bindings, generation, tombstones, and
CAS versions. It must not contain PCM, video, full dialogue, prompts, replies,
or raw credentials.

M1 includes an in-memory contract implementation and a Redis implementation.
Production durability is intentionally not claimed.

