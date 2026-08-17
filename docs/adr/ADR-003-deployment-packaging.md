# ADR-003: Deployment packaging

Status: Accepted

## Decision

Use WSL processes plus Docker Compose infrastructure for no-GPU development and
Helm as the single Kubernetes template source for production. Do not maintain a
parallel Kustomize tree.

