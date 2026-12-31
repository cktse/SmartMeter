#!/bin/bash
# Refresh the tariff / calendar json files from the utility web sites.
#
#   refresh.sh            refresh all three files
#   refresh.sh <name>     refresh only that file, e.g. refresh.sh calendar.json
#
# Please update script based on your local utility situation, e.g. tariff plan, kenshinbi area etc.
#
# The current json is only rotated out to old_*.json when the scraper that
# produced the replacement exited cleanly; otherwise the good data is kept.
# It is also kept, untouched, when the scraper brought nothing new.
#
# Note: no `set -e` here, `diff` exits non-zero whenever the files differ.

set -u

# the files are beside this script, wherever it is started from (Home Assistant starts it from its own directory)
cd "$(dirname "$0")" || exit 2

PYTHON=${PYTHON:-python3}
COLLECT_BASE=2

# One file per call lets a caller with a time limit (Home Assistant: 60 s) give each scraper its own
name=${1:-}
case "$name" in
    ''|tepco_b.json|nencho_saiene.json|calendar.json) ;;
    *) echo "ERROR: unknown file: $name" >&2; exit 2 ;;
esac

rc=0

# Put new_<name> in place of <name>, unless it holds the same data: the scrapers stamp every run,
# and a file that differs only in its timestamp would make the device rewrite its copy for nothing.
rotate() {
    if $PYTHON samedata.py "$1" "new_$1" 2>/dev/null; then
        echo "$1: no new data, kept as it is"
        rm "new_$1"
    else
        diff -u "$1" "new_$1"
        mv "$1" "old_$1"
        mv "new_$1" "$1"
    fi
}

if [ -z "$name" ] || [ "$name" = tepco_b.json ]; then
    if $PYTHON tepco_scraper.py tepco_b --nodate new_tepco_b.json; then
        rotate tepco_b.json
    else
        echo "ERROR: tepco_scraper.py failed, keeping tepco_b.json (see new_tepco_b.json)" >&2
        rc=1
    fi
fi

if [ -z "$name" ] || [ "$name" = nencho_saiene.json ]; then
    if $PYTHON tokyo_adj_scraper.py nencho_saiene.json new_nencho_saiene.json; then
        rotate nencho_saiene.json
    else
        echo "ERROR: tokyo_adj_scraper.py failed, keeping nencho_saiene.json (see new_nencho_saiene.json)" >&2
        rc=1
    fi
fi

# tepco_kenshinbi.py merges the newly published months into calendar.json
if [ -z "$name" ] || [ "$name" = calendar.json ]; then
    if $PYTHON tepco_kenshinbi.py $COLLECT_BASE calendar.json new_calendar.json; then
        rotate calendar.json
    else
        echo "ERROR: tepco_kenshinbi.py failed, keeping calendar.json (see new_calendar.json)" >&2
        rc=1
    fi
fi

exit $rc
