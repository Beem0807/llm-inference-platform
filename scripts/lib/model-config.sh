# shellcheck shell=bash
# Reads config/model.yaml for the scripts in this directory. Source it:
#
#   source "$(dirname "${BASH_SOURCE[0]}")/lib/model-config.sh"
#
# config/model.yaml is kept in a fixed layout so no YAML parser is needed on
# the operator's machine (scripts/verify.py enforces the layout):
#   <key>: <value>            top level (bucket, serving)
#   models:
#     <name>:                 two spaces
#       <field>: <value>      four spaces
# Quotes and trailing comments are stripped.

MODEL_CONFIG="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)/config/model.yaml"

clean() { sed -e 's/[[:space:]]#.*$//' -e 's/^"\(.*\)"$/\1/' -e 's/[[:space:]]*$//'; }

top_value() {
  sed -n "s/^$1:[[:space:]]*//p" "$MODEL_CONFIG" | clean | head -1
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
    }' "$MODEL_CONFIG" | clean
}

require() {
  if [[ -z "$2" ]]; then
    echo "ERROR: $1 not set in $MODEL_CONFIG" >&2
    exit 1
  fi
  printf '%s' "$2"
}
