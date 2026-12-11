#!/usr/bin/env bash
# Load S3 and Registry credentials into the deployment process.
set +x

if [[ -z "${AUTH_KEY_ID:-}" || -z "${AUTH_SECRET:-}" ]]; then
  cloudru_auth_file="${CLOUDRU_CREDENTIALS_FILE:-$HOME/.config/cloudru/terraform-sa}"
  if [[ -e "$cloudru_auth_file" ]]; then
    if [[ ! -f "$cloudru_auth_file" || ! -r "$cloudru_auth_file" ]]; then
      printf '%s\n' 'Не удалось прочитать файл ключей Cloud.ru.' >&2
      exit 1
    fi

    # Parse plain text instead of sourcing a file containing secrets as shell code.
    while IFS=: read -r cloudru_field cloudru_value || [[ -n "$cloudru_field$cloudru_value" ]]; do
      cloudru_field="${cloudru_field#"${cloudru_field%%[![:space:]]*}"}"
      cloudru_field="${cloudru_field%"${cloudru_field##*[![:space:]]}"}"
      cloudru_value="${cloudru_value#"${cloudru_value%%[![:space:]]*}"}"
      cloudru_value="${cloudru_value%"${cloudru_value##*[![:space:]]}"}"
      case "$cloudru_field" in
        login)
          if [[ -z "${AUTH_KEY_ID:-}" ]]; then AUTH_KEY_ID="$cloudru_value"; fi ;;
        pass)
          if [[ -z "${AUTH_SECRET:-}" ]]; then AUTH_SECRET="$cloudru_value"; fi ;;
      esac
    done < "$cloudru_auth_file"
  fi
  unset cloudru_auth_file cloudru_field cloudru_value
fi

: "${AUTH_KEY_ID:?Provide the Cloud.ru Registry and S3 access key}"
: "${AUTH_SECRET:?Provide the Cloud.ru Registry and S3 secret}"
export AUTH_KEY_ID AUTH_SECRET
