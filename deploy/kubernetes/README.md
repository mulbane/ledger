# Kubernetes example

Example manifests with placeholders (`<...>`): a namespace, a Secret, a PersistentVolumeClaim for
the SQLite file, a single-replica Deployment and a Service. Fill in the placeholders (the image is
`ghcr.io/mulbane/ledger:<version>`), then `kubectl apply -f deploy/kubernetes/`.

- SQLite needs exactly one replica and a ReadWriteOnce volume. For more than one replica, use
  Postgres or MariaDB (`LEDGER_DATABASE_URL` in the Secret) and drop the PVC.
- Put the board behind your own Ingress and TLS, and set `LEDGER_BOARD_URL` to its https URL.
  MCP is served by the same pod at that URL + `/mcp`; see [connecting](../../docs/connecting.md).
- The first-run setup code is in the pod's log: `kubectl -n <namespace> logs deploy/ledger`.
