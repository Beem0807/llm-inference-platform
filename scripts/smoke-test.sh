#!/usr/bin/env bash
# End-to-end check of the public endpoint - what a client actually sees.
#
#   1. /v1/models lists the served model (config/model.yaml's models[serving])
#   2. a chat completion answers, with thinking off by default
#   3. a streamed chat completion arrives as SSE chunks ending in [DONE]
#   4. tool calling returns an OpenAI tool_calls entry
#   5. thinking on request lands in reasoning_content, not in content
#   6. nothing but the two API paths is exposed (/metrics, /health -> 404)
#
# FAIL means the platform is broken. WARN means the platform did its part but
# a 0.6B model answered poorly (it may skip a tool call or think briefly) -
# docs/compatibility.md, "Qwen3-0.6B".
#
# Usage:
#   ./scripts/smoke-test.sh                      # https://llm.platform.<domain>
#   LLM_ENDPOINT=http://localhost:8000 ./scripts/smoke-test.sh   # port-forward
#
# Needs curl and jq. Without LLM_ENDPOINT, also kubectl (to read the domain
# from the ArgoCD cluster Secret). Run it from an address in
# llm-demo-inbound-cidrs, or the ALB drops the connection.
set -uo pipefail

# shellcheck source=lib/model-config.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib/model-config.sh"
# shellcheck source=lib/tools.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib/tools.sh"

# kubectl only finds the endpoint; with LLM_ENDPOINT set it isn't needed.
if [[ -n "${LLM_ENDPOINT:-}" ]]; then
  require_tools curl jq
else
  require_tools curl jq kubectl
fi

SERVING="$(require serving "$(top_value serving)")"
MODEL="$(require "models.${SERVING}.servedName" "$(model_field "$SERVING" servedName)")"
REASONING_PARSER="$(model_field "$SERVING" reasoningParser)"

if [[ -z "${LLM_ENDPOINT:-}" ]]; then
  DOMAIN="$(kubectl get secret -n argocd -l argocd.argoproj.io/secret-type=cluster \
    -o jsonpath='{.items[0].metadata.annotations.domain-name}')"
  [[ -n "$DOMAIN" ]] || { echo "ERROR: no domain-name on the cluster Secret; set LLM_ENDPOINT." >&2; exit 1; }
  LLM_ENDPOINT="https://llm.platform.${DOMAIN}"
fi
LLM_ENDPOINT="${LLM_ENDPOINT%/}"
TIMEOUT="${TIMEOUT:-120}"

echo "Endpoint: ${LLM_ENDPOINT}"
echo "Model:    ${MODEL} (config/model.yaml serving: ${SERVING})"
echo

FAILS=0
WARNS=0
pass() { printf '  PASS  %s\n' "$1"; }
warn() { printf '  WARN  %s\n' "$1"; WARNS=$((WARNS + 1)); }
fail() { printf '  FAIL  %s\n' "$1"; FAILS=$((FAILS + 1)); }

# post <json body> -> sets BODY and STATUS
post() {
  local out
  out="$(curl -sS --max-time "$TIMEOUT" -w '\n%{http_code}' \
    -H 'Content-Type: application/json' -d "$1" \
    "${LLM_ENDPOINT}/v1/chat/completions" 2>&1)"
  STATUS="${out##*$'\n'}"
  BODY="${out%$'\n'*}"
}

# ── 1. Models ────────────────────────────────────────────────────────────────
echo "1. GET /v1/models"
BODY="$(curl -sS --max-time 30 "${LLM_ENDPOINT}/v1/models" 2>&1)"
if jq -e --arg m "$MODEL" '.data[] | select(.id == $m)' >/dev/null 2>&1 <<< "$BODY"; then
  pass "lists ${MODEL}"
else
  fail "does not list ${MODEL}: $(head -c 300 <<< "$BODY")"
fi

# ── 2. Chat completion ───────────────────────────────────────────────────────
echo "2. POST /v1/chat/completions"
post "$(jq -nc --arg m "$MODEL" '{
  model: $m, max_tokens: 64,
  messages: [{role: "user", content: "In one sentence: what does a load balancer do?"}]
}')"
CONTENT="$(jq -r '.choices[0].message.content // empty' <<< "$BODY" 2>/dev/null)"
if [[ "$STATUS" == "200" && -n "$CONTENT" ]] && grep -q '<think>' <<< "$CONTENT"; then
  fail "a <think> block leaked into content - the reasoning parser is not applied"
elif [[ "$STATUS" == "200" && -n "$CONTENT" ]]; then
  pass "answered: $(head -c 100 <<< "$CONTENT" | tr '\n' ' ')"
