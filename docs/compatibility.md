# Compatibility and version matrix

Every version below was read from its upstream release, registry, or chart
metadata on 2026-12-13, not taken from memory or blog posts. Where a finding
changed the design, the evidence is recorded with it. These are the first things
to re-verify on an upgrade.

---

## Pinned versions

### Cluster components

| Component | Version | Source | Install method |
|-----------|---------|--------|----------------|
| Kubernetes (EKS) | 1.36 | Provided by the EKS platform (`terraform/modules/eks/main.tf`) | — |
| Karpenter | 1.15.3 | Provided by the EKS platform | Helm, **from the platform repo** |
| NVIDIA GPU Operator | `v26.7.3` | `https://helm.ngc.nvidia.com/nvidia`, chart `gpu-operator` | Helm |
| Dynamo platform (operator + CRDs) | `1.7.1` | `https://helm.ngc.nvidia.com/nvidia/ai-dynamo`, chart `dynamo-platform` | Helm |
| Grove | `v0.2.0-beta1` | `oci://ghcr.io/ai-dynamo/grove/grove-charts` | Helm, separate release *(finding 2)* |
| KAI Scheduler | `v0.17.0` | `oci://ghcr.io/kai-scheduler/kai-scheduler/kai-scheduler` | Helm, separate release *(finding 3)* |
| AWS EFS CSI driver | chart `5.0.0` (driver `v4.0.0`) | `https://kubernetes-sigs.github.io/aws-efs-csi-driver/` | Helm, **from the platform repo**, node plugin only *(finding 19)* |
| Crossplane `provider-aws-s3` / `provider-aws-efs` | `v2.9.0` | `xpkg.upbound.io/upbound/` | **From the platform repo**; this repo writes their managed resources *(finding 12)* |

### Runtime images and what they contain

From the Dynamo v1.7.1 release notes, "Key Dependencies":

| Image | Tag | Size (amd64, compressed) | Contains |
|-------|-----|--------------------------|----------|
| `nvcr.io/nvidia/ai-dynamo/sglang-runtime` | `1.7.1@sha256:4db659ba…` | 15.9 GB | SGLang `v0.5.23`, NIXL `v1.5.2`, UCX `v1.22.0`, CUDA 13.0, `mooncake-transfer-engine-cuda13>=0.3.14,<0.4` |
| `nvcr.io/nvidia/ai-dynamo/dynamo-frontend` | `1.7.1@sha256:2c2aa159…` | 4.4 GB | OpenAI-compatible frontend and KV router, without an inference engine |
| `nvcr.io/nvidia/ai-dynamo/dynamo-planner` | `1.7.1` | — | Dynamo Planner (since 1.1.0 the runtime images no longer ship Planner dependencies). Phase 5. |
| `nvcr.io/nvidia/ai-dynamo/kubernetes-operator` | `1.7.1` | — | Set by the chart |

Digests are of the multi-arch index, read from nvcr.io on 2026-12-13. The full
digests are in `gitops/serving/qwen3-disagg.yaml`.

### Models

| Role | Model | License | Gated |
|------|-------|---------|-------|
| Served | `Qwen/Qwen3-0.6B` | Apache 2.0 | No: no HF token needed. Pinned to HF commit `c1899de289a04d12100db370d81485cdf75e47ca` (last modified 2025-07-26); one 1.5 GB safetensors file *(findings 12, 20)* |

The copy Job's image is `amazon/aws-cli:2.43.7@sha256:7c55c4b0…` (multi-arch
index, read from Docker Hub on 2026-12-13).

### Hardware

| Pool | Instance | GPU | Count |
|------|----------|-----|-------|
| `llm-gpu-prefill` | g6.xlarge (4 vCPU, 16 GiB) | 1 × L4 24 GB | 2 (cap 4, for rollouts) *(finding 17)* |
| `llm-gpu-decode` | g6.xlarge | 1 × L4 24 GB | 2 (cap 4, for rollouts) *(finding 17)* |
| `llm-cpu` | r6a/r7a/r6i.large (2 vCPU, 16 GiB) | — | 1 (cap 2) *(finding 15)* |

---

## Findings that shaped the design

### 1. Dynamo 1.7 needs neither etcd nor NATS

