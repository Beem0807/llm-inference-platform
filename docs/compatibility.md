# Compatibility

The pinned versions, and the upstream facts each layer's configuration depends
on, organized by layer. Each section names the source it was read from.
Versions were read from upstream releases, registries and chart metadata on
2026-12-13; re-check them on an upgrade.

---

## Versions

### Cluster components

| Component | Version | Source | Install method |
|-----------|---------|--------|----------------|
| Kubernetes (EKS) | 1.36 | Provided by the EKS platform (`terraform/modules/eks/main.tf`) | — |
| Karpenter | 1.15.3 | Provided by the EKS platform | Helm, **from the platform repo** |
| NVIDIA GPU Operator | `v26.7.3` | `https://helm.ngc.nvidia.com/nvidia`, chart `gpu-operator` | Helm *([GPU Operator](#gpu-operator))* |
| Dynamo platform (operator + CRDs) | `1.7.1` | `https://helm.ngc.nvidia.com/nvidia/ai-dynamo`, chart `dynamo-platform` | Helm |
| Grove | `v0.2.0-beta1` | `oci://ghcr.io/ai-dynamo/grove/grove-charts` | Helm, separate release *([Grove and KAI versions](#grove-and-kai-versions))* |
| KAI Scheduler | `v0.17.0` | `oci://ghcr.io/kai-scheduler/kai-scheduler/kai-scheduler` | Helm, separate release *([Grove and KAI versions](#grove-and-kai-versions))* |
| Crossplane `provider-aws-s3` | `v2.9.0` | `xpkg.upbound.io/upbound/` | **From the platform repo**; this repo writes the model bucket *([Model loading](#model-loading))* |
| kube-prometheus-stack (Prometheus, Grafana, Alertmanager) | chart `82.18.0` | — | **From the platform repo**; this repo adds PodMonitors, rules and a dashboard *([Monitoring](#monitoring))* |

### Images

The Dynamo images' contents are from the v1.7.1 release notes, "Key
Dependencies". Digests are of the multi-arch index; the full digests are in
`gitops/serving/qwen3-disagg.yaml` and `gitops/mooncake/mooncake.yaml`.

| Image | Tag | Size (amd64, compressed) | Contains |
|-------|-----|--------------------------|----------|
| `nvcr.io/nvidia/ai-dynamo/sglang-runtime` | `1.7.1@sha256:4db659ba…` | 15.9 GB | SGLang `v0.5.23`, NIXL `v1.5.2`, UCX `v1.22.0`, CUDA 13.0, `mooncake-transfer-engine-cuda13>=0.3.14,<0.4` |
| `nvcr.io/nvidia/ai-dynamo/dynamo-frontend` | `1.7.1@sha256:2c2aa159…` | 4.4 GB | OpenAI-compatible frontend and KV router, without an inference engine |
| `nvcr.io/nvidia/ai-dynamo/kubernetes-operator` | `1.7.1` | — | Set by the chart |
| `kvcacheai/mooncake` | `0.3.14-cuda13@sha256:43b0ae9d…` | 110 MB | `mooncake-transfer-engine-cuda13==0.3.14` on `python:3.12-slim`, with a stub `libcuda` *([Mooncake](#mooncake))* |
| `amazon/aws-cli` | `2.43.7@sha256:7c55c4b0…` | — | The init containers: wait for `_COMPLETE`, copy the frontend's tokenizer and config |

### Model

| Model | License | Gated | Revision |
|-------|---------|-------|----------|
| `Qwen/Qwen3-0.6B` (served) | Apache 2.0 | No | Commit `c1899de289a04d12100db370d81485cdf75e47ca`; one 1.5 GB safetensors file *([Qwen3-0.6B](#qwen3-06b))* |
| `Qwen/Qwen3-8B` | Apache 2.0 | No | Commit `b968826d9c46dd6066d109eabc6255188de91218`; five safetensors files, 16.4 GB *([Qwen3-8B](#qwen3-8b))* |

---

## Nodes

### Node pools

| Pool | Instance | GPU | Nodes | Runs |
|------|----------|-----|-------|------|
| `llm-gpu-prefill` | g6.2xlarge, or g5.2xlarge as fallback (8 vCPU, 32 GiB, 450 GB NVMe) | 1 × L4 24 GB (g5: A10G 24 GB) | 2, cap 4 | SGLang prefill, TP=2 |
| `llm-gpu-decode` | g6.xlarge, or g5.xlarge as fallback (4 vCPU, 16 GiB, 250 GB NVMe) | 1 × L4 24 GB (g5: A10G 24 GB) | 2, cap 4 | SGLang decode, TP=2 |
| `llm-cpu` | r6a/r7a/r6i.large (2 vCPU, 16 GiB) | — | 1–2, cap 2 | Frontend, Mooncake |

- **Prefill is g6.2xlarge for its RAM**, which HiCache's host tier needs
  ([HiCache](#hicache)). Decode keeps no host pool (`cpu_tensor` retraction
  backup), so g6.xlarge is enough.
- **The GPU caps are twice what serving uses**, so a new TP pair can start
  beside the old one during a rollout
  ([What the operator sets up](#what-the-operator-sets-up)).
- **Local NVMe** is set up as RAID0 (`instanceStorePolicy`) and holds the
  kubelet and containerd directories, so the 15.9 GB runtime image unpacks
  there. The weights stream from S3. The CPU instances have no instance store and
  use a 40 GiB root volume.
- **Availability.** g6.xlarge and g6.2xlarge are both offered in `ap-south-1a`
  and `ap-south-1b`, the AZs of the platform's private subnets
  (`describe-instance-type-offerings`). Being offered doesn't mean being in
  stock: EC2 can return `InsufficientInstanceCapacity` for a type in every AZ
  at once, and a TP pair's gang then waits for its last node.
- **g5 fallback.** Each GPU pool also allows the same-sized g5 (g5.2xlarge,
  g5.xlarge): same vCPU, memory and NVMe, an A10G instead of an L4, and the same
  G-instance quota. Karpenter launches the cheapest type with capacity, so g6
  while there is any. A10G has about twice the L4's memory bandwidth (faster
  decode) but no FP8, which this BF16 setup doesn't use, and costs more per
  hour. A TP pair can end up on one of each; it works, and runs at the slower
  GPU's pace.
- **Quota.** The GPU nodes count against "Running On-Demand G and VT
  instances" (`L-DB2E81BA`, in vCPUs), which is 0 on a new account. The account
  has 32. Serving uses 24 (2 × 8 + 2 × 4); both pools at their caps come to 48.
  At 32, the 8 spare vCPU fit a new decode pair but not a new prefill pair.
  Above the quota, GPU NodeClaims fail with `VcpuLimitExceeded`. The CPU pool
  uses the standard-instance quota.

### Taints

Each GPU pool carries `nvidia.com/gpu=<role>:NoSchedule`. The key keeps every
non-GPU pod off; the value keeps a decode worker off the prefill pool, because
a worker tolerates `nvidia.com/gpu=prefill` (or `=decode`) exactly. The GPU
Operator's DaemonSets and NFD worker tolerate the key with `operator: Exists`
by chart default. The platform's fluent-bit and OTel agent tolerate everything
(`operator: Exists`), so they run there too.

The CPU pool is tainted `llm-inference/role=cpu`.

### Placement

Shared with mlops-platform: **system** components (operators, controllers,
platform services) run on the platform's **core** node group; **workloads**
(the pods doing the ML work: training, batch, inference) run on **workload
pools**. Here the workload pools are this repo's GPU and CPU NodePools. The
Dynamo frontend and Mooncake are inference workloads, so they stay off core.

| Where | What |
|-------|------|
| Core (`app=core`) | GPU Operator controller, NFD master and gc, Grove, KAI (operator, scheduler, binder, admission, ...), Dynamo operator and its preflight Jobs |
| `llm-gpu-prefill` / `llm-gpu-decode` | SGLang prefill and decode workers |
| `llm-cpu` | Dynamo frontend and router, Mooncake master and store |
| Every GPU node | GPU Operator DaemonSets (device plugin, GFD, DCGM exporter, validator) and NFD worker |

Every node in the cluster is tainted, so Helm hook Jobs need the placement too:

- `dynamo-platform`'s two pre-install Jobs (Grove compatibility, upgrade path)
  inherit `controllerManager.tolerations` but take their own `affinity`; both
  are set.
- KAI's four hook Jobs take `global.nodeSelector` and `global.tolerations`,
  which also flow into the `kai.scheduler/v1 Config` its post-install Job
  applies, so the scheduler and binder pods its operator creates at runtime
  land on core as well.

The core group is a fixed managed node group (2 × m6a.large, cluster-autoscaler
max 4), and both this repo and mlops-platform add controllers to it.

### GPU Operator

The EKS AL2023 NVIDIA AMI ships the driver and the container toolkit, so the
operator runs with `driver.enabled: false` and `toolkit.enabled: false`. It
manages only the device plugin, GPU feature discovery, NFD, and the DCGM
exporter.

- `cdi.enabled` (on by default in v26.7.3) is **off**: the operator's CDI specs
  are written by its own toolkit DaemonSet, which is disabled.
- MIG manager is off: L4 has no MIG.
- The operator and NFD master/gc select `app: core` nodes, and every operand
  DaemonSet tolerates `nvidia.com/gpu` with `Exists`.

---

## Scheduling

### Grove and KAI versions

Both are pinned to what `dynamo-platform` 1.7.1 declares, not their latest
releases, and installed as their own Helm releases.

| | Latest | Pinned | Source |
|---|---|---|---|
| Grove | `v0.2.2-beta1` | `v0.2.0-beta1` | Chart annotation `dynamo.nvidia.com/grove-version`; v1.7.0 release notes: *"Grove v0.2.0-beta1 is required"* |
| KAI Scheduler | `v0.19.2` | `v0.17.0` | The version bundled in `dynamo-platform`'s `Chart.yaml` |

The operator runs a `grovePreflight` Job that validates an externally installed
Grove. The chart recommends installing Grove separately for production.
`global.kai-scheduler.enabled: true` makes the operator inject `schedulerName`
and queue labels.

### Tensor parallelism across nodes

Each node has one GPU, so TP=2 spans two nodes. Upstream ships this topology as
`examples/backends/sglang/deploy/disagg-multinode.yaml` at `v1.7.1`.

A component with `multinode.nodeCount: N` becomes a Grove `PodCliqueSet`.
Grove expresses "all N pods or none" as a `PodGang`, and KAI Scheduler honours
it. Without gang scheduling, one pod of a TP pair can land while its partner
stays pending, holding a GPU while serving nothing. The alternative in the
v1.7.0 notes, LWS, needs Volcano or Kueue for gang scheduling.

The TP ranks talk NCCL over TCP sockets: these instances have no EFA.

### KAI and Karpenter

KAI's `global.clusterAutoscaling` enables `node-scale-adjuster`, which exists
only for **fractional** GPU requests: those are carried in annotations, so an
autoscaler can't see them. Whole-GPU requests are ordinary pod resources, and
KAI documents native support for Kubernetes node autoscalers, with a Karpenter
page (`docs/gpu-sharing/autoscaling/karpenter.md` at v0.17.0). The flag stays
`false`.

---

## Dynamo operator

### Discovery without etcd or NATS

The `dynamo-platform` chart defaults `global.etcd.install` and
`global.nats.install` to `false`, and `dynamo-operator.discoveryBackend` to
`kubernetes`. Its values file: *"NATS is optional because the default request
and event planes use TCP and ZMQ, respectively."* Neither is installed.

### Webhook certificates

Neither Grove nor the Dynamo operator uses cert-manager here. Both generate a
self-signed webhook certificate at runtime and write the CA into their webhook
configurations' `caBundle`, while their charts render `caBundle: ""`. Both
Applications carry `ignoreDifferences` on `.webhooks[]?.clientConfig.caBundle`
with `RespectIgnoreDifferences=true`, so selfHeal doesn't reset the CA.

Grove also renders an empty webhook Secret by default, which would overwrite
the generated certificate on every sync. Its values file says to set
`webhookServerSecret.enabled: false` "when deploying via ... GitOps tools
(ArgoCD, FluxCD)", which this repo does.

Grove's `PodCliqueSet` CRD also has a **conversion** webhook (the Dynamo
operator writes `grove.io/v1alpha1`, which Grove converts to `v1beta1`). The
chart's CRD file points it at `grove-operator` in `default`, with no CA; the
operator's `crd-installer` init container patches the service namespace and CA
at startup (`crdInstaller` in the chart's values: "The init container always
configures the PodCliqueSet conversion webhook"). The Grove Application
therefore also ignores `/spec/conversion/webhook/clientConfig` on
`podcliquesets.grove.io`. Without that, selfHeal restores `default`, and the
Dynamo operator fails every PodCliqueSet with *service "grove-operator" not
found*: the graph stays `failed` and no worker pods, and so no GPU nodes,
appear.

### What the operator sets up

- **Multinode SGLang arguments.** For a component with `multinode.nodeCount`,
  the operator injects `--dist-init-addr`, `--nnodes` and `--node-rank`; its
  docs say not to set them by hand (`installation/multinode-orchestration.md`).
- **The frontend's command.** The operator defaults the frontend container to
  command `["python3"]` and args `["-m", "dynamo.frontend"]`
  (`internal/dynamo/component_frontend.go`). Args given in the DGD replace the
  default args whole, so a frontend with its own args must also set
  `command: ["python3", "-m", "dynamo.frontend"]`, or it runs bare `python3`
  with them and exits (*unknown option --router-mode*).
- **Services.** Named `<dgd>-<component, lowercased>`, so the frontend's is
  `qwen3-frontend`, port `http` (8000). Readiness is `GET /health`, liveness
  `GET /live` (`internal/consts/consts.go`, `internal/dynamo/component_frontend.go`).
- **No Ingress.** v1beta1 dropped the component `ingress` field
  (`ingress_types.go`: "intentionally not part of the v1beta1 API"), so this
  repo writes a plain `networking.k8s.io/v1` Ingress.
- **No surge setting.** The v1beta1 DGD has `restart.strategy`
  (Sequential/Parallel) but no `maxSurge`/`maxUnavailable`. The 1.7.1 release
  notes say the operator keeps old prefill workers until the new generation is
  serving, which is what the GPU pools' caps leave room for. A new pair that
  doesn't fit the quota can't launch, and the old one stays
  ([Node pools](#node-pools)).

### Cluster-scoped kinds

The `llm` AppProject allows these cluster-scoped kinds, beyond the usual RBAC,
CRD and webhook set. They come from the charts at their pinned versions
(`helm template --include-crds`, each CRD's `scope`):

| Kind | From |
|------|------|
| `nvidia.com/ClusterPolicy` | GPU Operator |
| `scheduling.run.ai/Queue` | KAI (`default-queue`, `default-parent-queue`) and Dynamo (`dynamo`, `dynamo-default`) |
| `kai.scheduler/SchedulingShard` | KAI |
| `scheduling.k8s.io/PriorityClass` | KAI (`build`, `build-preemptible`, `inference`, `train`) |
| `Namespace` | This repo's namespaces app, `kai-resource-reservation` included. KAI's chart would create that one itself; `resourceReservation.createNamespace: false` leaves it to the namespaces app, and the chart's ServiceAccount and RoleBinding in it make it a project destination |
| `karpenter.sh/NodePool`, `karpenter.k8s.aws/EC2NodeClass` | This repo's node pools |

A chart version that adds a cluster-scoped kind fails the sync with
*"resource … is not permitted in project llm"*.

---

## The model

### Model loading

```
laptop: scripts/upload-model.sh ──▶ S3 s3://<bucket>/<model>/<revision>/
                                      ├──▶ prefill, decode: Run:ai Model Streamer, weights straight to GPU
                                      └──▶ frontend: init container copies tokenizer and config
```

**S3 is the only copy the cluster reads.** The script downloads the exact
commit and uploads it under `<model>/<sha>/`, writing `_COMPLETE` last. It runs
with the operator's own AWS credentials; in the cluster only the serving pods
can read the bucket, and nothing can write to it. Reads go through the
platform's S3 gateway endpoint, not the NAT gateway.

**Workers: the Run:ai Model Streamer, through SGLang.** In SGLang v0.5.23 an
`s3://` model path selects the `runai_streamer` load format
(`arg_groups/model_path_hook.py`). SGLang first pulls everything except the
weights (`*.safetensors`, `*.bin`, `*.pt`, …) to
`$SGLANG_CACHE_DIR/model_streamer/<hash>` (`utils/runai_utils.py`), then
`RunaiModelStreamerLoader` (`model_loader/loader.py`) streams the safetensors
with concurrent reads, into GPU memory. Its `distributed` option defaults to
true for object-storage paths: the ranks split the tensors between them, as
byte ranges balanced by size, so a single file is shared too
(`distributed_streamer/partition.py`, `partition_by_chunks`, in
run-ai/runai-model-streamer). Each rank reads its part from S3 and they
broadcast to each other over `torch.distributed`. Every rank ends up with the
full tensors and keeps its TP shard, but S3 is read once per TP group, not once
per rank. The streamer and its S3 plugin come from the upstream
`lmsysorg/sglang:v0.5.23-runtime` image the Dynamo image is built on, whose
Dockerfile installs `runai-model-streamer[s3,gcs,azure]>=0.15.7` (V19).

**Dynamo passes `s3://` through.** Dynamo 1.7.1's SGLang worker skips its own
download for object-storage paths (`sglang/args.py`, `should_fetch_model`)
and registers the model from SGLang's local metadata directory
(`sglang/register.py`, `_register_model_source_path`). Dynamo's
`fast-model-loading.mdx` lists `runai_streamer` as vLLM-only; that table
predates SGLang's support.

**Frontend: the metadata only.** The frontend tokenizes, so it needs the
tokenizer and chat template. A worker registers them as paths on its own pod.
The frontend uses a path when it exists locally, otherwise the same file name
under its own `--model-path`, otherwise Hugging Face, and checks each file's
hash against the worker's (`lib/llm/src/model_card.rs`,
`checked_file_uri` and `resolve_uri`). An init container copies the prefix
minus the weights into an `emptyDir`, and `--model-path` points at it (V20).
`HF_HUB_OFFLINE=1` turns the Hugging Face fallback into an error.

**Identity.** The platform's read-only role (`terraform/llm-workload-irsa.tf`)
trusts exactly `llm-serving/model-reader`, and every component sets
`serviceAccountName: model-reader`. The operator only assigns its own
ServiceAccount, `<dgd>-k8s-service-discovery`, when the field is empty
(`internal/dynamo/graph.go`), so this repo also carries the Role that account
would have had (`internal/discovery/resource.go`): `endpoints`, `pods` and
`endpointslices` read, and `dynamoworkermetadatas` write (V21).

**Startup order.** Each worker's init container waits for the upload's
`_COMPLETE` marker, so serving enabled before the upload waits rather than
crash-loops.

**Models are defined once**, in `config/model.yaml`. The ApplicationSets read
it through a git files generator in a matrix with the cluster generator, and
`upload-model.sh` reads the same file. `models` lists every model that may be
served; `serving` names the one the graph loads. A model change is an upload
and one pull request, and rollback points `serving` back at a model still in
S3.

`scripts/verify.py` rejects a `serving` value that isn't a key of `models`, a
malformed entry, a revision hardcoded anywhere else, a template reference the
file doesn't define, an ApplicationSet that uses the file without loading it,
and a serving component that doesn't run as `model-reader`.

### Qwen3-0.6B

Chosen for size (1.5 GB): the subject is the serving setup, not the model. From
its `config.json`: 16 attention heads and 8 KV heads, so TP=2 divides evenly; a
40,960-token window, capped at 32,768 here.

Qwen3-0.6B is a hybrid model that emits `<think>…</think>` before answering.
Per Dynamo v1.7.1's `reasoning-parsing.mdx`, the workers run
`--dyn-reasoning-parser qwen3`, which moves thinking into `reasoning_content`,
and `--dyn-default-thinking-mode disabled`, so a request gets a direct answer
unless it sends `chat_template_kwargs: {"enable_thinking": true}`. The
reasoning parser is per model, in `config/model.yaml`.

Tool calls are `<tool_call>` JSON, parsed with `--dyn-tool-call-parser hermes`
(`use-cases/tool-calling-and-reasoning`). A 0.6B model calls tools unreliably;
the smoke test reports that as a warning, not a failure.

### Qwen3-8B

Defined in `config/model.yaml` but not served, and not uploaded unless you
run `upload-model.sh qwen3-8b`. It has not been run here: the figures below
are computed from its `config.json` and the L4's memory, not measured. From
its `config.json` at
`b968826d`: 32 attention heads and 8 KV heads, so TP=2 divides evenly; 36
layers; the same 40,960-token window; bf16, 16.4 GB of safetensors
(`model.safetensors.index.json`). Same chat format and parsers as Qwen3-0.6B.

| Per TP rank | |
|---|---|
| Weights | ~7.6 GiB |
| KV cache | 72 KiB per token (36 layers × 4 KV heads × 128 × 2 × 2 bytes) |
| Decode KV pool at 0.85 | ~11.5 GiB, roughly 165k tokens |
| Prefill KV pool at 0.5 | ~3.6 GiB, roughly 52k tokens |

On one L4 at 0.85 the full 15.3 GiB of weights would leave ~3.8 GiB of KV at
144 KiB per token, roughly 28k tokens; TP=2 is what gives it a usable cache. The decode node's memory during
loading is V22.

---

## Serving

### KV transfer

`--disaggregation-transfer-backend` accepts `mooncake`, `nixl`, `ascend` and
`fake` in SGLang 0.5.23. The workers use `nixl`, as the upstream examples do,
so Mooncake is only HiCache storage. g6 instances have no EFA, so NIXL's UCX
backend runs over TCP (`UCX_TLS=tcp,cuda_copy`).

### HiCache

HiCache runs on the prefill workers only, with three tiers:

| Tier | Where | Size |
|------|-------|------|
| L1 | GPU memory | `--mem-fraction-static` per model: roughly 70k tokens per rank for 0.6B (0.2), 52k for 8B (0.5) |
| L2 | Pinned host RAM on the prefill node, per rank | 6 GB, roughly 100k tokens |
| L3 | Mooncake store on the CPU pool, shared ([Mooncake](#mooncake)) | 8 GB |

**Prefill only.** In `sglang/srt/arg_groups/hicache_hook.py` at `v0.5.23`, the
only disaggregation restriction is that `--hicache-host-memory-mode
buffer_only` is refused on **decode**; the error text says *"Prefill instances
share the standard scheduler path and are supported."* Decode has its own
offload option (`--disaggregation-decode-enable-offload-kvcache`), not used
here.

**Decode retraction backup.** When decode runs out of KV memory it retracts a
request and keeps its KV for later. If `--disaggregation-decode-retraction-backup`
is unset, `resolve_decode_retraction_backup` in `mem_cache/kv_cache_builder.py`
(v0.5.23) picks `host_pool` for a decode server with an MHA KV pool, which
Qwen3 has. `host_pool` is a HiCache host pool: `auto_size_hicache` runs even
without `--enable-hierarchical-cache`, and in a 13 GiB container it fails with
*"No host memory is left for HiCache after the 10 GiB reserve"*. Decode sets
`cpu_tensor`, which copies a retracted request's KV into a CPU tensor only when
it is retracted and reserves no pool.

**Host memory.** SGLang v0.5.23 sizes L2 against the container's remaining
memory (cgroup limit minus usage, `mem_cache/host_memory.py`) minus a fixed
reserve with no flag (`mem_cache/pool_host/base.py`):

```python
HICACHE_HOST_MEMORY_RESERVE_BYTES: int = 10 * (1024**3)
```

If the pool doesn't fit, it fails with *"Not enough host memory available"*. A
g6.xlarge's 16 GiB can't hold the worker plus that reserve. On g6.2xlarge the
prefill limit is 26 GiB: process ~5 GiB (estimate), `/dev/shm` 1 GiB, the
10 GiB reserve and the 6 GB pool.

| Setting | Value | Why |
|---------|-------|-----|
| `--mem-fraction-static` (prefill) | `prefillMemFraction` in `config/model.yaml`: `0.2` for 0.6B, `0.5` for 8B | It covers weights and KV cache. Qwen3-0.6B's KV is 56 KiB per token per TP rank (28 layers × 4 KV heads × 128 × 2 × 2 bytes); at 0.85 the pool would hold roughly 330k tokens, which demo traffic never fills, so the lower tiers would see no use. Qwen3-8B's is 72 KiB (36 layers); 0.5 of an L4 is its 7.6 GiB of weights per rank plus ~3.6 GiB of KV. Decode keeps 0.85. |
| `--hicache-size` | `6` (GB per rank) | More than the GPU pool for either model (~105k tokens for 0.6B, ~81k for 8B), which SGLang expects. Fixed, because the memory limit is fixed. |
| `--hicache-mem-layout` | `page_first` | The layout SGLang uses with Mooncake (`hicache_hook.py`) |
| `--hicache-write-policy` | `write_through` | As in Dynamo's HiCache example |
| `--hicache-storage-prefetch-policy` | `timeout` | Recommended for Mooncake in Mooncake's SGLang guide |
| extra-config `protocol` | `tcp` | SGLang defaults to `rdma` (`environ.py`), which these instances don't have |
| extra-config `metadata_server` | `P2PHANDSHAKE` | No separate metadata service; the store uses the same value |
| extra-config `global_segment_size` | `"0"` | L3 memory comes from the store, not the workers |
| extra-config `enable_group_semantics` | `true` | Recommended in Dynamo's `hicache.md` for the router's L3 lookups |
| `MOONCAKE_LOCAL_HOSTNAME` | pod IP | SGLang's default is `localhost`; the env var takes precedence over extra-config |

Dynamo's guide warns about a Mooncake crash with `--enable-metrics` in SGLang
0.5.11–0.5.12; it is fixed in the Mooncake versions this image has, so the
workers keep `--enable-metrics`.

`scripts/verify.py` checks that the Mooncake addresses, protocol, metadata mode
and page sizes agree across files.

### Mooncake

Mooncake is HiCache's L3, and the source of tier-aware routing: the Dynamo
router tracks which tier each KV block lives on and credits Mooncake hits when
scoring workers (`docs/.../backends/sglang/hicache.md` at v1.7.1).

| Requirement | Met by |
|-------------|--------|
| SGLang ≥ 0.5.11 (host-tier KV events) | `v0.5.23` in the image |
| Mooncake master with KV event publisher (kvcache-ai/Mooncake#2214) | Released in 0.3.12 |
| Mooncake client in the worker image | `mooncake-transfer-engine-cuda13>=0.3.14` |

CMake's `ENABLE_KV_EVENTS` defaults to OFF, but the release wheel build
(`.github/workflows/_build-wheel.yaml` at v0.3.14) passes `-DENABLE_KV_EVENTS=ON`.
In the CUDA 13 wheel (`mooncake_transfer_engine_cuda13-0.3.14-cp312`),
`mooncake_master` contains the `KvEventPublisher` symbols and the
`--enable_kv_events` / `--kv_events_*` flags, and the wheel bundles `libzmq`.

**Image.** `kvcacheai/mooncake` is Mooncake's published image
(`docker/master-cuda13.Dockerfile`): the PyPI wheel at 0.3.14, in the range the
runtime image pins (`>=0.3.14,<0.4`), 110 MB. It installs a stub
`libcuda.so.1`, because `mooncake_client` links `libcuda.so.1` and
`libcudart.so.13`, which a CPU node lacks.

**Master.** One replica on the CPU pool. KV events on 5557
(`--enable_kv_events=true`, `--kv_events_block_size=64`), RPC on 50051, and an
admin port on 9003 serving `/metrics`, `/health` and `/kv_events/status`. The
admin port also lists keys, so the Service is ClusterIP only.

**Store.** A standalone `mooncake_client` on the CPU pool with an 8 GB segment,
so L3 isn't tied to the prefill pods. Over TCP the segment is ordinary process
memory (`real_client.cpp`), plus a 1 GiB buffer, so the pod requests 10 GiB with
equal limits. `--host` is the address peers dial, so it is the pod IP (flags
from `real_client_main.cpp` at v0.3.14). KV pages move directly between a
prefill rank and the store; the master only coordinates.

Both are gated on `llm-serving=enabled`, like the serving graph.

### Frontend

The upstream example runs the frontend from `sglang-runtime` (15.9 GB). This
repo uses `dynamo-frontend` (4.4 GB), the frontend and router without an engine.
The platform's workload nodes have a 20 GiB root volume, so the frontend runs
on the `llm-cpu` pool (40 GiB root) with Mooncake.

| Setting | Value | Why |
|---------|-------|-----|
| `--shared-cache-type` | `hicache` | Enables the router's Mooncake index. `--shared-cache-multiplier` is deprecated in 1.7.1 and defaults to 0.5, so it isn't set. |
| `DYN_MOONCAKE_KV_EVENTS_ENDPOINT` | `tcp://mooncake-master…:5557` | The master's event stream |

### Public endpoint

The Dynamo frontend has no authentication, so the ALB's `inbound-cidrs` is the
only bound on who can run inference. It fails closed:

- Read with a plain `index`, a missing annotation would render an empty
  `inbound-cidrs`, which means `0.0.0.0/0`. The generator reads it with
  `| default "llm-demo-inbound-cidrs-not-set"`.
- The Ingress template swaps any list containing `0.0.0.0/0` for a similar
  non-CIDR string.
- Either way the load balancer controller gets something that isn't a CIDR and
  should refuse the Ingress.

`scripts/verify.py` fails the build if an internet-facing Ingress lacks
`inbound-cidrs` or the fail-closed default.

- **Backend** `qwen3-frontend`, port `http` (8000); the ALB health-checks
  `/health`.
- **Exact paths only.** The same port serves `/metrics`, `/health` and `/live`,
  so the Ingress routes `/v1/chat/completions` and `/v1/models` and nothing
  else.
- **Idle timeout 300 s** for streamed responses; **deregistration delay 30 s**.

---

## Monitoring

Everything goes into the platform's kube-prometheus-stack, which selects
PodMonitors and PrometheusRules labelled `release: prometheus`, loads
dashboards from ConfigMaps labelled `grafana_dashboard: "1"`, and sends alerts
labelled `notify: slack` to Slack.

| Source | Scraped by | Job label |
|--------|-----------|-----------|
| Frontend `dynamo_frontend_*`, router `dynamo_component_router_*` | The Dynamo chart's PodMonitor, on with `dynamo.metrics.podMonitors.enabled: true` (its default auto-detect sees no CRDs under `helm template`) | `dynamo-system/dynamo-frontend` |
| SGLang `sglang:*` on prefill and decode | The chart's worker PodMonitor, system port; workers run with `--enable-metrics` | `dynamo-system/dynamo-worker` |
| Mooncake master `master_*` | This repo's PodMonitor on the admin port | `llm-serving/mooncake-master` |
| GPUs `DCGM_FI_DEV_*` | The GPU Operator's DCGM exporter ServiceMonitor | — |
| `kube_*` | The platform's kube-state-metrics | — |

Metric names come from Dynamo 1.7.1's metrics catalog, SGLang 0.5.23's
`observability/metrics_collector.py`, and the strings in the Mooncake 0.3.14
master binary, which has no published list.

The serving alerts are gated on `llm-serving=enabled`, like the graph, so a
model that is switched off doesn't alert as down. The idle-GPU and XID alerts
are always on. Grafana and Prometheus placeholders are escaped once
(`` {{ `{{status}}` }} ``) because ArgoCD renders the values as a Go template.

`scripts/verify.py` checks the labels, the routing label on every alert, and
that the dashboard JSON parses.

---

## Still to verify on a live cluster

| # | Question | If it fails |
|---|----------|-------------|
| V2 | Does Karpenter's `al2023@latest` alias pick the NVIDIA AMI for g6 (and g5), with a driver new enough for CUDA 13.0? The node's `nvidia.com/cuda.runtime-version.major` label is ≥ 13. | Pin an AMI alias with a newer driver |
| V2b | With the GPU Operator's toolkit and CDI off, does the device plugin expose the GPU through the AMI's nvidia runtime? | Turn `cdi.enabled` back on |
| V3 | Does Karpenter provision nodes for pods held by KAI ([KAI and Karpenter](#kai-and-karpenter))? | Pre-provision the GPU nodes, or drop gang scheduling |
| V4 | Does NIXL move KV cache between nodes with `UCX_TLS=tcp,cuda_copy`? The decode log shows completed transfers. | Unset `UCX_TLS`, or use `--disaggregation-transfer-backend mooncake` |
| V6 | Do the operator's default startup probes allow for a cold start (16 GB image pull, model streamed from S3)? | Set a `startupProbe` with a larger `failureThreshold` |
| V7 | Does cross-node TP=2 come up (NCCL over sockets)? | Check with `NCCL_DEBUG=INFO` |
| V8 | Do the workers and frontend start with `HF_HUB_OFFLINE=1`? | Drop it, and find the lookup in the frontend log |
| V11 | When the worker spec changes, does the operator start the new TP pair beside the old one for both groups, and does Karpenter add the nodes? | `kubectl delete dynamographdeployment qwen3`: a recreate, with downtime |
| V12 | Does the AWS Load Balancer Controller reject a non-CIDR `inbound-cidrs`? | Gate the ingress ApplicationSet on a label set together with the annotation |
| V14 | Does `mooncake_client` start on a CPU node with the stub `libcuda`? The store log shows `Mounting segment`. | Give the workers a `global_segment_size` and remove the store |
| V15 | Is the runtime image's Mooncake 0.3.14? `pip show mooncake-transfer-engine-cuda13` in a prefill pod. | Pin the master image to that version |
| V16 | Does each prefill rank allocate its 6 GB L2 pool? The log shows `hierarchical KV host pool`, not *Not enough host memory*. | Lower `--hicache-size` or raise the memory limit |
| V17 | Does the router see L3? `dynamo_component_router_shared_cache_hit_rate` (a histogram) above 0 after a repeated prompt. | Check `dynamo_router_shared_cache_errors_total` and the frontend log |
| V18 | Does Prometheus list the frontend, every worker rank and the Mooncake master as targets, and do the dashboard panels have data? Status → Targets shows the three job labels in [Monitoring](#monitoring). | A missing target: check the pod's `nvidia.com/metrics-enabled` label and the port name; an empty panel: compare the metric name with the pod's `/metrics` |
| V19 | Is the streamer's S3 plugin in the runtime image? `pip show runai-model-streamer runai-model-streamer-s3` in a prefill pod; the log shows `Loading safetensors using Runai Model Streamer`. | Build an image from the runtime image with `pip install runai-model-streamer-s3` |
| V20 | Does the frontend resolve the tokenizer from `--model-path`? Its log shows the model registered, and `/v1/models` lists it. | Check the init container copied `tokenizer*.json`; a hash mismatch means a different revision |
| V21 | Do the operator's pods, multinode ones included, run as `model-reader`, and does discovery work under its Role? `kubectl get pod -o jsonpath='{.spec.serviceAccountName}'`; the frontend sees both workers. | Compare the Role with the operator's own `qwen3-k8s-service-discovery-role` |
| V22 | With `serving: qwen3-8b`, does each decode rank load within its 13 GiB memory limit? `kubectl describe pod` shows no `OOMKilled` and the log reaches `Loading weights took`. | Cap the streamer's CPU buffer with `RUNAI_STREAMER_MEMORY_LIMIT` |