else
  fail "HTTP ${STATUS}: $(head -c 300 <<< "$BODY")"
fi

# ── 3. Streaming ─────────────────────────────────────────────────────────────
echo "3. POST /v1/chat/completions, stream: true"
STREAM="$(curl -sS -N --max-time "$TIMEOUT" -H 'Content-Type: application/json' \
  -d "$(jq -nc --arg m "$MODEL" '{
    model: $m, max_tokens: 48, stream: true,
    messages: [{role: "user", content: "Count from one to ten in words."}]
  }')" "${LLM_ENDPOINT}/v1/chat/completions" 2>&1)"
CHUNKS="$(grep -c '^data: {' <<< "$STREAM")"
if (( CHUNKS > 1 )) && grep -q '^data: \[DONE\]' <<< "$STREAM"; then
  pass "${CHUNKS} SSE chunks, ending in [DONE]"
else
  fail "expected several 'data:' chunks and [DONE], got: $(head -c 300 <<< "$STREAM")"
fi

# ── 4. Tool calling ──────────────────────────────────────────────────────────
echo "4. Tool calling"
post "$(jq -nc --arg m "$MODEL" '{
  model: $m, max_tokens: 256,
  messages: [{role: "user", content: "What is the weather in Mumbai right now? Use the tool."}],
  tools: [{type: "function", function: {
    name: "get_weather",
    description: "Current weather for a city",
    parameters: {type: "object", properties: {city: {type: "string"}}, required: ["city"]}
  }}]
}')"
if [[ "$STATUS" != "200" ]]; then
  fail "HTTP ${STATUS}: $(head -c 300 <<< "$BODY")"
else
  NAME="$(jq -r '.choices[0].message.tool_calls[0].function.name // empty' <<< "$BODY")"
  ARGS="$(jq -r '.choices[0].message.tool_calls[0].function.arguments // empty' <<< "$BODY")"
  if [[ "$NAME" == "get_weather" ]] && jq -e '.city' >/dev/null 2>&1 <<< "$ARGS"; then
    pass "tool_calls: get_weather(${ARGS})"
  elif grep -q '<tool_call>' <<< "$(jq -r '.choices[0].message.content // empty' <<< "$BODY")"; then
    fail "raw <tool_call> text in content - the tool-call parser is not applied"
  else
    warn "no tool call; the model answered in text instead (common at 0.6B)"
  fi
fi

# ── 5. Reasoning ─────────────────────────────────────────────────────────────
echo "5. Thinking on request"
if [[ -z "$REASONING_PARSER" ]]; then
  echo "  SKIP  ${SERVING} has no reasoningParser"
else
  post "$(jq -nc --arg m "$MODEL" '{
    model: $m, max_tokens: 512,
    chat_template_kwargs: {enable_thinking: true},
    messages: [{role: "user", content: "Is 91 a prime number? Answer yes or no."}]
  }')"
  REASONING="$(jq -r '.choices[0].message.reasoning_content // empty' <<< "$BODY" 2>/dev/null)"
  CONTENT="$(jq -r '.choices[0].message.content // empty' <<< "$BODY" 2>/dev/null)"
  if [[ "$STATUS" != "200" ]]; then
    fail "HTTP ${STATUS}: $(head -c 300 <<< "$BODY")"
  elif grep -q '<think>' <<< "$CONTENT"; then
    fail "<think> in content - the reasoning parser is not applied"
  elif [[ -n "$REASONING" ]]; then
    pass "reasoning_content: $(head -c 80 <<< "$REASONING" | tr '\n' ' ')..."
  else
    warn "no reasoning_content (max_tokens may have cut thinking short)"
  fi
fi

# ── 6. Exposure ──────────────────────────────────────────────────────────────
echo "6. Only the API is public"
if [[ "$LLM_ENDPOINT" == http://localhost* || "$LLM_ENDPOINT" == http://127.0.0.1* ]]; then
  echo "  SKIP  port-forward reaches the pod directly; this checks the ALB's rules"
else
  for path in /metrics /health /live /v1/completions; do
    code="$(curl -s -o /dev/null -w '%{http_code}' --max-time 15 "${LLM_ENDPOINT}${path}")"
    if [[ "$code" == "404" ]]; then
      pass "${path} -> 404"
    else
      fail "${path} -> ${code}; the Ingress should expose only /v1/chat/completions and /v1/models"
    fi
  done
fi

echo
echo "${FAILS} failed, ${WARNS} warning(s)"
(( FAILS == 0 ))
