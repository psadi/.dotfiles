These are flat mirrors of the static manifests in the Helm chart (`../chart/agent-cluster/templates/`).
The Helm release `agent-cluster` in namespace `agents` is the source of truth; ConfigMaps
(`worker-server`, `controller-server`, `sentinel-script`) are rendered by the chart from
`chart/agent-cluster/files/`. Secrets and the cluster-local RoomLink CA/TLS material are created
outside Git; see `../README.md`.
