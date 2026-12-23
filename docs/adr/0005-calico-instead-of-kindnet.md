# 0005. Calico as the CNI on kind (instead of kindnet)

- **Status:** accepted
- **Date:** 2026-12-23

## Context
FaultLine relies on NetworkPolicies (default deny, then explicit allows). On the
default kind CNI (kindnet), a test pod in a namespace with "deny all egress"
could not resolve DNS but **could still open TCP connections to other pods by
IP**. A policy that is only partly enforced gives false confidence.

## Decision
Create the kind cluster with `disableDefaultCNI: true` and install Calico
(pinned version), then prove enforcement with `make netpol-test`.

## Alternatives considered
- **Keep kindnet**: lightest, but its enforcement didn't match the policies.
- **Cilium**: excellent (eBPF, L7 policies, Hubble), but ~2x Calico's memory.

## Consequences
- +~250 MB RAM.
- Policies are verified by a test, not assumed.
- On EKS, the VPC CNI's network policy support (or Calico) must be enabled:
  the same netpol test should run there.
