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
  model         config/model.yaml is the only place models are defined. It
                must be complete and in the layout upload-model.sh can read,
                `serving` must name a staged model, nothing else may hardcode a
                revision, every reference must exist, and every ApplicationSet
                using one must load the file. Otherwise the copy Job and the
                workers disagree on the path and the workers wait forever for a
                _COMPLETE marker that will never appear.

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
        errors.append(f"{rel}: serving {cfg.get('serving')!r} is not a key of models - stage it first")

    revisions = []
    for name, m in models.items():
        where = f"{rel}: models.{name}"
        # The name is a directory and part of a Job name (with '.' -> '-'),
        # which allows 63 characters minus "model-cache-" and "-<8 of sha>".
        if not re.fullmatch(r"[a-z0-9][a-z0-9.-]{0,41}", str(name)):
            errors.append(f"{where}: name must be lowercase letters, digits, '.' and '-', at most 42 characters")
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


def main() -> int:
    errors: list[str] = check_model_config()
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
