#!/bin/sh

versions=/opt/inst/firmware_version/versions.json
if grep -q 'Centauri Carbon 2 L' "$versions"; then
    machine=centauri-carbon-2-l
elif grep -q 'Centauri Carbon 2' "$versions"; then
    machine=centauri-carbon-2
elif grep -q 'Centauri 2 L' "$versions"; then
    machine=centauri-2-l
elif grep -q 'Centauri 2' "$versions"; then
    machine=centauri-2
else
    exit 0
fi

fw_setenv machine_type "$machine"

if [ "$machine" = centauri-carbon-2-l ] || [ "$machine" = centauri-2-l ]; then
    fw_setenv panel st7102
fi

sync && sync

exit 0