The `dynamo-platform` chart defaults `global.etcd.install` and
`global.nats.install` to `false`, and `dynamo-operator.discoveryBackend` to
`kubernetes`. The values file says: *"NATS is optional because the default
request and event planes use TCP and ZMQ, respectively."* Older Dynamo guides
that start by installing etcd and NATS are out of date. Leaving both out removes
two stateful components.

### 2. Grove is pinned to the version Dynamo declares, not the latest

Grove's latest release is `v0.2.2-beta1`, but `dynamo-platform` 1.7.1 carries
the annotation `dynamo.nvidia.com/grove-version: v0.2.0-beta1`, and the v1.7.0
release notes say *"Grove v0.2.0-beta1 is required"*. The operator runs a
`grovePreflight` Job that validates an externally installed Grove before
install. We pin the declared version.

Grove is installed as its own release rather than through
`global.grove.install`, because the chart itself says: *"For production
environments, it is recommended to install Grove separately."* That also gives
it an independent upgrade lifecycle.

### 3. KAI Scheduler is pinned to Dynamo's bundled version, not the latest

KAI's latest is `v0.19.2`. The `dynamo-platform` 1.7.1 `Chart.yaml` bundles
`kai-scheduler` `v0.17.0`, so that is the combination NVIDIA tested. Installed
separately for the same reason as Grove, with `global.kai-scheduler.enabled:
true` so the operator injects `schedulerName` and queue labels.

### 4. Tensor parallelism across nodes is a first-class Dynamo shape

Each g6.xlarge has one GPU, so TP=2 has to span two nodes. Upstream ships this
exact topology as `examples/backends/sglang/deploy/disagg-multinode.yaml` at
`v1.7.1`. A component with `multinode.nodeCount: N` becomes a Grove
`PodCliqueSet`. Grove expresses "all N pods or none" as a `PodGang`, and KAI
Scheduler is the scheduler that honours it. Without gang scheduling, one pod of a
TP pair can land while its partner stays pending, holding a GPU while serving
nothing.

The v1.7.0 notes give LWS as the alternative path, which needs Volcano or Kueue
for gang scheduling. Grove + KAI is the path Dynamo bundles, so we use it.

### 5. HiCache is supported on prefill workers in disaggregated mode

Read from `sglang/srt/arg_groups/hicache_hook.py` at `v0.5.23`. The only
disaggregation restriction is that `--hicache-host-memory-mode buffer_only` is
refused on **decode** instances; the error text says *"Prefill instances share
the standard scheduler path and are supported."* Decode has its own offload
option (`--disaggregation-decode-enable-offload-kvcache`), which we don't use.

### 6. Mooncake as HiCache storage, plus tier-aware routing

Dynamo documents this combination
(`docs/.../backends/sglang/hicache.md` at v1.7.1). Beyond SGLang's
`--hicache-storage-backend mooncake`, the Dynamo router can track which tier
each KV block lives on and credit Mooncake hits when scoring workers
(`--shared-cache-type hicache`). Requirements, each checked:

