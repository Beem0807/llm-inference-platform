#!/usr/bin/env bash
# Puts the model named in config/model.yaml into S3, and on first use hands the
# EFS file system ID to ArgoCD. Run it for the first model and again for every
# model change.
#
#   1. Wait for the Crossplane-managed bucket, EFS file system and mount
#      targets (gitops/model-store/model-store-aws.yaml) to be Ready.
#   2. Download the model from Hugging Face at a pinned revision and upload it
#      to s3://<bucket>/<model-dir>/<revision>/, writing _COMPLETE last.
#      Skipped if that marker already exists.
#   3. Annotate the ArgoCD cluster Secret with the file system ID and label it
#      llm-model=available. That generates the model-cache Application: the
#      PersistentVolume, its claim, and the Job that copies S3 -> EFS.
#
# Runs on your machine with your own AWS credentials, so nothing in the cluster
# ever holds write access to the model bucket. Needs: aws, kubectl, and the
# Hugging Face CLI (`pip install -U huggingface_hub` provides `hf`), plus a
# kubeconfig pointing at the cluster.
#
# Re-runnable: every step checks before acting.
#
# Usage:
#   ./scripts/upload-model.sh            # the model config/model.yaml serves
#   ./scripts/upload-model.sh <key>      # any entry under `models:`, e.g. to
#                                        # stage a new one before serving it
#
# What to upload comes from config/model.yaml - the same file the copy Jobs and
# the serving graph are rendered from - and deliberately cannot be overridden
# here: an upload to any other path is one the cluster would never read.
#
# Environment (optional):
#   HF_TOKEN       avoids anonymous Hugging Face rate limits
#   WAIT_TIMEOUT   how long to wait for the Crossplane resources (15m)
set -euo pipefail

CONFIG="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)/config/model.yaml"

# config/model.yaml is kept in a fixed layout so this needs no YAML parser:
#   <key>: <value>            top level (bucket, serving)
#   models:
#     <name>:                 two spaces
#       <field>: <value>      four spaces
# Quotes and trailing comments are stripped.
clean() { sed -e 's/[[:space:]]#.*$//' -e 's/^"\(.*\)"$/\1/' -e 's/[[:space:]]*$//'; }

top_value() {
  sed -n "s/^$1:[[:space:]]*//p" "$CONFIG" | clean | head -1
}

