# gpu-operator/

NVIDIA GPU Operator `v26.7.3`, installed only for what the EKS NVIDIA AMI
doesn't already provide.

| Component | State | Why |
|-----------|-------|-----|
| Driver | off | The AMI ships it |
| Container toolkit | off | The AMI ships it, with containerd already configured |
| CDI | off | Its specs come from the toolkit DaemonSet, which is off. The device plugin uses the AMI's nvidia runtime instead. |
| MIG manager | off | The L4 has no MIG |
| Device plugin | on | Advertises `nvidia.com/gpu` to the scheduler |
| GPU feature discovery + NFD | on | Node labels for the GPU, driver and CUDA version |
| DCGM exporter | on | `DCGM_FI_*` metrics, through a ServiceMonitor the platform's Prometheus picks up |

- **Placement.** The operator and NFD's controllers run on the platform's core
  nodes. The DaemonSets run only on GPU nodes, so nothing GPU-side runs until
  serving launches a GPU node.
- **Background.** [compatibility.md, GPU Operator](../../docs/compatibility.md#gpu-operator)
  explains the choices. V2 and V2b in the same doc are the checks still to run
  on a live cluster.