| Requirement | Status |
|-------------|--------|
| SGLang ≥ 0.5.11 (host-tier KV events) | `v0.5.23` in the image |
| Mooncake master with KV event publisher (kvcache-ai/Mooncake#2214) | Merged 2026-07-08; in 0.3.13+, and 0.3.14 completes it (#3818) |
| Mooncake client in the worker image | `mooncake-transfer-engine-cuda13>=0.3.14` |

The Mooncake master will run **from the same `sglang-runtime` image** as the
workers, so client and master versions always match. That the image's Mooncake
wheel provides the `mooncake_master` binary is checked on-cluster in phase 4.

### 7. NIXL is the KV transfer backend, over TCP

`--disaggregation-transfer-backend` accepts `mooncake`, `nixl`, `ascend`, and
`fake` in SGLang 0.5.23. We choose `nixl`, which matches the upstream examples.
That leaves Mooncake with a single job (HiCache storage). g6.xlarge has no EFA,
so NIXL's UCX backend runs over TCP. See [demo-tradeoffs.md](demo-tradeoffs.md).

### 8. The AppProject's cluster-scoped kinds come from rendered charts

Every chart was rendered with `helm template --include-crds` at its pinned
version, and each CRD's `scope` was read. The cluster-scoped kinds outside the
usual RBAC, CRD and webhook set:

| Kind | From |
|------|------|
| `nvidia.com/ClusterPolicy` | GPU Operator |
| `scheduling.run.ai/Queue` | KAI (`default-queue`, `default-parent-queue`) and Dynamo (`dynamo`, `dynamo-default`) |
| `kai.scheduler/SchedulingShard` | KAI |
| `scheduling.k8s.io/PriorityClass` | KAI (`build`, `build-preemptible`, `inference`, `train`) |
| `Namespace` | KAI creates `kai-resource-reservation` |
| `karpenter.sh/NodePool`, `karpenter.k8s.aws/EC2NodeClass` | This repo's GPU pools |

Re-render on any chart bump. A new cluster-scoped kind fails the sync with
*"resource … is not permitted in project llm"*.

### 9. g6.xlarge is offered in both of the platform's AZs; quota started at 0

Checked 2026-12-13 with `describe-instance-type-offerings`: g6.xlarge is offered
in `ap-south-1a` and `ap-south-1b`. Those are exactly the AZs of the platform's
two private subnets (`terraform/variables.tf` `azs`), so Karpenter can place GPU
nodes in either one. No subnet changes needed.

The account's "Running On-Demand G and VT instances" quota (`L-DB2E81BA`) was
**0 vCPU**, the default for a new account. An increase to 32 was requested the
same day. Until it is approved, every GPU NodeClaim fails with
`VcpuLimitExceeded`, which in Karpenter's logs looks like a capacity problem, not
a quota problem.

32 is what the design needs, not slack. Serving uses 16 vCPU (4 × g6.xlarge).
A rollout without downtime briefly runs a second TP pair per pool, another 16
(finding 17). Each NodePool's limit (4 GPUs, 16 vCPU) adds up to exactly 32.
At 16, serving works but rollouts fall back to a recreate.

### 10. GPU Operator: only what the AMI lacks

The EKS AL2023 NVIDIA AMI ships the driver and the container toolkit, so the
operator runs with `driver.enabled: false` and `toolkit.enabled: false`. It
manages only the device plugin, GPU feature discovery, NFD, and the DCGM
exporter. `cdi.enabled` (on by default in v26.7.3) is turned **off**: the
operator's CDI specs are written by its own toolkit DaemonSet, which is
disabled, so leaving CDI on would make device injection depend on the AMI. MIG
manager is off because L4 has no MIG. Rendered with these values and checked:
the operator and NFD master/gc land on `app: core` nodes, and every operand
DaemonSet tolerates `nvidia.com/gpu` with `Exists`.

### 11. One taint per GPU pool separates prefill from decode

Each pool carries `nvidia.com/gpu=<role>:NoSchedule`. The key keeps every
non-GPU pod off; the value keeps a decode worker off the prefill pool, because
a worker tolerates `nvidia.com/gpu=prefill` (or `=decode`) exactly. The GPU
Operator's DaemonSets and NFD worker tolerate the key with `operator: Exists`
by chart default, so they need no extra configuration on either pool. The
platform's fluent-bit and OTel agent tolerate everything (`operator: Exists`),
so GPU nodes still ship logs and spans.

The rendered EC2NodeClass and both NodePools validate against the
`openAPIV3Schema` of Karpenter 1.15.3's own CRDs, the version the platform runs.

### 12. The model goes Hugging Face → S3 → EFS, and pods only read EFS

Dynamo's recommended EKS setup for model weights is a shared EFS volume
(`docs/.../installation/model-storage/efs.mdx` at v1.7.1). An earlier design
had every worker download from Hugging Face into an emptyDir, which made each
cold start depend on Hugging Face, sent every byte through the NAT gateway, and
left the revision unpinned. The path now is:

```
laptop: scripts/upload-model.sh ──▶ S3 (pinned copy) ──▶ copy Job ──▶ EFS ──▶ pods (read-only)
```

- **S3 is the durable, pinned copy.** The script downloads the exact commit and
  uploads it under `qwen3-0.6b/<sha>/`, writing `_COMPLETE` last. It runs with
  the operator's own AWS credentials, so nothing in the cluster can write to
  the bucket.
- **EFS is what pods mount.** One ReadWriteMany volume, so the copy happens
  once and not per pod. The copy Job holds the only AWS identity in
  `llm-serving`: S3 read-only, trusted by its ServiceAccount alone (platform
  `terraform/llm-workload-irsa.tf`). The inference pods hold none.
- **The S3 → EFS hop is free.** The platform's S3 gateway endpoint keeps it off
  the NAT gateway.
- **Pinning is real now.** The weights, tokenizer and chat template are all
  files under a path that includes the commit sha, and the frontend reads the
  same files the workers load. `HF_HUB_OFFLINE=1` makes any remaining attempt to
  reach Hugging Face fail loudly (V8).

Ownership follows the platform's split. This repo creates its own bucket and
EFS file system with Crossplane (`gitops/model-store/model-store-aws.yaml`).
The platform provides what a consumer should not own: the Crossplane providers
and their IAM, the NFS security group (no Crossplane role may open a port), the
read-only IAM role, the S3 endpoint and the EFS CSI driver.
Models are defined once, in `config/model.yaml`. The three ApplicationSets read
it through a git files generator in a matrix with the cluster generator, and
`upload-model.sh` reads the same file. `scripts/verify.py` rejects:
- a `serving` value that isn't staged;
- a malformed entry or a layout the script can't parse;
- a revision hardcoded anywhere else;
- a template reference the file doesn't define;
- an ApplicationSet that uses the file without loading it.

Staging and serving are separate keys in that file. `models` lists every model
staged on EFS, with one copy Job each. `serving` names the one the graph
loads. A model change is two pull requests: stage, then serve. The second
switches traffic with a rollout that has no downtime (finding 17). Rollback
means pointing `serving` back at a model that is still staged.

What triggers a copy is Git, not S3. Each copy Job's name is derived from its
entry's key and revision, so adding an entry renders a new Job, which ArgoCD
creates. The Job waits for the upload's `_COMPLETE` marker, so merging before
uploading is fine. Event-driven
copying (S3 → EventBridge → SQS → a KEDA ScaledJob, the mlops-platform
ingestion pattern) was rejected: the serving graph has to switch to the new
path through Git anyway, and a copy started by an upload alone would fill EFS
with a model nothing serves.

### 13. Two operator webhook certificates need ArgoCD exceptions

Neither Grove nor the Dynamo operator uses cert-manager here; both generate a
self-signed webhook certificate at runtime and write the CA into their webhook
configurations' `caBundle`. Both charts render `caBundle: ""`, so both
Applications carry `ignoreDifferences` on
`.webhooks[]?.clientConfig.caBundle` with `RespectIgnoreDifferences=true`.
Without it, selfHeal wipes the CA and every admission request fails TLS.

Grove additionally renders an empty webhook Secret by default, which would
overwrite the generated certificate on every sync. Its values file says to set
`webhookServerSecret.enabled: false` "when deploying via ... GitOps tools
(ArgoCD, FluxCD)", which we do.

### 14. Helm hook Jobs need the core-node placement too

`dynamo-platform` runs two pre-install Jobs (Grove compatibility, upgrade
path). They inherit `controllerManager.tolerations` but take their own
`affinity`, and every node in this cluster is tainted. Without the placement
the hooks sit Pending and the whole sync stalls before the operator exists.
KAI's four hook Jobs take `global.nodeSelector` and `global.tolerations`, which
also flow into the `kai.scheduler/v1 Config` its post-install Job applies, so
the scheduler and binder pods its operator creates at runtime land on core
nodes as well. All of this was checked by rendering the charts.

### 15. The frontend runs on its own CPU pool

The upstream example runs the frontend from `sglang-runtime` (15.9 GB
compressed). Dynamo also publishes `dynamo-frontend` (4.4 GB), the frontend and
router without an engine. Even that is too large to sit beside everything else
on the platform's workload nodes, whose root volume is the AL2023 default of
20 GiB. So this repo adds an `llm-cpu` NodePool (memory-optimised r-family,
2 vCPU / 16 GiB, 40 GiB root, tainted `llm-inference/role=cpu`). It holds
inference workloads only: the frontend now, and Mooncake in phase 4, whose
store keeps HiCache's third KV tier in RAM. That is what the memory is for.
The Planner is a controller and goes on core (finding 18). The pool uses
standard-instance quota, not the G-instance quota.

### 16. KAI and Karpenter

KAI's `global.clusterAutoscaling` enables `node-scale-adjuster`, which exists
only for **fractional** GPU requests: those are carried in annotations, so an
autoscaler cannot see them. Whole-GPU requests are ordinary pod resources, and
KAI documents native support for Kubernetes node autoscalers, with a Karpenter
page (`docs/gpu-sharing/autoscaling/karpenter.md` at v0.17.0). The flag stays
`false`. V3 remains open until a PodGang triggers a real scale-up.

### 17. What the operator wires up, and what it doesn't

- **Multinode SGLang arguments.** For a component with `multinode.nodeCount`,
  the operator injects `--dist-init-addr`, `--nnodes` and `--node-rank`, and its
  docs say not to set them by hand (`installation/multinode-orchestration.md`).
- **No surge setting.** The v1beta1 DGD has `restart.strategy`
  (Sequential/Parallel) but no `maxSurge`/`maxUnavailable`. Since 1.7.1 the
  operator keeps old prefill workers until the new generation is serving. That
  only helps if the new generation has somewhere to start, so each GPU pool's
  NodePool limit is 4 GPUs, twice what serving uses. A changed worker spec (a
  new model, a new flag) then rolls out with no downtime, and the rollout
  briefly runs 8 GPUs (32 vCPU, the quota requested in finding 9). Whether the
  decode group rolls the same way is V11.
- **Tool calls.** Qwen3 emits `<tool_call>` JSON, which Dynamo parses with
  `--dyn-tool-call-parser hermes` (`use-cases/tool-calling-and-reasoning`).
  The reasoning parser is per model, in `config/model.yaml` (finding 20).

### 18. Operators on core, the inference graph on this repo's pools

The placement rule, shared with mlops-platform since 2026-12-13:

- **System** (operators, controllers, platform services) runs on the
  platform's **core** node group.
- **Workloads** (the jobs and pods doing the actual ML work: training runs,
  batch jobs, inference) run on **workload pools**. Here that means this repo's
  GPU and CPU NodePools; in mlops-platform, the platform's Karpenter `workload`
  pool.

The Dynamo frontend and Mooncake are inference workloads, so they stay off
core. The Dynamo Planner (phase 5) is an autoscaling controller, so it goes on
core even though it is a component of the graph. That matches where
eks-gitops-platform already puts its own operators (Karpenter, KEDA,
Crossplane, External Secrets, Kyverno, the ARC controller).

| Where | What |
|-------|------|
| Core (`app=core`) | GPU Operator controller, NFD master and gc, Grove, KAI (operator, scheduler, binder, admission, ...), Dynamo operator and its preflight Jobs |
| `llm-gpu-prefill` / `llm-gpu-decode` | SGLang prefill and decode workers |
| `llm-cpu` | Dynamo frontend and router |
| Every GPU node | GPU Operator DaemonSets (device plugin, GFD, DCGM exporter, validator) and NFD worker |

The core group is a fixed managed node group (2 × m6a.large, cluster-autoscaler
max 4). This repo and mlops-platform together add roughly two dozen controller
pods to it, so it may scale from 2 to 3 nodes. Check headroom with
`kubectl describe nodes -l app=core | grep -A8 "Allocated resources"` after
both are synced.

---

### 19. The EFS file system ID does not exist until Crossplane creates it

A static PersistentVolume needs the file system ID (`fs-…`) as its
`volumeHandle`, and AWS assigns that ID at creation. It can't be committed
ahead of time. The ways around it were:

| Option | Why not |
|--------|---------|
| Dynamic provisioning (StorageClass with `fileSystemId`) | The StorageClass needs the same ID |
| A Crossplane Composition writing the PV through provider-kubernetes | A composition function and a second provider, for one value |
| The file system in platform Terraform, ID in a cluster-Secret annotation | Moves a consumer-owned resource into the platform |

So `scripts/upload-model.sh`, which has to run anyway, reads
`.status.atProvider.id` from the `FileSystem` resource and writes it to the
cluster Secret as `llm-efs-file-system-id`. Then it labels the Secret
`llm-model=available`, like mlops-platform's `mlops-model=available`. That label
generates the model-cache Application (`gitops/model-store/model-cache.yaml`):
the PersistentVolume, its claim and the copy Job. The serving ApplicationSet
requires the label as well, so serving can't start before the volume exists.

Because the volume is static, the EFS CSI driver needs no controller. The
controller only creates access points for dynamic claims. Mounting needs no AWS
API call, so the driver runs as its node plugin alone and has no IAM role.

If the file system is ever recreated (llm Application deleted and re-applied),
the ID changes. Remove the `llm-model` label, delete the old PV, and run the
script again.

### 20. Qwen3-0.6B: small enough to make the model irrelevant

The point is the serving architecture, so the model was cut from
Qwen3-4B-Instruct-2507 (8 GB) to Qwen3-0.6B (1.5 GB). From its `config.json`:
16 attention heads and 8 KV heads, so TP=2 still divides evenly. The context
window is 40,960 tokens, capped at 32,768 here.

There is no "Instruct-2507" release at this size: Qwen3-0.6B is the hybrid
model that emits `<think>…</think>` before answering. Per Dynamo v1.7.1's
`reasoning-parsing.mdx`, the workers run `--dyn-reasoning-parser qwen3`, which
moves thinking into `reasoning_content`, and
`--dyn-default-thinking-mode disabled`, so a request gets a direct answer
unless it sends `chat_template_kwargs: {"enable_thinking": true}`. Tool calls
still use the `hermes` parser. Expect a 0.6B model to call tools unreliably:
the demo shows the parsing path, not the quality.

Speculative decoding is dropped: Qwen3-0.6B was to be its draft model.

---

## Still to verify on a live cluster

These can't be settled by reading source. Each becomes a finding above once
checked.

| # | Question | Phase | If it fails |
|---|----------|-------|-------------|
| V1 | ~~Is g6.xlarge offered in ap-south-1, and is G-instance quota ≥ 32 vCPU?~~ Offered; quota requested, see finding 9 | 0 | — |
| V2 | Does Karpenter's `al2023@latest` alias pick the NVIDIA AMI variant for g6, with a driver ≥ R580 (needed for the CUDA 13.0 runtime image)? Read from the node's `nvidia.com/cuda.runtime-version.major` label (≥ 13) once the first GPU node is up. | 2 | Pin an AMI alias with a newer driver |
| V2b | With the GPU Operator's toolkit and CDI off, does the device plugin inject the GPU through the AMI's own nvidia runtime? Shows as the first SGLang worker starting with its GPU visible. | 2 | Turn `cdi.enabled` back on |
| V3 | Does Karpenter provision nodes for pods that KAI, not kube-scheduler, holds? KAI documents that it does for whole-GPU requests (finding 16); confirm when the first PodGang goes Pending. | 2 | Pre-provision the 4 GPU nodes (static NodePool), or drop gang scheduling and rely on exact capacity |
| V4 | Does NIXL move KV cache between nodes with `UCX_TLS=tcp,cuda_copy`? Check the decode worker log for completed transfers, not just a started request. | 2 | Unset `UCX_TLS` (UCX picks TCP itself, since there is no RDMA device), or fall back to `--disaggregation-transfer-backend mooncake` over TCP |
| V6 | Do the operator's default startup probes allow for a cold start (16 GB image pull + loading 1.5 GB from EFS)? | 2 | Set an explicit `startupProbe` with a larger `failureThreshold` on the workers |
| V8 | Do the workers and the frontend start with `HF_HUB_OFFLINE=1`, i.e. does nothing still look up the served model name on Hugging Face? | 2 | Drop `HF_HUB_OFFLINE`, and find the lookup in the frontend log |
| V9 | Do the MountTargets go Ready under the platform's `ec2:Vpc`-conditioned ENI permissions for `provider-aws-efs`? | 2 | Check the MountTarget's conditions for AccessDenied; drop the condition in the platform's `crossplane.tf` |
| V10 | Does the EFS CSI node plugin mount by file system ID through VPC DNS (TLS on by default) from every pool? The copy Job's mount (workload pool) and the workers' mounts (GPU pools) show it. | 2 | `kubectl logs -n kube-system -l app=efs-csi-node -c efs-plugin` on the node; check that the mount target in the pod's AZ is `available` |
| V11 | When `serving` changes, does the operator roll **both** multinode groups by starting the new TP pair beside the old one, and does Karpenter add the 2 extra nodes per pool for it? Seen with `kubectl get pods,nodeclaims -w` during the first model switch. | 2 | `kubectl delete dynamographdeployment qwen3`: a recreate with a few minutes of downtime (deployment.md) |
| V7 | Does cross-node TP2 come up: NCCL over sockets between the two pods of each gang? | 2 | Check `NCCL_DEBUG=INFO`; the pods need to reach each other on the NCCL ports the operator configures |
| V5 | Does the runtime image's Mooncake wheel ship `mooncake_master`? | 4 | Build a small master image pinned to the same Mooncake version |
