#!/usr/bin/env python3
"""Repository invariants that ArgoCD would otherwise only report at sync time.

Every check here guards a failure that is either silent or only visible on a
live cluster:

  project       An Application in the wrong project is rejected by ArgoCD.
  destinations  A namespace the `llm` AppProject does not list fails the sync.
  sources       A repoURL the AppProject does not list fails the sync.
  pins          A floating chart version or `:latest` image makes two syncs of
                one commit deploy different software.
  gotemplate    Without missingkey=error a missing cluster-secret annotation
                renders as an empty string instead of failing generation.
  exposure      An internet-facing ALB must carry inbound-cidrs, read from the
                cluster Secret with a fail-closed default and never 0.0.0.0/0.
                The frontend has no authentication; the allowlist is the only
                bound, and a missing one is silent.
  model         config/model.yaml is the only place models are defined. It
                must be complete and in the layout upload-model.sh can read,
                `serving` must name one of its models, nothing else may
                hardcode a revision, every reference must exist, and every
                ApplicationSet using one must load the file. Otherwise the
                upload and the workers disagree on the S3 path and the workers
                wait forever for a _COMPLETE marker that will never appear.
  s3access      Every serving component runs as model-reader, the one
                ServiceAccount the platform's read-only S3 role trusts, and the
                workers load an s3:// path. A mismatch shows only on a live
                cluster, as AccessDenied in a worker's log.
  hicache       The Mooncake wiring (gitops/mooncake/ and the serving graph)
                must agree: the addresses the workers and the frontend dial
                must be the master Service's, the store and the workers must
                use the same transport and metadata mode, and every page size
                must be one value. Each mismatch shows only as a shared-cache
                hit rate of 0.
  finalizers    Every generated Application deletes its resources when it is
                removed, except the operators and namespaces (NO_FINALIZER).
                Without it, removing the llm app leaves GPU NodePools and the
                bucket running.
  monitoring    PodMonitors and PrometheusRules carry release: prometheus,
                every alert carries notify: slack and a severity, dashboard
                ConfigMaps carry grafana_dashboard: "1" and valid JSON, and the
                Dynamo chart's PodMonitors are on. Each failure is silent: the
                object exists and Prometheus, Alertmanager or Grafana ignores it.

ALLOWED_* mirror the platform repository's optional/llm/llm-project.yaml. They
are duplicated on purpose: this repo cannot read that file in CI, and a change
to either side should be a deliberate edit to both.

Run:  python3 scripts/verify.py
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
GITOPS = ROOT / "gitops"

PROJECT = "llm"

ALLOWED_DESTINATIONS = {
    "argocd",
    "llm-serving",
    "gpu-operator",
    "dynamo-system",
    "kai-scheduler",
    "kai-resource-reservation",
    "monitoring",
}

ALLOWED_SOURCES = {
    "https://github.com/Beem0807/llm-inference-platform.git",
    "https://github.com/Beem0807/eks-gitops-platform.git",
    "https://helm.ngc.nvidia.com/nvidia",
    "https://helm.ngc.nvidia.com/nvidia/ai-dynamo",
    "ghcr.io/ai-dynamo/grove",
    "ghcr.io/kai-scheduler/kai-scheduler",
}

# Git sources may track a branch; only Helm chart versions must be exact.
FLOATING_VERSION = re.compile(r"[*^~xX<>]|latest|HEAD", re.IGNORECASE)
LATEST_IMAGE = re.compile(r"image:\s*['\"]?[^\s'\"]+:latest\b")


def app_specs(doc: dict) -> list[dict]:
    """The Application spec(s) a document produces."""
    if doc.get("kind") == "Application":
        return [doc["spec"]]
    if doc.get("kind") == "ApplicationSet":
        return [doc["spec"]["template"]["spec"]]
    return []


def sources(spec: dict) -> list[dict]:
    return spec.get("sources") or ([spec["source"]] if "source" in spec else [])


MODEL_CONFIG = ROOT / "config" / "model.yaml"
MODEL_CONFIG_REL = "config/model.yaml"
MODEL_FIELDS = {
    "id", "revision", "servedName", "contextLength",
    "toolCallParser", "reasoningParser", "defaultThinkingMode",
    "prefillMemFraction",
}
SHA = re.compile(r"[0-9a-f]{40}")
# Template references to config/model.yaml: its top-level keys, and fields of a
# model entry through the $m variable both templates bind.
CONFIG_REF = re.compile(r"\.(?:models|serving|bucket)\b|\$m\.\w+")
ENTRY_FIELD_REF = re.compile(r"\$m\.(\w+)")


def has_model_generator(spec: dict) -> bool:
    """True if an ApplicationSet's generators include the git files generator
    for config/model.yaml, directly or inside a matrix."""
    def walk(gens: list) -> bool:
        for g in gens or []:
            files = (g.get("git") or {}).get("files") or []
            if any(f.get("path") == MODEL_CONFIG_REL for f in files):
                return True
            if walk((g.get("matrix") or {}).get("generators")):
                return True
        return False
    return walk(spec.get("generators"))


def check_model_config() -> list[str]:
    errors: list[str] = []
    rel = MODEL_CONFIG_REL
    try:
        cfg = yaml.safe_load(MODEL_CONFIG.read_text()) or {}
    except (OSError, yaml.YAMLError) as exc:
        return [f"{rel}: {exc}"]

    unknown = set(cfg) - {"bucket", "serving", "models"}
    if unknown:
        errors.append(f"{rel}: unknown top-level keys {sorted(unknown)}")
    if not str(cfg.get("bucket", "")).startswith("nabeem-llm-"):
        errors.append(f"{rel}: bucket must start with the platform's llm_bucket_prefix 'nabeem-llm-'")

    models = cfg.get("models") or {}
    if not isinstance(models, dict) or not models:
        return errors + [f"{rel}: models must be a non-empty map of name -> model"]
    if cfg.get("serving") not in models:
        errors.append(f"{rel}: serving {cfg.get('serving')!r} is not a key of models")

    revisions = []
    for name, m in models.items():
        where = f"{rel}: models.{name}"
        # The name is the model's S3 directory: s3://<bucket>/<name>/<revision>.
        if not re.fullmatch(r"[a-z0-9][a-z0-9.-]{0,62}", str(name)):
            errors.append(f"{where}: name must be lowercase letters, digits, '.' and '-', at most 63 characters")
        if not isinstance(m, dict):
            errors.append(f"{where}: must be a map")
            continue
        missing = MODEL_FIELDS - m.keys()
        extra = m.keys() - MODEL_FIELDS
        if missing:
            errors.append(f"{where}: missing {sorted(missing)}")
        if extra:
            errors.append(f"{where}: unknown fields {sorted(extra)}")
        for key, value in m.items():
            if not isinstance(value, str):
                errors.append(f"{where}.{key}: must be a string (quote it), got {value!r}")
        try:
            fraction = float(m.get("prefillMemFraction", ""))
        except ValueError:
            fraction = -1.0
        if not 0 < fraction < 1:
            errors.append(f"{where}.prefillMemFraction: must be a number between 0 and 1")
        rev = str(m.get("revision", ""))
        if SHA.fullmatch(rev):
            revisions.append(rev)
        else:
            errors.append(f"{where}.revision: must be a full 40-character commit sha")

    # upload-model.sh reads the file with awk, so the layout matters: entries
    # at two spaces, fields at four, nothing nested deeper.
    for n, line in enumerate(MODEL_CONFIG.read_text().splitlines(), 1):
        if line.startswith("      ") and line.strip() and not line.strip().startswith("#"):
            errors.append(f"{rel}:{n}: nested deeper than four spaces; upload-model.sh cannot read it")

    # Nothing else may spell out a revision, and every template reference must
    # exist in the file.
    for path in sorted(GITOPS.rglob("*.yaml")) + [ROOT / "scripts" / "upload-model.sh"]:
        text = path.read_text()
        prel = path.relative_to(ROOT)
        for rev in revisions:
            if rev in text:
                errors.append(f"{prel}: hardcodes revision {rev[:8]}; reference {rel} instead")
        for field in set(ENTRY_FIELD_REF.findall(text)):
            if field not in MODEL_FIELDS:
                errors.append(f"{prel}: references $m.{field}, not a field of a {rel} model")
    return errors


# Mirrors the platform's terraform/llm-workload-irsa.tf: the role trusts this
# one ServiceAccount in llm-serving, and bootstrap.sh writes its ARN to this
# cluster-Secret annotation.
READER_SA = "model-reader"
READER_ROLE_ANNOTATION = "llm-model-reader-role-arn"
SERVING = GITOPS / "serving" / "qwen3-disagg.yaml"


def check_s3_access() -> list[str]:
    errors: list[str] = []
    rel = SERVING.relative_to(ROOT)
    text = SERVING.read_text()
    components = re.findall(r"^\s+type: (frontend|prefill|decode)\s*$", text, re.MULTILINE)
    sas = re.findall(r"^\s+serviceAccountName: (\S+)\s*$", text, re.MULTILINE)
    if len(components) != 3:
        errors.append(f"{rel}: expected frontend, prefill and decode components, found {components}")
    if sorted(set(sas)) != [READER_SA] or len(sas) != len(components):
        errors.append(f"{rel}: every component needs serviceAccountName: {READER_SA} (found {sas})")
    if not re.search(rf"kind: ServiceAccount\s+metadata:\s+name: {READER_SA}\b", text):
        errors.append(f"{rel}: no ServiceAccount {READER_SA}")
    if f'index .metadata.annotations "{READER_ROLE_ANNOTATION}"' not in text:
        errors.append(f"{rel}: the role ARN must come from the {READER_ROLE_ANNOTATION} annotation")
    if not re.search(r'\$uri := printf "s3://%s/%s/%s" \.bucket \.serving \$m\.revision', text):
        errors.append(f"{rel}: $uri must be s3://<bucket>/<serving>/<revision> from {MODEL_CONFIG_REL}")
    paths = re.findall(r"- --model-path\s*\n\s*- (.+?)\s*$", text, re.MULTILINE)
    if paths.count('"{{ $uri }}"') != 2:
        errors.append(f"{rel}: prefill and decode must load --model-path {{{{ $uri }}}}, found {paths}")
    return errors


INBOUND = re.compile(r"alb\.ingress\.kubernetes\.io/inbound-cidrs:\s*(.*)$", re.MULTILINE)
FAIL_CLOSED = re.compile(r'index \.metadata\.annotations "llm-demo-inbound-cidrs" \| default "[^"]+"')


def check_exposure() -> list[str]:
    errors: list[str] = []
    for path in sorted(GITOPS.rglob("*.yaml")):
        text = path.read_text()
        rel = path.relative_to(ROOT)
        if "scheme: internet-facing" not in text:
            continue
        values = [v.strip().strip("'\"") for v in INBOUND.findall(text)]
        if not values:
            errors.append(f"{rel}: internet-facing with no inbound-cidrs - that is 0.0.0.0/0")
            continue
        for v in values:
            if not v:
                errors.append(f"{rel}: inbound-cidrs is empty, which means 0.0.0.0/0")
            elif "0.0.0.0/0" in v:
                errors.append(f"{rel}: inbound-cidrs is 0.0.0.0/0")
        if not FAIL_CLOSED.search(text):
            errors.append(
                f"{rel}: internet-facing, but llm-demo-inbound-cidrs is not read with a "
                "`| default \"<not-a-cidr>\"` - a missing annotation would render empty, i.e. 0.0.0.0/0"
            )
    return errors


SERVING = GITOPS / "serving" / "qwen3-disagg.yaml"
MOONCAKE = GITOPS / "mooncake" / "mooncake.yaml"
PAGE_SIZE = re.compile(r'- --page-size\s*\n\s*- "?(\d+)"?')
EXTRA_CONFIG = re.compile(r"- --hicache-storage-backend-extra-config\s*\n\s*- '([^']+)'")
EVENTS_ENV = re.compile(r"name: DYN_MOONCAKE_KV_EVENTS_ENDPOINT\s*\n\s*value: (\S+)")


def check_hicache() -> list[str]:
    """Cross-file consistency of the HiCache + Mooncake wiring."""
    import json

    if not MOONCAKE.exists():
        return []
    errors: list[str] = []
    srel, mrel = SERVING.relative_to(ROOT), MOONCAKE.relative_to(ROOT)
    serving = SERVING.read_text()

    # The Mooncake ApplicationSet's values carry no template expressions, so
    # they parse as YAML.
    appset = yaml.safe_load(MOONCAKE.read_text())
    resources = yaml.safe_load(appset["spec"]["template"]["spec"]["source"]["helm"]["values"])["resources"]
    by_name = {(r["kind"], r["metadata"]["name"]): r for r in resources}
    svc = by_name.get(("Service", "mooncake-master"))
    master = by_name.get(("Deployment", "mooncake-master"))
    store = by_name.get(("Deployment", "mooncake-store"))
    if not (svc and master and store):
        return [f"{mrel}: expected Service mooncake-master and Deployments mooncake-master, mooncake-store"]

    host = f"mooncake-master.{svc['metadata']['namespace']}.svc.cluster.local"
    ports = {p["name"]: p["port"] for p in svc["spec"]["ports"]}
    rpc_addr = f"{host}:{ports.get('rpc')}"
    events_addr = f"tcp://{host}:{ports.get('kv-events')}"

    def flags(dep: dict) -> dict:
        args = dep["spec"]["template"]["spec"]["containers"][0]["args"]
        return dict(a[2:].split("=", 1) for a in args if a.startswith("--") and "=" in a)

    m, st = flags(master), flags(store)
    cports = {p["name"]: p["containerPort"] for p in master["spec"]["template"]["spec"]["containers"][0]["ports"]}
    if str(cports.get("rpc")) != m.get("rpc_port"):
        errors.append(f"{mrel}: master --rpc_port {m.get('rpc_port')} is not its 'rpc' containerPort {cports.get('rpc')}")
    if not m.get("kv_events_bind_endpoint", "").endswith(f":{cports.get('kv-events')}"):
        errors.append(f"{mrel}: master --kv_events_bind_endpoint does not bind the 'kv-events' containerPort")
    if m.get("enable_kv_events") != "true":
        errors.append(f"{mrel}: master without --enable_kv_events=true - the router never sees L3")
    if st.get("master_server_address") != rpc_addr:
        errors.append(f"{mrel}: store --master_server_address is {st.get('master_server_address')!r}, the Service is {rpc_addr!r}")

    configs = EXTRA_CONFIG.findall(serving)
    if not configs:
        return errors + [f"{srel}: --hicache-storage-backend-extra-config not found"]
    for raw in configs:
        try:
            cfg = json.loads(raw)
        except ValueError as exc:
            errors.append(f"{srel}: extra-config is not JSON: {exc}")
            continue
        if cfg.get("master_server_address") != rpc_addr:
            errors.append(f"{srel}: extra-config master_server_address {cfg.get('master_server_address')!r} is not {rpc_addr!r}")
        # SGLang defaults to rdma, which does not exist on these instances.
        if cfg.get("protocol") != st.get("protocol"):
            errors.append(f"{srel}: extra-config protocol {cfg.get('protocol')!r} differs from the store's {st.get('protocol')!r}")
        if cfg.get("metadata_server") != st.get("metadata_server"):
            errors.append(f"{srel}: extra-config metadata_server differs from the store's")

    events = EVENTS_ENV.findall(serving)
    if events != [events_addr]:
        errors.append(f"{srel}: DYN_MOONCAKE_KV_EVENTS_ENDPOINT should be set once, to {events_addr!r}; found {events}")
    if "--shared-cache-type" not in serving:
        errors.append(f"{srel}: frontend without --shared-cache-type hicache - L3 hits are not routed on")

    sizes = set(PAGE_SIZE.findall(serving)) | {m.get("kv_events_block_size")}
    if len(sizes) != 1:
        errors.append(f"{srel}, {mrel}: page sizes disagree {sorted(map(str, sizes))}; prefill, decode and the master must match")
    return errors


# Left without ArgoCD's resources finalizer on purpose: a cascade has no
# order between Applications, and the Dynamo operator must still be running
# to process the graph's own deletion. They cost core-node capacity only.
NO_FINALIZER = {"llm-namespaces", "llm-gpu-operator", "llm-grove", "llm-kai-scheduler", "llm-dynamo-platform"}
FINALIZER = "resources-finalizer.argocd.argoproj.io"

DYNAMO_PLATFORM = GITOPS / "dynamo-platform" / "dynamo-platform.yaml"
# ArgoCD renders the values string as a Go template, so a literal {{x}} (a
# Grafana legend, an alert annotation) is written as {{ `{{x}}` }}. This undoes
# that one level of escaping, the same as the ApplicationSet controller does.
GO_ESCAPE = re.compile(r"\{\{ `(.*?)` \}\}", re.DOTALL)
SCRAPE_KINDS = {"PodMonitor", "ServiceMonitor", "PrometheusRule"}


def raw_resources(path: Path) -> list[dict]:
    """The charts/raw resources of every ApplicationSet in a file."""
    out = []
    for doc in yaml.safe_load_all(path.read_text()):
        if not isinstance(doc, dict) or doc.get("kind") != "ApplicationSet":
            continue
        values = doc["spec"]["template"]["spec"]["source"].get("helm", {}).get("values", "")
        out += (yaml.safe_load(GO_ESCAPE.sub(r"\1", values)) or {}).get("resources", [])
    return out


def check_monitoring() -> list[str]:
    """Monitoring objects the platform's Prometheus, Alertmanager and Grafana
    would otherwise ignore without an error."""
    import json

    errors: list[str] = []
    for path in sorted((GITOPS / "monitoring").glob("*.yaml")) + [MOONCAKE]:
        rel = path.relative_to(ROOT)
        try:
            resources = raw_resources(path)
        except yaml.YAMLError as exc:
            errors.append(f"{rel}: values do not parse after un-escaping: {exc}")
            continue
        for r in resources:
            kind, meta = r.get("kind"), r.get("metadata", {})
            name, labels = meta.get("name"), meta.get("labels", {})
            # kube-prometheus-stack selects PodMonitors and PrometheusRules
            # by its release label; anything else exists and is never loaded.
            if kind in SCRAPE_KINDS and labels.get("release") != "prometheus":
                errors.append(f"{rel}: {kind} {name} without label release: prometheus")
            if kind == "PrometheusRule":
                for group in r["spec"]["groups"]:
                    for rule in group["rules"]:
                        if "alert" not in rule:
                            continue
                        rl = rule.get("labels", {})
                        # The platform's AlertmanagerConfig routes on this label only.
                        if rl.get("notify") != "slack" or "severity" not in rl:
                            errors.append(f"{rel}: alert {rule['alert']} needs labels notify: slack and severity")
            if kind == "ConfigMap" and meta.get("namespace") == "monitoring":
                # Grafana's sidecar loads only labelled ConfigMaps, and drops
                # one whose JSON does not parse - no sync error either way.
                if labels.get("grafana_dashboard") != "1":
                    errors.append(f"{rel}: ConfigMap {name} without label grafana_dashboard: \"1\"")
                for key, body in r.get("data", {}).items():
                    try:
                        dash = json.loads(body)
                    except ValueError as exc:
                        errors.append(f"{rel}: {name}/{key} is not valid JSON: {exc}")
                        continue
                    if not dash.get("uid"):
                        errors.append(f"{rel}: {name}/{key} has no uid - Grafana would re-create it on every load")

    # The Dynamo chart's own PodMonitors (frontend, workers). Its default
    # auto-detect sees no CRDs under `helm template`, so it must be `true`.
    values = yaml.safe_load(yaml.safe_load(DYNAMO_PLATFORM.read_text())["spec"]["template"]["spec"]["source"]["helm"]["values"])
    pm = values.get("dynamo-operator", {}).get("dynamo", {}).get("metrics", {}).get("podMonitors", {})
    if pm.get("enabled") is not True or pm.get("labels", {}).get("release") != "prometheus":
        errors.append(f"{DYNAMO_PLATFORM.relative_to(ROOT)}: dynamo-operator.dynamo.metrics.podMonitors needs enabled: true and labels.release: prometheus")
    return errors


def main() -> int:
    errors: list[str] = (
        check_model_config() + check_s3_access() + check_exposure() + check_hicache() + check_monitoring()
    )
    files = sorted(GITOPS.rglob("*.yaml"))

    for path in files:
        rel = path.relative_to(ROOT)
        text = path.read_text()

        if LATEST_IMAGE.search(text):
            errors.append(f"{rel}: image pinned to :latest")

        for doc in yaml.safe_load_all(text):
            if not isinstance(doc, dict):
                continue

            if doc.get("kind") == "ApplicationSet":
                opts = doc["spec"].get("goTemplateOptions", [])
                if not doc["spec"].get("goTemplate") or "missingkey=error" not in opts:
                    errors.append(f"{rel}: ApplicationSet without goTemplate + missingkey=error")
                has_fin = FINALIZER in doc["spec"]["template"]["metadata"].get("finalizers", [])
                exempt = doc["metadata"]["name"] in NO_FINALIZER
                if has_fin == exempt:
                    want = "no resources finalizer (see NO_FINALIZER)" if exempt else f"the {FINALIZER}"
                    errors.append(f"{rel}: ApplicationSet {doc['metadata']['name']} template should carry {want}")
                if CONFIG_REF.search(yaml.safe_dump(doc["spec"]["template"])) and not has_model_generator(doc["spec"]):
                    errors.append(f"{rel}: reads config/model.yaml values but has no git files generator for {MODEL_CONFIG_REL}")

            for spec in app_specs(doc):
                if spec.get("project") != PROJECT:
                    errors.append(f"{rel}: project is {spec.get('project')!r}, expected {PROJECT!r}")

                ns = spec.get("destination", {}).get("namespace")
                if ns not in ALLOWED_DESTINATIONS:
                    errors.append(f"{rel}: destination namespace {ns!r} not in the llm AppProject")

                for src in sources(spec):
                    url = src.get("repoURL", "")
                    if url not in ALLOWED_SOURCES:
                        errors.append(f"{rel}: repoURL {url!r} not in the llm AppProject sourceRepos")
                    if "chart" in src:
                        rev = str(src.get("targetRevision", ""))
                        if not rev or FLOATING_VERSION.search(rev):
                            errors.append(f"{rel}: chart {src['chart']!r} has unpinned version {rev!r}")

    if errors:
        print("\n".join(errors))
        print(f"\n{len(errors)} invariant violation(s)")
        return 1
    print(f"ok - {len(files)} file(s) checked")
    return 0


if __name__ == "__main__":
    sys.exit(main())
