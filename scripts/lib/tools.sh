# shellcheck shell=bash
# Checks that the commands a script needs are installed, and says how to
# install each missing one. Source it, then call:
#
#   require_tools aws kubectl hf
#
# Every missing tool is reported at once, then the script exits.

tool_install_hint() {
  case "$1" in
    aws)     echo "AWS CLI v2: 'brew install awscli', or https://docs.aws.amazon.com/cli/latest/userguide/getting-started-install.html" ;;
    kubectl) echo "'brew install kubectl', or https://kubernetes.io/docs/tasks/tools/" ;;
    hf)      echo "Hugging Face CLI: 'pip install -U huggingface_hub' in the Python environment you run this from (then 'hash -r'), or 'brew install huggingface-cli'" ;;
    curl)    echo "'brew install curl', or your package manager" ;;
    jq)      echo "'brew install jq', or your package manager" ;;
    *)       echo "install it and make sure it is on PATH" ;;
  esac
}

require_tools() {
  local missing=()
  local tool
  for tool in "$@"; do
    command -v "$tool" >/dev/null 2>&1 || missing+=("$tool")
  done
  if (( ${#missing[@]} > 0 )); then
    echo "ERROR: missing required tools:" >&2
    for tool in "${missing[@]}"; do
      printf '  %-8s %s\n' "$tool" "$(tool_install_hint "$tool")" >&2
    done
    echo "Install them, then re-run. scripts/README.md lists what each script needs." >&2
    exit 1
  fi
}