# model_field <name> <field>
model_field() {
  # Exact string comparison for the entry name: model keys contain '.', which
  # a regex would treat as a wildcard.
  awk -v name="$1" -v field="$2" '
    { line = $0; sub(/[[:space:]]+#.*$/, "", line); sub(/[[:space:]]+$/, "", line) }
    line == "models:"                       { in_models = 1; next }
    in_models && line ~ /^[^ ]/             { in_models = 0 }
    in_models && line == "  " name ":"      { in_entry = 1; next }
    in_entry && line ~ /^  [^ ]/            { in_entry = 0 }
    in_entry && index(line, "    " field ":") == 1 {
      sub("^    " field ":[[:space:]]*", "", line); print line; exit
    }' "$CONFIG" | clean
}

require() {
  if [[ -z "$2" ]]; then
    echo "ERROR: $1 not set in $CONFIG" >&2
    exit 1
  fi
  printf '%s' "$2"
}

BUCKET="$(require bucket "$(top_value bucket)")"
MODEL_KEY="${1:-$(require serving "$(top_value serving)")}"
MODEL_ID="$(require "models.${MODEL_KEY}.id" "$(model_field "$MODEL_KEY" id)")"
REVISION="$(require "models.${MODEL_KEY}.revision" "$(model_field "$MODEL_KEY" revision)")"
MODEL_DIR="$MODEL_KEY"
NAMESPACE="llm-serving"
ARGOCD_NS="argocd"
WAIT_TIMEOUT="${WAIT_TIMEOUT:-15m}"

S3_PREFIX="${MODEL_DIR}/${REVISION}"

for bin in aws kubectl hf; do
  if ! command -v "$bin" >/dev/null 2>&1; then
    echo "ERROR: '$bin' not found on PATH." >&2
    exit 1
  fi
done

echo "Cluster context: $(kubectl config current-context)"
echo "AWS identity:    $(aws sts get-caller-identity --query Arn --output text)"
echo "Model:           ${MODEL_KEY} = ${MODEL_ID}@${REVISION}"
echo "Destination:     s3://${BUCKET}/${S3_PREFIX}/"
echo

# ── The cluster Secret ───────────────────────────────────────────────────────
# There is exactly one: the platform's bootstrap.sh creates it.
SECRET="$(kubectl get secret -n "$ARGOCD_NS" -l argocd.argoproj.io/secret-type=cluster -o name)"
if [[ -z "$SECRET" ]] || [[ "$(wc -l <<< "$SECRET" | tr -d ' ')" != "1" ]]; then
  echo "ERROR: expected exactly one ArgoCD cluster Secret in ${ARGOCD_NS}, found:" >&2
  echo "${SECRET:-<none>}" >&2
  exit 1
fi
REGION="$(kubectl get "$SECRET" -n "$ARGOCD_NS" -o jsonpath='{.metadata.labels.region}')"
export AWS_REGION="$REGION"

# ── 1. Wait for the AWS resources ────────────────────────────────────────────
echo "Waiting for the Crossplane resources in ${NAMESPACE} (timeout ${WAIT_TIMEOUT})..."
kubectl wait -n "$NAMESPACE" --for=condition=Ready --timeout="$WAIT_TIMEOUT" \
  "bucket.s3.aws.m.upbound.io/${BUCKET}"
kubectl wait -n "$NAMESPACE" --for=condition=Ready --timeout="$WAIT_TIMEOUT" \
  filesystem.efs.aws.m.upbound.io/llm-models
# All mount targets, however many private subnets there are.
kubectl wait -n "$NAMESPACE" --for=condition=Ready --timeout="$WAIT_TIMEOUT" \
  mounttarget.efs.aws.m.upbound.io --all

FS_ID="$(kubectl get -n "$NAMESPACE" filesystem.efs.aws.m.upbound.io/llm-models \
  -o jsonpath='{.status.atProvider.id}')"
if [[ "$FS_ID" != fs-* ]]; then
  echo "ERROR: could not read the file system ID (got '${FS_ID}')." >&2
  exit 1
fi
echo "EFS file system: ${FS_ID}"
echo

# ── 2. Hugging Face -> S3 ────────────────────────────────────────────────────
if aws s3api head-object --bucket "$BUCKET" --key "${S3_PREFIX}/_COMPLETE" >/dev/null 2>&1; then
  echo "s3://${BUCKET}/${S3_PREFIX}/ is already complete - skipping the upload."
else
  WORKDIR="$(mktemp -d)"
  trap 'rm -rf "$WORKDIR"' EXIT

  echo "Downloading ${MODEL_ID}@${REVISION}..."
  hf download "$MODEL_ID" --revision "$REVISION" --local-dir "${WORKDIR}/model"
  # Hugging Face's download bookkeeping, not part of the model.
  rm -rf "${WORKDIR}/model/.cache"

  echo "Uploading to s3://${BUCKET}/${S3_PREFIX}/..."
  aws s3 sync "${WORKDIR}/model/" "s3://${BUCKET}/${S3_PREFIX}/" --no-progress

  # Last, so a reader that sees the marker sees every file.
  echo "$REVISION" | aws s3 cp - "s3://${BUCKET}/${S3_PREFIX}/_COMPLETE"
  echo "Upload complete."
fi
echo

# ── 3. Hand over to ArgoCD ───────────────────────────────────────────────────
# Annotation before label: the label generates an Application whose template
# reads the annotation.
kubectl annotate "$SECRET" -n "$ARGOCD_NS" --overwrite \
  llm-efs-file-system-id="$FS_ID"
kubectl label "$SECRET" -n "$ARGOCD_NS" --overwrite \
  llm-model=available

cat <<EOF

Done. ArgoCD now creates the model-cache Application, which copies the model
from S3 to EFS. Watch it:

  kubectl get job -n ${NAMESPACE} -l llm-inference/model=${MODEL_KEY} -w
  kubectl logs -n ${NAMESPACE} -l llm-inference/model=${MODEL_KEY} -f

Then:

  First model:   when its copy Job is Complete, start serving:
                   kubectl label ${SECRET} -n ${ARGOCD_NS} llm-serving=enabled --overwrite
  Staged model:  when its copy Job is Complete, set serving: ${MODEL_KEY} in
                 config/model.yaml and merge. The workers roll over to it
                 with no downtime.
EOF
