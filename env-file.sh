# shellcheck shell=sh
# shellcheck disable=SC2154  # project_dir belongs to the sourcing entry point
#
# Prints KEY from FILE, including an explicitly empty value. Returns 1 for an
# absent key and 2 for unreadable or malformed input. Service configuration is
# resolved by Compose; this reader handles script-only settings.
env_file_value() {
  python3 "$project_dir/env-file.py" "$1" "$2"
}
