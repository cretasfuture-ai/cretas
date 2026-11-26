#!/usr/bin/env bash
# After OSS service is restored, on the backup host:
#   bash scripts/ops/backfill-db-backups-to-oss.sh --list
#   bash scripts/ops/backfill-db-backups-to-oss.sh --upload [YYYYMMDD]
# --list inventories surviving files. Recover expired days from a separate
# archive if available. An optional date narrows either command to one day.
# Uses the daily backup's age recipient and existing ossutil authentication.
# Upload requires the matching daily "backup complete" record in backup.log.
set -euo pipefail
umask 077

mode=${1:-}
day=${2:-}
if [[ $# -gt 2 || ( $mode != --list && $mode != --upload ) ||
      ( -n $day && ! $day =~ ^[0-9]{8}$ ) ]]; then
    printf 'Usage: %s --list|--upload [YYYYMMDD]\n' "$0" >&2
    exit 2
fi

backup_dir=/www/wwwroot/cretas/backups
backup_log=/www/wwwroot/cretas/logs/backup.log
destination=oss://cretas-db-backups/cretas-prod
age_bin=/usr/local/bin/age
recipient_file=/etc/cretas-backup/age-recipient.txt
shopt -s nullglob
files=()
for file in "$backup_dir"/{cretas_prod_db,smartbi_prod_db}_*.sql.gz; do
    name=${file##*/}
    [[ $name =~ ^(cretas_prod_db|smartbi_prod_db)_([0-9]{8})_[0-9]{6}\.sql\.gz$ ]] || continue
    file_day=${BASH_REMATCH[2]}
    [[ $file_day < 20261118 || ( -n $day && $file_day != "$day" ) ]] && continue
    [[ -f $file && ! -L $file ]] || continue
    files+=("$file")
done
if (( ${#files[@]} == 0 )); then
    printf 'No matching local production backups since 2026-11-18.\n' >&2
    exit 2
fi
if [[ $mode == --list ]]; then
    stat -c '%y %s %n' -- "${files[@]}"
    exit
fi

[[ -x $age_bin && -r $recipient_file && -r $backup_log ]] && command -v ossutil64 >/dev/null || {
    printf 'Missing age, backup recipient, daily log, or ossutil64.\n' >&2
    exit 2
}
recipient=$(awk '$1 ~ /^age1[0-9a-z]+$/ {print $1; exit}' "$recipient_file")
[[ -n $recipient ]] || { printf 'No age recipient configured.\n' >&2; exit 2; }
work=$(mktemp -d)
encrypted="$work/backup.sql.gz.age"
trap 'rm -f -- "$encrypted"; rmdir -- "$work"' EXIT

header() {
    awk -F ': *' -v name="$1" '{sub(/[[:space:]]+$/, "", $1)}
        tolower($1) == name {sub(/\r$/, "", $2); print $2}'
}

upload_one() {
    local file=$1 object="$destination/${1##*/}.age"
    local name=${1##*/} db day time stamp before source_sha local_size remote remote_size remote_sha
    [[ $name =~ ^(cretas_prod_db|smartbi_prod_db)_([0-9]{8})_([0-9]{6})\.sql\.gz$ ]] || return 1
    db=${BASH_REMATCH[1]} day=${BASH_REMATCH[2]} time=${BASH_REMATCH[3]}
    stamp="${day:0:4}-${day:4:2}-${day:6:2} ${time:0:2}:${time:2:2}:${time:4:2}"
    grep -Fq -- "[backup $stamp] $db backup complete:" "$backup_log" || return 1
    before=$(stat -c '%d:%i:%s:%y:%z' -- "$file") || return 1
    [[ -s $file ]] && gzip -t -- "$file" || return 1
    source_sha=$(sha256sum -- "$file") || return 1
    source_sha=${source_sha%% *}
    rm -f -- "$encrypted" || return 1
    "$age_bin" -r "$recipient" -o "$encrypted" "$file" || return 1
    [[ $(stat -c '%d:%i:%s:%y:%z' -- "$file") == "$before" ]] || return 1
    local_size=$(stat -c %s -- "$encrypted") || return 1
    [[ $(head -c 21 -- "$encrypted") == age-encryption.org/v1 ]] || return 1

    if ! remote=$(ossutil64 stat "$object" 2>&1); then
        [[ $remote =~ NoSuchKey ]] || return 1
        ossutil64 cp "$encrypted" "$object" \
            "--meta=x-oss-forbid-overwrite:true#x-oss-meta-source-sha256:$source_sha" \
            </dev/null >/dev/null 2>&1 || return 1
        remote=$(ossutil64 stat "$object" 2>&1) || return 1
    fi
    remote_size=$(header content-length <<< "$remote")
    remote_sha=$(header x-oss-meta-source-sha256 <<< "$remote")
    [[ $remote_size == "$local_size" && $remote_sha == "$source_sha" ]] || return 1
    printf 'VERIFIED %s %s bytes\n' "$object" "$remote_size"
}

failed=0
for file in "${files[@]}"; do
    if ! upload_one "$file"; then
        printf 'FAILED %s (local validation, upload, existing object, or verification)\n' "${file##*/}" >&2
        failed=$((failed + 1))
    fi
done
printf 'Verified %d of %d files\n' "$((${#files[@]} - failed))" "${#files[@]}"
(( failed == 0 ))
