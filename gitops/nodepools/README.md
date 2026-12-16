# nodepools/

The Karpenter NodePools this repository's pods run on, and one shared
EC2NodeClass. Owned here rather than by the platform, so a cluster without
this repo can never launch a GPU instance.

| NodePool | Instance | Taint | Runs | Limit |
|----------|----------|-------|------|-------|
| `llm-gpu-prefill` | g6.2xlarge (1 × L4, 8 vCPU, 32 GiB); g5.2xlarge (A10G) when g6 is out of capacity | `nvidia.com/gpu=prefill` | Prefill workers | 4 GPUs |
| `llm-gpu-decode` | g6.xlarge (1 × L4, 4 vCPU, 16 GiB); g5.xlarge (A10G) when g6 is out of capacity | `nvidia.com/gpu=decode` | Decode workers | 4 GPUs |
| `llm-cpu` | r6a / r7a / r6i `.large` (2 vCPU, 16 GiB) | `llm-inference/role=cpu` | Dynamo frontend, Mooncake | 4 vCPU |

All On-Demand. Each node carries the label `llm-inference/role`, set to
`prefill`, `decode` or `cpu`.

- **Why prefill is larger.** HiCache keeps a tier in host RAM, and SGLang
  keeps a fixed 10 GiB of that RAM free. That doesn't fit in 16 GiB
  ([compatibility.md, HiCache](../../docs/compatibility.md#hicache)).
- **Why one taint per GPU pool.** The taint's key keeps non-GPU pods off. Its
  value keeps decode workers off prefill nodes, and the reverse.
- **Scale to zero.** Nodes exist only while pods request them. GPU nodes are
  removed 10 minutes after they empty.
- **No drift replacement on GPU pools.** A new AMI marks every node as
  drifted, but Karpenter doesn't replace a serving GPU node for that. The next
  node it creates gets the new AMI.
- **Disk.** The local NVMe on GPU nodes is set up as RAID0 for container
  images; the model weights stream from S3, not this disk. CPU nodes get a
  40 GiB root volume for the 4.4 GB frontend image.
- **AMI.** The EC2NodeClass uses `al2023@latest`. On g6 and g5 instances that is the
  NVIDIA AMI, which provides the driver and the container toolkit.
- **Limits.** Each GPU pool allows twice what serving uses, so Karpenter can
  launch replacement nodes before draining the old ones. The account's GPU
  vCPU quota also has to allow that
  ([compatibility.md, Node pools](../../docs/compatibility.md#node-pools)).

Creating these pools launches nothing. Karpenter only provisions a node when
a pod needs one.
