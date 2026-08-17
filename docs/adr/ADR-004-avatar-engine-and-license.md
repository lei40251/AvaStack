# ADR-004: Avatar engine selection and licence boundary

Status: Accepted for M0/M1; production engine blocked

## Decision

M1 permits only the deterministic `test` engine. A real deployment selects one
of `wav2lip` or `ditto` at process startup. Wav2Lip is research-only unless a
separate commercial licence is approved. No model weights are stored here.

## Blocked production inputs

- Target engine version and checksum.
- Role asset manifest and supported action whitelist.
- Commercial rights and delivery-region review.
- Target GPU capacity evidence.

