These are flat mirrors of the static manifests in the Helm chart (`../chart/hermes/templates/`).
The Helm release `hermes` in namespace `hermes` is the source of truth; ConfigMaps
(`worker-server`, `controller-server`) are rendered by the chart from
`chart/hermes/files/`. Secrets and the cluster-local RoomLink CA/TLS material are created
outside Git; see `../README.md`.
