#!/usr/bin/env bash
# Puts a model from config/model.yaml into S3, where the serving pods read it,
# and turns serving on when it is the served model.
#
#   1. Wait for the Crossplane-managed bucket
#      (gitops/model-store/model-store-aws.yaml) to be Ready.
#   2. Download the model from Hugging Face at a pinned revision and upload it
#      to s3://<bucket>/<model-dir>/<revision>/, writing _COMPLETE last.
#      Skipped if that marker already exists.
#   3. If the model is the one `serving` names, label the ArgoCD cluster Secret
#      llm-serving=enabled: Mooncake, the serving graph and the public ALB are
#      created, and 4 GPU nodes launch. Any other model is only uploaded, ready
#      for `serving` to point at it.
#
# The workers stream the weights from that prefix (Run:ai Model Streamer) and
# wait for _COMPLETE before they start.
#
# Runs on your machine with your own AWS credentials, so nothing in the cluster
# ever holds write access to the model bucket. Needs: aws, kubectl, and the
# Hugging Face CLI (`pip install -U huggingface_hub` provides `hf`), plus a
# kubeconfig pointing at the cluster.
#
# Re-runnable: every step checks before acting.
#
# Usage:
#   ./scripts/upload-model.sh            # the served model; turns serving on
#   ./scripts/upload-model.sh <key>      # any entry under `models:`, e.g. to
#                                        # upload one before serving it
#   NO_SERVE=1 ./scripts/upload-model.sh # upload only, leave serving as it is
#
# What to upload comes from config/model.yaml - the same file the serving graph
# is rendered from - and deliberately cannot be overridden here: an upload to
# any other path is one the cluster would never read.
#
# Environment (optional):
#   HF_TOKEN       avoids anonymous Hugging Face rate limits
#   WAIT_TIMEOUT   how long to wait for the bucket (15m)
#   NO_SERVE       1 to skip step 3
set -euo pipefail

# shellcheck source=lib/model-config.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib/model-config.sh"

BUCKET="$(require bucket "$(top_value bucket)")"
SERVING_KEY="$(require serving "$(top_value serving)")"
MODEL_KEY="${1:-$SERVING_KEY}"
MODEL_ID="$(require "models.${MODEL_KEY}.id" "$(model_field "$MODEL_KEY" id)")"
REVISION="$(require "models.${MODEL_KEY}.revision" "$(model_field "$MODEL_KEY" revision)")"
MODEL_DIR="$MODEL_KEY"
NAMESPACE="llm-serving"
ARGOCD_NS="argocd"
WAIT_TIMEOUT="${WAIT_TIMEOUT:-15m}"
NO_SERVE="${NO_SERVE:-0}"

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

# ── 1. Wait for the bucket ───────────────────────────────────────────────────
echo "Waiting for the bucket in ${NAMESPACE} (timeout ${WAIT_TIMEOUT})..."
kubectl wait -n "$NAMESPACE" --for=condition=Ready --timeout="$WAIT_TIMEOUT" \
  "bucket.s3.aws.m.upbound.io/${BUCKET}"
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

# ── 3. Turn serving on ───────────────────────────────────────────────────────
echo "Model in S3: s3://${BUCKET}/${S3_PREFIX}/"
if [[ "$MODEL_KEY" != "$SERVING_KEY" ]]; then
  cat <<EOF

${MODEL_KEY} is not the served model (serving: ${SERVING_KEY}), so serving is
left as it is. To switch, set serving: ${MODEL_KEY} in config/model.yaml and
merge; the workers roll over to it.
EOF
elif [[ "$NO_SERVE" == "1" ]]; then
  cat <<EOF

NO_SERVE=1: serving left as it is. To turn it on:
  kubectl label ${SECRET} -n ${ARGOCD_NS} llm-serving=enabled --overwrite
EOF
else
  # The ALB fails closed without it, so serving still comes up, unreachable.
  CIDRS="$(kubectl get "$SECRET" -n "$ARGOCD_NS" -o jsonpath='{.metadata.annotations.llm-demo-inbound-cidrs}')"
  if [[ -z "$CIDRS" ]]; then
    echo "WARNING: llm-demo-inbound-cidrs is not set; the public endpoint will not come up until it is." >&2
  fi
  kubectl label "$SECRET" -n "$ARGOCD_NS" llm-serving=enabled --overwrite
  cat <<EOF

Serving is on: Mooncake, the serving graph and the public ALB are created and
4 GPU nodes launch. Watch it with:
  kubectl get nodeclaims -w
  kubectl get pods -n ${NAMESPACE} -o wide -w
Turn it off (the model stays in S3):
  kubectl label ${SECRET} -n ${ARGOCD_NS} llm-serving-
EOF
fi
